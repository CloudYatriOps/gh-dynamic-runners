"""Label -> (group, profile) resolution. Pure functions, no Docker, no network.

Routing has to work off labels alone: GitHub leaves runner_group_name null for
as long as workflow_job.status is queued, so the group is only knowable from the
labels the workflow asked for.
"""
from dataclasses import dataclass
from typing import Dict, List, Optional

from app.platform_config import Credential, Group, PlatformConfig, Profile


@dataclass(frozen=True)
class Resolution:
    group: Group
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


def _strip_prefix(labels: List[str], prefix: str) -> Optional[str]:
    for label in labels:
        if prefix and label.startswith(prefix):
            value = label[len(prefix):].strip()
            if value:
                return value
    return None


def resolve(labels: List[str], cfg: PlatformConfig):
    """Resolve a job's labels to a group+profile, or explain the rejection.

    Returns Resolution or Rejection. Never raises on unknown group names - an
    unconfigured group is legal and inherits defaults.
    """
    if cfg.dynamic_label not in labels:
        return Rejection("missing_dynamic_label")

    group_name = _strip_prefix(labels, cfg.group_prefix)
    if not group_name:
        return Rejection("missing_group_label", {"expected_prefix": cfg.group_prefix, "labels": labels})

    group = cfg.group(group_name)

    profile_name = _strip_prefix(labels, cfg.profile_prefix) or group.profile
    profile = cfg.profiles.get(profile_name)
    if profile is None:
        return Rejection("unknown_profile", {"profile": profile_name, "known": sorted(cfg.profiles)})

    if group.max_runners <= 0:
        return Rejection("group_disabled", {"group": group_name})

    return Resolution(group=group, profile=profile, labels=labels)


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
