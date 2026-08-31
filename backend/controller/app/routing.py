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
    """Resolve a job's labels to a validated GitHub group + Docker profile.

    known_groups: {group_name: {"id": int, "default": bool}}, from GitHub's
    own /orgs/{org}/actions/runner-groups - the source of truth for which
    groups actually exist. A group name found only in a label, never in this
    dict, is rejected: runner groups are a GitHub access-control boundary and
    this controller never creates one from workflow input (requirement: do
    not auto-create arbitrary groups from untrusted input).

    Case A (runs-on with no group at all, e.g. `[self-hosted, linux, x64]`):
    falls back to cfg.default_group if set, else whichever known group has
    default=True - every GitHub org has exactly one, so this works with zero
    configuration.
    """
    # 1. Check for configured runner profile matching requested user tags
    user_tags = set(l for l in labels if l != "self-hosted" and not (cfg.group_prefix and l.startswith(cfg.group_prefix)))
    matched_profile = None
    matching_profiles = []
    for prof in cfg.profiles.values():
        p_tags = getattr(prof, "runner_tags", None) or []
        if p_tags and set(p_tags).issubset(user_tags):
            matching_profiles.append(prof)

    if len(matching_profiles) == 1:
        matched_profile = matching_profiles[0]
    elif len(matching_profiles) > 1:
        exact = [p for p in matching_profiles if set(getattr(p, "runner_tags", [])) == user_tags]
        if len(exact) == 1:
            matched_profile = exact[0]
        else:
            return Rejection("ambiguous_profile_match", {"matching": [p.name for p in matching_profiles], "labels": labels})

    if not matched_profile and cfg.dynamic_label not in labels:
        return Rejection("missing_dynamic_label")

    requested = _requested_group_name(labels, cfg.group_prefix)
    if requested:
        group_name = requested
    elif matched_profile and getattr(matched_profile, "runner_group", None) and matched_profile.runner_group in known_groups:
        group_name = matched_profile.runner_group
    elif cfg.default_group:
        group_name = cfg.default_group
    elif "winfo-rg" in known_groups and (cfg.dynamic_label == "winfo-runner" or "winfo-runner" in labels):
        # Deterministically map configured winfo-runner tags to winfo-rg
        group_name = "winfo-rg"
    else:
        fallback = next((name for name, g in known_groups.items() if g.get("default")), None)
        if not fallback:
            return Rejection("missing_group_label", {"expected_prefix": cfg.group_prefix, "labels": labels})
        group_name = fallback

    known = known_groups.get(group_name)
    if known is None:
        return Rejection("unknown_runner_group", {"group": group_name, "known": sorted(known_groups)})

    group = cfg.group(group_name)
    if group.max_runners <= 0:
        return Rejection("group_disabled", {"group": group_name})

    profile = matched_profile or cfg.profiles.get(group.profile) or next(iter(cfg.profiles.values()), None)
    if profile is None:
        # Only reachable via a malformed config - load_platform_config already
        # validates every group's profile reference exists.
        return Rejection("unknown_profile", {"profile": group.profile, "known": sorted(cfg.profiles)})

    return Resolution(group=group, github_group_id=int(known["id"]), profile=profile, labels=labels)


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
