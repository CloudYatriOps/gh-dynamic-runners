"""Label -> (GitHub runner group, Docker profile) resolution.

Pure functions: no Docker, no network. The caller supplies `known_groups`
(fetched from GitHub, cached - see app.runners.known_runner_groups) so this
module stays fast and offline-testable while the actual existence check is
real, not assumed.

## Why this is label-based, and why that is not a shortcut

GitHub does not expose the requested runner group anywhere in the
workflow_job webhook, at any point in a job's lifecycle - `runner_group_name`/
`runner_group_id` are null while queued, and the *requested* group (as
opposed to whatever the job eventually lands on) is never included at all.
This is a confirmed, currently-open GitHub limitation: see
https://github.com/orgs/community/discussions/158000, a still-open feature
request asking GitHub to add it. `labels` is the only field carrying the
job's routing intent at queue time.

Given that, the only GitHub-native way for a webhook-driven controller to
place a new ephemeral runner into the *correct* GitHub-side group is for the
workflow author to say so via a label, and for the controller to treat that
value as untrusted input that must be validated against a real, existing
runner group before anything is created - never invented, never silently
mapped. That is exactly what `resolve()` below does. This is the documented
platform contract from docs/adr/0002-runner-group-routing.md, not a hidden
convention: it exists because GitHub gives us no alternative, and it fails
closed (UnknownGroup) rather than guessing.

Profile is a purely internal (Docker image, credentials, capacity) concept
and is never read from a label - GitHub-side labels only ever carry GitHub-
side intent (group routing, and the raw labels the new runner registers
with). Profile comes from `PlatformConfig.group(name).profile`.
"""
from dataclasses import dataclass
from typing import Dict, List, Optional, Union

from app.platform_config import Credential, Group, PlatformConfig, Profile


@dataclass(frozen=True)
class Resolution:
    group: Group
    github_group_id: int
    profile: Profile
    labels: List[str]


@dataclass(frozen=True)
class Rejection:
    reason: str
    detail: Optional[Dict] = None


def labels_from_job(job: Dict) -> List[str]:
    """workflow_job.labels is a list of strings, but tolerate the object form."""
    raw = job.get("labels") or []
    labels = []
    for item in raw:
        if isinstance(item, str):
            labels.append(item)
        elif isinstance(item, dict) and item.get("name"):
            labels.append(item["name"])
    return list(dict.fromkeys(labels))


def _requested_group_name(labels: List[str], prefix: str) -> Optional[str]:
    for label in labels:
        if prefix and label.startswith(prefix):
            value = label[len(prefix):].strip()
            if value:
                return value
    return None


def resolve(
    labels: List[str],
    cfg: PlatformConfig,
    known_groups: Dict[str, Dict[str, Union[int, bool]]],
) -> Union[Resolution, Rejection]:
    """Resolve a queued job's runs-on labels against ACTIVE Admin Runner Profiles.

    CORE ROUTING CONTRACT:
    The Admin UI Runner Profiles / Tag Catalog is the ONLY source of truth.
    There are NO special or hardcoded tags (winfo-runner, self-hosted, OCI, winfotest, etc.).
    Generic labels like 'self-hosted' are ignored for capability matching.

    A job is eligible for dynamic provisioning ONLY when at least one of its requested labels
    matches an ACTIVE capability tag configured by the administrator.

    The runner group is determined strictly by profile.runner_group from the matched profile.
    """
    # 1. Extract capability candidate tags from job labels (ignoring generic labels like self-hosted)
    generic_labels = {"self-hosted"}
    job_tags = set(lbl for lbl in labels if lbl not in generic_labels and not (cfg.group_prefix and lbl.startswith(cfg.group_prefix)))

    if not job_tags:
        return Rejection("no_matching_capability_tag", {"labels": labels, "reason": "no_capability_tags_in_job"})

    # 2. Match against ACTIVE profiles
    matching_profiles = []
    for prof in cfg.profiles.values():
        if not getattr(prof, "is_active", True):
            continue
        p_tags = set(getattr(prof, "runner_tags", None) or [])
        if not p_tags:
            continue

        overlap = p_tags.intersection(job_tags)
        if overlap:
            if p_tags == job_tags:
                score = 1000 + len(overlap)
            elif p_tags.issubset(job_tags):
                score = 500 + len(overlap)
            else:
                score = len(overlap)
            matching_profiles.append((prof, score))

    if not matching_profiles:
        return Rejection("no_matching_capability_tag", {"requested_tags": sorted(job_tags), "labels": labels})

    # Sort descending by score (specificity)
    matching_profiles.sort(key=lambda item: item[1], reverse=True)
    max_score = matching_profiles[0][1]
    top_candidates = [p for p, s in matching_profiles if s == max_score]

    if len(top_candidates) > 1:
        return Rejection("ambiguous_profile_match", {
            "matching": [p.name for p in top_candidates],
            "labels": labels,
            "requested_tags": sorted(job_tags),
        })

    matched_profile = top_candidates[0]

    # 3. Determine runner group strictly from matched_profile
    group_name = getattr(matched_profile, "runner_group", None)
    if not group_name:
        return Rejection("profile_missing_runner_group", {"profile": matched_profile.name})

    known = known_groups.get(group_name)
    if known is None:
        return Rejection("unknown_runner_group", {"group": group_name, "known": sorted(known_groups)})

    group = cfg.group(group_name)
    if group.max_runners <= 0:
        return Rejection("group_disabled", {"group": group_name})

    return Resolution(
        group=group,
        github_group_id=int(known["id"]),
        profile=matched_profile,
        labels=labels,
    )


def plan_credentials(profile: Profile, cfg: PlatformConfig):
    """Decide which credentials to mount.

    Required-but-absent is a clean failure for this job only. Optional-but-absent
    is skipped silently, so one provider's absence never stops unrelated runners.
    Returns (mounts, env, missing_required).
    """
    mounts: Dict[str, Credential] = {}
    env: Dict[str, str] = {}
    missing_required: List[str] = []

    for name in profile.required_credentials:
        cred = cfg.credentials.get(name)
        if cred is None or not cred.available():
            missing_required.append(name)
            continue
        mounts[name] = cred
        env.update(cred.env)

    for name in profile.optional_credentials:
        cred = cfg.credentials.get(name)
        if cred is not None and cred.available():
            mounts[name] = cred
            env.update(cred.env)

    return mounts, env, missing_required
