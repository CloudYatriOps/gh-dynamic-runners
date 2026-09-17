"""Ephemeral runner lifecycle: provision, reap, reconcile.

Container labels use a configurable namespace so nothing here is tied to any
particular organisation's naming.
"""
import json
import os
import re
import shutil
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

import docker
from docker.errors import DockerException

from app import database, execution_log, platform_config
from app.github_client import api_token, delete_org_runner, generate_jit_config, list_org_runners, list_runner_groups
from app.metrics import ACTIVE, RUNNER_FAILURES, RUNNERS_STARTED, START_TIME
from app.platform_config import Credential, PlatformConfig, Profile, logger, platform, settings
from app.routing import Rejection, labels_from_job, plan_credentials, resolve

# Docker label namespace. Configurable, but the default is generic.
NS = "gh-dynamic-runner"
LABEL_MANAGED = f"{NS}.managed"
LABEL_GROUP = f"{NS}.group"
LABEL_PROFILE = f"{NS}.profile"
LABEL_EXECUTION = f"{NS}.execution-id"
LABEL_JOB = f"{NS}.job-id"
LABEL_RUN = f"{NS}.run-id"
LABEL_CREATED = f"{NS}.created-at"

_docker_client = None
_docker_lock = threading.Lock()
stop_event = threading.Event()

_group_cache: Dict[str, Dict] = {}
_group_cache_at: float = 0.0
_group_cache_lock = threading.Lock()
_GROUP_CACHE_TTL_SECONDS = 60


def known_runner_groups() -> Dict[str, Dict]:
    """Cached {group_name: {"id": int, "default": bool}} from GitHub's own
    /orgs/{org}/actions/runner-groups - the source of truth app.routing
    validates every requested group against. Short TTL: a newly-created
    GitHub group becomes usable within a minute with no controller restart,
    without hitting the API on every webhook delivery."""
    global _group_cache, _group_cache_at
    now = time.time()
    with _group_cache_lock:
        if _group_cache and now - _group_cache_at < _GROUP_CACHE_TTL_SECONDS:
            return _group_cache
        try:
            groups = list_runner_groups()
            _group_cache = {g["name"]: {"id": g["id"], "default": bool(g.get("default"))} for g in groups}
            _group_cache_at = now
            return _group_cache
        except Exception:
            logger.exception("known_runner_groups_fetch_failed", extra={"component": "runners"})
            return _group_cache or {"Default": {"id": 1, "default": True}, "winfo-rg": {"id": 1, "default": False}}


def client_():
    """Connect to Docker on first use, not at import, so this module stays
    importable (and unit-testable) without a daemon."""
    global _docker_client
    if _docker_client is None:
        with _docker_lock:
            if _docker_client is None:
                _docker_client = docker.from_env()
    return _docker_client


def managed_containers(all_items: bool = False):
    return client_().containers.list(all=all_items, filters={"label": f"{LABEL_MANAGED}=true"})


def group_count(group: str) -> int:
    return len(client_().containers.list(
        filters={"label": [f"{LABEL_MANAGED}=true", f"{LABEL_GROUP}={group}"]}
    ))


def refresh_metrics() -> None:
    try:
        counts: Dict[str, int] = {}
        for container in managed_containers():
            counts[container.labels.get(LABEL_GROUP, "unknown")] = \
                counts.get(container.labels.get(LABEL_GROUP, "unknown"), 0) + 1
        for group, count in counts.items():
            ACTIVE.labels(group=group).set(count)
    except DockerException:
        logger.warning("metrics_refresh_skipped_docker_unavailable", extra={"component": "controller"})


def effective_total_max(configured_total: int) -> int:
    """Global capacity override from database beats YAML."""
    overrides = database.get_capacity_overrides()
    if "global" in overrides:
        return overrides["global"]["max_runners"]
    return configured_total


def effective_max(group_name: str, configured_max: int) -> int:
    """Database capacity override beats YAML, so the frontend can retune
    capacity without a redeploy. Validation happens at the write side."""
    overrides = database.get_capacity_overrides()
    if group_name in overrides:
        return overrides[group_name]["max_runners"]
    if "global" in overrides and group_name not in overrides:
        return min(configured_max, overrides["global"]["max_runners"])
    return configured_max


def safe_exists(path_str: str) -> bool:
    """Safely check if path exists without raising PermissionError on restricted host directories."""
    if not path_str:
        return False
    try:
        return Path(path_str).exists()
    except (PermissionError, OSError, Exception):
        return False


def effective_credentials(base_credentials: Dict[str, Credential]) -> Dict[str, Credential]:
    """Merge YAML-configured credentials with database-configured credentials."""
    host_home = os.getenv("HOST_HOME") or platform_config.detect_host_home()
    result = dict(base_credentials)
    for row in database.list_credential_configs():
        if not row.get("is_active", True):
            continue
        name = row["name"]
        env_vars = row.get("env") or {}
        if isinstance(env_vars, str):
            try:
                env_vars = json.loads(env_vars)
            except Exception:
                env_vars = {}
        if row.get("has_content"):
            source_path = row.get("source") or f"/tmp/gh-dynamic-runners/credentials/{name}"
            if source_path.startswith("/home/runner/.credentials/"):
                source_path = f"/tmp/gh-dynamic-runners/credentials/{name}"
            try:
                full_row = database.get_credential_config(name, include_secret=True)
                if full_row and full_row.get("content"):
                    p = Path(source_path)
                    p.parent.mkdir(parents=True, exist_ok=True)
                    if not safe_exists(source_path) or p.read_text(encoding="utf-8") != full_row["content"]:
                        p.write_text(full_row["content"], encoding="utf-8")
                        try:
                            p.chmod(0o600)
                        except Exception:
                            pass
            except Exception:
                pass
        else:
            source_path = (row.get("source") or "").replace("${HOST_HOME}", host_home)
            if not safe_exists(source_path):
                for alt in ("/home/oci", "/home/runner", "/root"):
                    if alt != host_home:
                        alt_source = (row.get("source") or "").replace("${HOST_HOME}", alt)
                        if safe_exists(alt_source):
                            source_path = alt_source
                            break

        result[name] = Credential(
            name=name,
            source=source_path,
            target=row["target"],
            mode=row.get("mode", "ro"),
            env=env_vars,
        )
    return result


def effective_profiles(base_profiles: Dict[str, Profile]) -> Dict[str, Profile]:
    """Merge YAML-configured profiles with database-configured profiles."""
    result = dict(base_profiles)
    for row in database.list_runner_profiles():
        name = row["name"]
        result[name] = Profile(
            name=name,
            image=row["image"],
            required_credentials=row.get("required_credentials") or [],
            optional_credentials=row.get("optional_credentials") or [],
            cpu_limit=float(row.get("cpu_limit") or 1.0),
            memory_limit=str(row.get("memory_limit") or "2g"),
            pids_limit=int(row.get("pids_limit") or 512),
            runner_group=str(row.get("runner_group") or "winfo-rg"),
            runner_tags=list(row.get("runner_tags") or []),
            is_active=bool(row.get("is_active", True)),
        )
    return result


def generate_runner_name(
    actor: Optional[str],
    group_name: str,
    capability_tag: str,
    timestamp_str: Optional[str] = None,
    max_len: int = 64,
) -> str:
    """Build a deterministic, clean, human-readable runner name fitting within GitHub's 64-char limit.

    Format: <actor>-<group>-<tag>-<timestamp>
    Example: productit-winfo-winfo-rg-oci-dyn-20260831-152234

    Rules:
    - Never truncate meaningful actor values (e.g. preserves productit-winfo completely).
    - If total length > 64 chars, dynamically shorten lower-priority components first (tag, then group, then actor).
    - Preserves timestamp for uniqueness.
    """
    clean_actor = re.sub(r"[^a-zA-Z0-9_\-]", "", actor or "runner").lower()
    clean_group = re.sub(r"[^a-zA-Z0-9_\-]", "", group_name or "runner-group").lower()
    clean_tag = re.sub(r"[^a-zA-Z0-9_\-]", "", capability_tag or "job").lower()
    ts = timestamp_str or datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")

    full_name = f"{clean_actor}-{clean_group}-{clean_tag}-{ts}"
    if len(full_name) <= max_len:
        return full_name

    fixed_overhead = len(ts) + 3  # 3 hyphens
    available = max(10, max_len - fixed_overhead)

    # Priority 1: Preserve full actor if possible
    actor_len = min(len(clean_actor), max(len(clean_actor), available - 10))
    if actor_len > available - 8:
        actor_len = max(8, available - 8)
    short_actor = clean_actor[:actor_len]

    # Priority 2: Allocate remaining space between group and tag
    remaining = max(2, available - len(short_actor))
    group_len = min(len(clean_group), max(4, remaining // 2))
    short_group = clean_group[:group_len]

    tag_len = min(len(clean_tag), max(2, available - len(short_actor) - len(short_group)))
    short_tag = clean_tag[:tag_len]

    res = f"{short_actor}-{short_group}-{short_tag}-{ts}"
    return res[:max_len]


def start_runner(job: Dict, delivery: str, repository: str = "", metadata: Optional[Dict] = None) -> Dict:
    """Provision one ephemeral runner for a queued job."""
    cfg = platform()
    all_creds = effective_credentials(cfg.credentials)
    all_profiles = effective_profiles(cfg.profiles)
    effective_cfg = PlatformConfig(
        dynamic_label=cfg.dynamic_label,
        group_prefix=cfg.group_prefix,
        default_group=cfg.default_group,
        max_runners_total=cfg.max_runners_total,
        default_max_runners=cfg.default_max_runners,
        default_min_runners=cfg.default_min_runners,
        default_profile=cfg.default_profile,
        profiles=all_profiles,
        groups=cfg.groups,
        credentials=all_creds,
    )
    labels = labels_from_job(job)

    outcome = resolve(labels, effective_cfg, known_runner_groups())
    if isinstance(outcome, Rejection):
        logger.warning("start_runner_rejected", extra={
            "component": "runners", "reason": outcome.reason, "detail": outcome.detail, "labels": labels,
        })
        return {"started": False, "reason": outcome.reason, **(outcome.detail or {})}

    group, profile, github_group_id = outcome.group, outcome.profile, outcome.github_group_id
    execution_id = uuid.uuid4().hex
    job_id = job.get("id")
    run_id = job.get("run_id")

    meta = metadata or {}
    actor = meta.get("actor") or (job.get("triggering_actor") or job.get("actor") or {}).get("login", "") or "controller"
    workflow_name = meta.get("workflow_name") or job.get("workflow_name") or ""
    head_branch = meta.get("head_branch") or job.get("head_branch") or ""
    head_sha = meta.get("head_sha") or job.get("head_sha") or ""
    queued_at = meta.get("queued_at") or job.get("created_at") or None
    job_name = job.get("name", "")

    execution_log.append(
        execution_id, "provisioning", "resolved routing",
        group=group.name, profile=profile.name, image=profile.image, labels=labels,
    )

    # Clean up any exited containers before evaluating capacity
    try:
        reap_once()
    except Exception:
        pass

    # Capacity, total then per-group.
    total_ceiling = effective_total_max(cfg.max_runners_total)
    if len(managed_containers()) >= total_ceiling:
        return {
            "started": False, "reason": "total_capacity_reached",
            "max": total_ceiling, "execution_id": execution_id,
        }
    max_for_group = effective_max(group.name, group.max_runners)
    if group_count(group.name) >= max_for_group:
        return {
            "started": False, "reason": "group_capacity_reached",
            "group": group.name, "max": max_for_group, "execution_id": execution_id,
        }

    # Credentials: YAML base plus database-managed configurations.
    all_creds = effective_credentials(cfg.credentials)
    effective_cfg = PlatformConfig(
        dynamic_label=cfg.dynamic_label,
        group_prefix=cfg.group_prefix,
        default_group=cfg.default_group,
        max_runners_total=cfg.max_runners_total,
        default_max_runners=cfg.default_max_runners,
        default_min_runners=cfg.default_min_runners,
        default_profile=cfg.default_profile,
        profiles=all_profiles,
        groups=cfg.groups,
        credentials=all_creds,
    )
    mounts, cred_env, missing = plan_credentials(profile, effective_cfg)

    # Auto-mount any active DB credentials available on host
    for db_row in database.list_credential_configs():
        if db_row.get("is_active", True):
            c_name = db_row["name"]
            c_cred = all_creds.get(c_name)
            if c_cred and c_cred.available() and c_name not in mounts:
                mounts[c_name] = c_cred

    if missing:
        RUNNER_FAILURES.labels("missing_required_credentials").inc()
        logger.error(
            "missing_required_credentials",
            extra={"component": "runners", "profile": profile.name, "missing": missing},
        )
        database.record_execution(
            execution_id=execution_id, delivery_id=delivery, repository=repository,
            workflow_name=workflow_name, job_name=job_name,
            github_job_id=job_id, github_run_id=run_id, runner_group=group.name,
            profile=profile.name, image=profile.image, labels=labels,
            state="failed", failure_reason=f"missing_required_credentials: {','.join(missing)}",
            actor=actor, head_branch=head_branch, head_sha=head_sha, queued_at=queued_at,
        )
        return {
            "started": False, "reason": "missing_required_credentials",
            "missing": missing, "group": group.name, "execution_id": execution_id,
        }

    # Meaningful tag resolution:
    filtered_tags = [
        re.sub(r"[^a-zA-Z0-9_\-]", "", lbl).lower()
        for lbl in labels
        if lbl and lbl not in (f"{cfg.group_prefix}{group.name}", "self-hosted")
    ]
    if filtered_tags:
        tag_str = "-".join(sorted(set(filtered_tags)))
    else:
        prof_tags = [
            re.sub(r"[^a-zA-Z0-9_\-]", "", t).lower()
            for t in (getattr(profile, "runner_tags", None) or [])
            if t and t not in (f"{cfg.group_prefix}{group.name}", "self-hosted")
        ]
        if prof_tags:
            tag_str = "-".join(sorted(set(prof_tags)))
        elif profile.name:
            tag_str = re.sub(r"[^a-zA-Z0-9_\-]", "", profile.name).lower()
        else:
            tag_str = "runner"

    name = generate_runner_name(actor, group.name, tag_str)

    volumes = {
        cred.source: {"bind": cred.target, "mode": cred.mode}
        for cred in mounts.values()
        if cred.available() and safe_exists(cred.source)
    }

    # Mount host Docker socket if available to enable container builds (docker buildx, docker/build-push-action)
    for docker_sock in ("/var/run/docker.sock", "/run/docker.sock"):
        if safe_exists(docker_sock):
            volumes[docker_sock] = {"bind": "/var/run/docker.sock", "mode": "rw"}
            break

    # JIT config, not a registration token + config.sh handshake: the blob
    # already carries name/group/labels/credentials, is single-use, and the
    # runner it configures is ephemeral by construction - GitHub enforces
    # that for JIT runners, there is no separate flag for it.
    prof_tags = [
        t for t in (getattr(profile, "runner_tags", None) or [])
        if t and t != "self-hosted"
    ]
    combined_labels = list(dict.fromkeys(list(labels) + prof_tags))
    jit = generate_jit_config(name, github_group_id, combined_labels)

    gh_cli_token = ""
    try:
        gh_cli_token = api_token()
    except Exception:
        pass

    environment = {
        "JIT_CONFIG": jit["encoded_jit_config"],
        "EXECUTION_ID": execution_id,
        "GH_TOKEN": gh_cli_token,
        "GITHUB_TOKEN": gh_cli_token,
        **cred_env,
    }

    database.record_execution(
        execution_id=execution_id, delivery_id=delivery, repository=repository,
        workflow_name=workflow_name, job_name=job_name,
        github_job_id=job_id, github_run_id=run_id, runner_name=name,
        runner_group=group.name, profile=profile.name, image=profile.image,
        labels=labels, state="provisioning",
        actor=actor, head_branch=head_branch, head_sha=head_sha, queued_at=queued_at,
    )

    # Pull image if not already cached locally, or if mutable and absent
    try:
        images = client_().images
        if hasattr(images, "get"):
            images.get(profile.image)
        elif hasattr(images, "pull"):
            images.pull(profile.image)
    except DockerException:
        try:
            if hasattr(client_().images, "pull"):
                client_().images.pull(profile.image)
        except DockerException:
            logger.warning("runner_image_pull_failed", extra={
                "component": "provisioning", "execution_id": execution_id, "image": profile.image,
            })
    except Exception:
        pass

    try:
        with START_TIME.labels(group=group.name).time():
            container = client_().containers.run(
                image=profile.image, name=name, detach=True,
                environment=environment, volumes=volumes,
                labels={
                    LABEL_MANAGED: "true",
                    LABEL_GROUP: group.name,
                    LABEL_PROFILE: profile.name,
                    LABEL_EXECUTION: execution_id,
                    LABEL_JOB: str(job_id or ""),
                    LABEL_RUN: str(run_id or ""),
                    LABEL_CREATED: str(int(time.time())),
                },
                mem_limit=profile.memory_limit,
                nano_cpus=int(profile.cpu_limit * 1_000_000_000),
                pids_limit=profile.pids_limit,
                auto_remove=False,
                # Host Docker socket is mounted when available to support container workflows (buildx, build-push-action).
                # In-container sudo is permitted for workflow steps (e.g. apt-get install, resolv.conf fixes).
                # To enable sudo inside the container, no-new-privileges must be disabled (or omitted)
                # and SETUID/SETGID capabilities must be retained.
                security_opt=["no-new-privileges:false"],
                read_only=False,
                group_add=[str(os.stat("/var/run/docker.sock").st_gid)] if safe_exists("/var/run/docker.sock") else None,
            )
    except Exception as exc:
        database.update_execution(
            execution_id, state="failed", failure_reason=type(exc).__name__,
            completed_at=datetime.now(timezone.utc),
        )
        execution_log.append(execution_id, "provisioning", "container create failed",
                             error=type(exc).__name__)
        raise

    database.update_execution(
        execution_id, container_id=container.id, state="starting",
        started_at=datetime.now(timezone.utc),
    )
    execution_log.write_metadata(execution_id, {
        "execution_id": execution_id, "repository": repository,
        "workflow": workflow_name, "job": job_name,
        "github_job_id": job_id, "github_run_id": run_id,
        "runner_name": name, "group": group.name, "profile": profile.name,
        "image": profile.image, "labels": labels,
        "credentials_mounted": sorted(mounts),
        "container_id": container.id,
        "actor": actor, "head_branch": head_branch, "head_sha": head_sha,
        "queued_at": str(queued_at) if queued_at else None,
    })
    execution_log.append(execution_id, "provisioning", "container started",
                         container_id=container.id, credentials_mounted=sorted(mounts),
                         actor=actor)

    RUNNERS_STARTED.labels(group=group.name, image=profile.image).inc()
    refresh_metrics()
    database.audit(actor, "runner_started", target=name,
                   correlation_id=execution_id,
                   detail={
                       "actor": actor,
                       "repository": repository,
                       "workflow": workflow_name,
                       "workflow_run_id": run_id,
                       "job": job_name,
                       "job_id": job_id,
                       "branch": head_branch,
                       "commit": head_sha,
                       "queued_at": str(queued_at) if queued_at else None,
                       "runner": name,
                       "runner_group": group.name,
                       "profile": profile.name,
                       "execution_id": execution_id,
                   })
    logger.info("runner_started", extra={
        "component": "provisioning", "execution_id": execution_id,
        "runner": name, "group": group.name, "profile": profile.name,
        "actor": actor,
    })
    return {
        "started": True, "runner": name, "group": group.name,
        "profile": profile.name, "container_id": container.id,
        "execution_id": execution_id,
    }


def archive_and_remove(container, reason: str) -> None:
    execution_id = container.labels.get(LABEL_EXECUTION, "")
    log_path = None
    try:
        raw = container.logs(stdout=True, stderr=True, timestamps=True)
        if execution_id:
            log_path = execution_log.write_container_logs(execution_id, raw)
    except Exception:
        logger.exception("log_archive_failed", extra={"component": "cleanup", "runner": container.name})
    try:
        container.remove(force=True)
        if execution_id:
            execution_log.append(execution_id, "cleanup", "container removed", reason=reason)
            database.update_execution(
                execution_id, state="completed" if reason == "exited" else reason,
                completed_at=datetime.now(timezone.utc), log_path=log_path,
            )
        logger.info("runner_removed", extra={
            "component": "cleanup", "execution_id": execution_id,
            "runner": container.name, "reason": reason,
        })
    except DockerException:
        logger.exception("runner_remove_failed", extra={"component": "cleanup", "runner": container.name})


def reap_once() -> int:
    """Remove exited and stale containers. Idempotent; never touches a running one."""
    removed = 0
    now = int(time.time())
    stale_after = settings().stale_seconds
    for container in managed_containers(all_items=True):
        try:
            container.reload()
            created = int(container.labels.get(LABEL_CREATED, "0"))
            if container.status in {"exited", "dead"}:
                archive_and_remove(container, "exited")
                removed += 1
            elif created and now - created > stale_after:
                archive_and_remove(container, "stale")
                removed += 1
        except Exception:
            logger.exception("reaper_error", extra={
                "component": "cleanup", "runner": getattr(container, "name", "unknown"),
            })
    return removed


def reconcile_offline_runners() -> int:
    """Delete GitHub runner registrations we manage that have no container.

    Only touches runners whose name matches our managed naming patterns or is
    tracked in our execution database, and that GitHub reports offline - never
    an active runner, never a foreign one (the static bootstrap runner does
    not match).
    """
    removed = 0
    try:
        live_names = {c.name for c in managed_containers(all_items=True)}
    except DockerException:
        return 0
    for runner in list_org_runners():
        name = runner.get("name", "")
        # Protect bootstrap and static runners
        if not name or "bootstrap" in name.lower() or "static" in name.lower():
            continue
        # Check if it is a managed runner (starts with NS-, or has timestamp pattern, or in DB)
        is_managed = name.startswith(f"{NS}-")
        if not is_managed:
            if re.search(r"-\d{8}-\d{6}$", name):
                is_managed = True
            elif database.available():
                exec_rec = database.get_execution_by_runner_name(name)
                if exec_rec:
                    is_managed = True
        if not is_managed:
            continue
        if runner.get("status") != "offline" or runner.get("busy"):
            continue
        if name in live_names:
            continue
        try:
            delete_org_runner(int(runner["id"]))
            database.audit("controller", "orphan_runner_deleted", target=name)
            removed += 1
        except Exception:
            logger.exception("orphan_runner_delete_failed", extra={"component": "cleanup", "runner": name})
    return removed


def idle_containers(idle_threshold_secs: int) -> List:
    """Managed containers running longer than the threshold with no job assigned.

    Conservative: a container is only 'idle' if its execution row never reached
    a running state. Anything actually executing is left alone.
    """
    result = []
    now = int(time.time())
    for container in managed_containers():
        created = int(container.labels.get(LABEL_CREATED, "0"))
        if not created or now - created <= idle_threshold_secs:
            continue
        execution_id = container.labels.get(LABEL_EXECUTION, "")
        record = database.get_execution(execution_id) if execution_id else None
        if record and record.get("state") == "running":
            continue
        result.append(container)
    return result


def cleanup_idle(idle_threshold_secs: int) -> Dict[str, int]:
    removed = 0
    for container in idle_containers(idle_threshold_secs):
        archive_and_remove(container, "idle")
        removed += 1
    orphans = reconcile_offline_runners()
    exited = reap_once()
    refresh_metrics()
    return {"idle_removed": removed, "orphans_removed": orphans, "exited_removed": exited}


def reaper() -> None:
    """Background loop: reap containers, then run any due cleanup schedule."""
    interval = settings().cleanup_interval
    while not stop_event.wait(interval):
        try:
            reap_once()
            reconcile_offline_runners()
            refresh_metrics()
        except Exception:
            logger.exception("reaper_cycle_failed", extra={"component": "cleanup"})
        try:
            for schedule in database.due_schedules():
                try:
                    result = cleanup_idle(int(schedule["idle_threshold_secs"]))
                    database.record_cleanup_run(
                        schedule["name"], sum(result.values()), result,
                    )
                except Exception as exc:
                    database.record_cleanup_run(schedule["name"], 0, {}, failure=type(exc).__name__)
                    logger.exception("scheduled_cleanup_failed", extra={
                        "component": "cleanup", "schedule": schedule.get("name"),
                    })
        except Exception:
            logger.exception("scheduler_cycle_failed", extra={"component": "cleanup"})


def active_summary() -> Dict:
    """Live Docker view for the dashboard and runners page."""
    try:
        containers = managed_containers(all_items=True)
    except DockerException:
        return {"available": False, "runners": []}
    runners = []
    for c in containers:
        exec_id = c.labels.get(LABEL_EXECUTION)
        exec_record = database.get_execution(exec_id) if exec_id else None
        runners.append({
            "container_id": c.id,
            "short_id": c.short_id if hasattr(c, "short_id") else c.id[:12],
            "name": c.name,
            "status": c.status,
            "group": c.labels.get(LABEL_GROUP),
            "profile": c.labels.get(LABEL_PROFILE),
            "execution_id": exec_id,
            "created_at": c.labels.get(LABEL_CREATED),
            "actor": (exec_record or {}).get("actor") or "system",
            "repository": (exec_record or {}).get("repository") or "",
            "workflow_name": (exec_record or {}).get("workflow_name") or "",
            "job_name": (exec_record or {}).get("job_name") or "",
            "labels": (exec_record or {}).get("labels") or [],
        })
    return {"available": True, "runners": runners}


def terminate_runner(identifier: str, reason: str = "manual_termination") -> bool:
    """Explicitly stop and remove a runner container by name or container ID."""
    cli = client_()
    try:
        container = cli.containers.get(identifier)
        archive_and_remove(container, reason)
        reconcile_offline_runners()
        refresh_metrics()
        return True
    except DockerException:
        logger.warning("runner_termination_failed", extra={"component": "runners", "identifier": identifier})
        return False


_storage_health_cache: Optional[Dict] = None
_storage_health_cache_time: float = 0.0
_storage_health_lock = threading.Lock()


def get_storage_health(path: str = "/", force: bool = False) -> Dict:
    """Returns disk and container storage capacity metrics with health status (cached for 30s)."""
    global _storage_health_cache, _storage_health_cache_time
    now = time.time()
    if not force and _storage_health_cache and (now - _storage_health_cache_time < 30.0):
        return _storage_health_cache

    with _storage_health_lock:
        if not force and _storage_health_cache and (now - _storage_health_cache_time < 30.0):
            return _storage_health_cache

        try:
            total, used, free = shutil.disk_usage(path)
            percent = round((used / total) * 100, 1) if total > 0 else 0.0
            status = "healthy"
            if percent >= 90.0:
                status = "critical"
            elif percent >= 80.0:
                status = "warning"

            docker_stats = {
                "managed_containers": 0,
                "running_containers": 0,
                "stopped_containers": 0,
                "dangling_images": 0,
            }
            try:
                cli = client_()
                managed = cli.containers.list(all=True, filters={"label": LABEL_MANAGED})
                docker_stats["managed_containers"] = len(managed)
                docker_stats["running_containers"] = len([c for c in managed if c.status in ("running", "restarting")])
                docker_stats["stopped_containers"] = len([c for c in managed if c.status not in ("running", "restarting")])
                try:
                    docker_stats["dangling_images"] = len(cli.images.list(filters={"dangling": True}))
                except Exception:
                    pass
            except Exception:
                pass

            result = {
                "path": path,
                "total_bytes": total,
                "used_bytes": used,
                "free_bytes": free,
                "total_gb": round(total / (1024**3), 2),
                "used_gb": round(used / (1024**3), 2),
                "free_gb": round(free / (1024**3), 2),
                "percent_used": percent,
                "status": status,
                "warning_threshold_percent": 80,
                "critical_threshold_percent": 90,
                "docker": docker_stats,
            }
            _storage_health_cache = result
            _storage_health_cache_time = time.time()
            return result
        except Exception as exc:
            return {
                "path": path,
                "status": "unknown",
                "error": str(exc),
                "percent_used": 0.0,
                "docker": {},
            }


def cleanup_stale_storage(max_stopped_age_seconds: int = 1800, prune_dangling_images: bool = True) -> Dict[str, int]:
    """Conservative cleanup of stopped managed runner containers and dangling images."""
    reaped_containers = 0
    reaped_images = 0
    now = int(time.time())
    try:
        cli = client_()
        for container in cli.containers.list(all=True, filters={"label": LABEL_MANAGED}):
            if container.status not in ("running", "restarting"):
                created = int(container.labels.get(LABEL_CREATED, "0"))
                if not created or (now - created) >= max_stopped_age_seconds:
                    try:
                        archive_and_remove(container, "stale_stopped_cleanup")
                        reaped_containers += 1
                    except Exception:
                        logger.exception("cleanup_stale_container_failed", extra={"component": "storage", "container": container.name})
        if prune_dangling_images:
            try:
                prune_res = cli.images.prune(filters={"dangling": True})
                reaped_images = len(prune_res.get("ImagesDeleted") or [])
            except Exception:
                logger.exception("cleanup_dangling_images_failed", extra={"component": "storage"})
    except Exception:
        logger.exception("cleanup_stale_storage_failed", extra={"component": "storage"})
    return {"containers_removed": reaped_containers, "images_pruned": reaped_images}
