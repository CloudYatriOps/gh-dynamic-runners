"""Ephemeral runner lifecycle: provision, reap, reconcile.

Container labels use a configurable namespace so nothing here is tied to any
particular organisation's naming.
"""
import io
import json
import os
import re
import shutil
import tarfile
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

import docker
from docker.errors import DockerException

from app import database, execution_log, platform_config, secrets_store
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

RUNNER_UID = 10001
DOCKER_SOCKETS = ("/var/run/docker.sock", "/run/docker.sock")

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
            return _group_cache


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


def _is_tree_readable(path_str: str) -> bool:
    """Return True only if path_str and all nested files/dirs are readable by the controller UID."""
    is_dir = os.path.isdir(path_str)
    if not os.access(path_str, os.R_OK | (os.X_OK if is_dir else 0)):
        return False
    if not is_dir:
        return True
    try:
        for root, dirs, files in os.walk(path_str):
            for d in dirs:
                if not os.access(os.path.join(root, d), os.R_OK | os.X_OK):
                    return False
            for f in files:
                if not os.access(os.path.join(root, f), os.R_OK):
                    return False
    except OSError:
        return False
    return True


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
        content = None
        source_path = row.get("source") or ""
        if row.get("has_content"):
            try:
                full_row = database.get_credential_config(name, include_secret=True)
            except secrets_store.SecretsError:
                logger.error("credential_content_unreadable", extra={"component": "provisioning", "credential": name})
                continue
            content = (full_row or {}).get("content")
            if content is None:
                continue
        else:
            source_path = (row.get("source") or "").replace("${HOST_HOME}", host_home)
            if not safe_exists(source_path):
                for alt in ("/home/runner", "/root"):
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
            content=content,
        )
    return result


def credential_archive(credentials) -> bytes:
    """Tar of stored-content credentials, extracted at / inside a created runner container."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        for cred in credentials:
            data = cred.content.encode("utf-8")
            member = tarfile.TarInfo(cred.target.lstrip("/"))
            member.size = len(data)
            member.mode = 0o600 if cred.mode == "rw" else 0o400
            member.uid = member.gid = RUNNER_UID
            member.mtime = int(time.time())
            archive.addfile(member, io.BytesIO(data))
    return buffer.getvalue()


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
            runner_group=str(row.get("runner_group") or ""),
            runner_tags=list(row.get("runner_tags") or []),
            is_active=bool(row.get("is_active", True)),
            docker_socket=bool(row.get("docker_socket", False)),
            app_token=bool(row.get("app_token", False)),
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
    Example: octocat-default-build-20260831-152234

    Rules:
    - Never truncate meaningful actor values (for example a long actor login is preserved completely).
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


_START_LOCK = threading.Lock()
LIVE_CONTAINER_STATES = ("created", "running", "restarting")


def start_runner(job: Dict, delivery: str, repository: str = "", metadata: Optional[Dict] = None) -> Dict:
    """Provision one ephemeral runner for a queued job."""
    with _START_LOCK:
        return _start_runner(job, delivery, repository, metadata)


def _live_runner_for_job(job_id) -> bool:
    if not job_id:
        return False
    found = client_().containers.list(all=True, filters={"label": [f"{LABEL_MANAGED}=true", f"{LABEL_JOB}={job_id}"]})
    return any(getattr(c, "status", "") in LIVE_CONTAINER_STATES for c in found)


def _start_runner(job: Dict, delivery: str, repository: str, metadata: Optional[Dict]) -> Dict:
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

    if _live_runner_for_job(job_id):
        return {"started": False, "reason": "already_provisioned", "github_job_id": job_id}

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

    if missing:
        RUNNER_FAILURES.labels(group.name, "missing_required_credentials").inc()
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

    name = f"{generate_runner_name(actor, group.name, tag_str, max_len=57)}-{execution_id[:6]}"

    volumes = {}
    host_cred_mirrors = []
    for cred in mounts.values():
        if cred.content is None and cred.available() and safe_exists(cred.source):
            outside_runner_home = cred.target.startswith("/home/") and not (
                cred.target == "/home/runner" or cred.target.startswith("/home/runner/")
            )
            tree_ok = _is_tree_readable(cred.source)
            # Stage via /run/host-creds when the host tree isn't fully readable by UID 10001
            # OR when a read-only /home/<user>/... target lives outside /home/runner,
            # because Docker creates missing /home/<user> parent dirs as 0750 root:root.
            if not tree_ok or (cred.mode == "ro" and outside_runner_home):
                stage = f"/run/host-creds/{cred.name}"
                volumes[cred.source] = {"bind": stage, "mode": "ro"}
                host_cred_mirrors.append(f"{cred.name}={cred.target}")
            else:
                volumes[cred.source] = {"bind": cred.target, "mode": cred.mode}
    stored = [cred for cred in mounts.values() if cred.content is not None]

    host_work_dir = None
    docker_sock = next((s for s in DOCKER_SOCKETS if safe_exists(s)), None) if profile.docker_socket else None
    if docker_sock:
        volumes[docker_sock] = {"bind": "/var/run/docker.sock", "mode": "rw"}
        work_root = os.environ.get("RUNNER_WORK_ROOT", "/var/lib/gha-runner-work").rstrip("/")
        host_work_dir = f"{work_root}/{execution_id}"
        volumes[host_work_dir] = {"bind": "/home/runner/actions-runner/_work", "mode": "rw"}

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

    environment = {
        "JIT_CONFIG": jit["encoded_jit_config"],
        "EXECUTION_ID": execution_id,
        **cred_env,
    }
    if host_cred_mirrors:
        environment["HOST_CRED_MIRRORS"] = ";".join(host_cred_mirrors)
    if host_work_dir:
        environment["RUNNER_HOST_WORK_DIR"] = host_work_dir
    if profile.app_token:
        environment["GH_TOKEN"] = environment["GITHUB_TOKEN"] = api_token()

    docker_cred = mounts.get("docker")
    if (docker_cred is not None or profile.docker_socket) and "DOCKER_CONFIG" not in environment:
        environment["DOCKER_CONFIG"] = "/tmp/.docker-runner"

    database.record_execution(
        execution_id=execution_id, delivery_id=delivery, repository=repository,
        workflow_name=workflow_name, job_name=job_name,
        github_job_id=job_id, github_run_id=run_id, runner_name=name,
        runner_group=group.name, profile=profile.name, image=profile.image,
        labels=labels, state="provisioning", retry_count=int(meta.get("retry_count") or 0),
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

    extra_groups = []
    if docker_sock:
        extra_groups.append(str(os.stat(docker_sock).st_gid))
    for host_path in volumes:
        if host_path == docker_sock:
            continue
        try:
            gid = str(os.stat(host_path).st_gid)
            if gid not in extra_groups:
                extra_groups.append(gid)
        except OSError:
            pass

    try:
        with START_TIME.labels(group=group.name).time():
            container = client_().containers.create(
                image=profile.image, name=name,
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
                # In-container sudo is permitted for workflow steps (e.g. apt-get install, resolv.conf fixes).
                # To enable sudo inside the container, no-new-privileges must be disabled (or omitted)
                # and SETUID/SETGID capabilities must be retained.
                security_opt=["no-new-privileges:false"],
                read_only=False,
                group_add=extra_groups or None,
            )
            if stored:
                container.put_archive("/", credential_archive(stored))
            if environment.get("DOCKER_CONFIG") == "/tmp/.docker-runner":
                docker_cfg_bytes = b"{}\n"
                if docker_cred is not None and docker_cred.source:
                    host_cfg = Path(docker_cred.source) / "config.json"
                    try:
                        if host_cfg.is_file():
                            docker_cfg_bytes = host_cfg.read_bytes()
                    except OSError:
                        pass
                buf = io.BytesIO()
                with tarfile.open(fileobj=buf, mode="w") as archive:
                    dir_info = tarfile.TarInfo("tmp/.docker-runner")
                    dir_info.type = tarfile.DIRTYPE
                    dir_info.mode = 0o700
                    dir_info.uid = dir_info.gid = RUNNER_UID
                    dir_info.mtime = int(time.time())
                    archive.addfile(dir_info)
                    cfg_info = tarfile.TarInfo("tmp/.docker-runner/config.json")
                    cfg_info.size = len(docker_cfg_bytes)
                    cfg_info.mode = 0o600
                    cfg_info.uid = cfg_info.gid = RUNNER_UID
                    cfg_info.mtime = int(time.time())
                    archive.addfile(cfg_info, io.BytesIO(docker_cfg_bytes))
                container.put_archive("/", buf.getvalue())
            container.start()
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


# The runner prints one line per finished job to stdout, e.g.
#   "2026-12-11 10:01:00Z: Job build completed with result: Failed"
# Results: Succeeded, SucceededWithIssues, Failed, Canceled, Skipped, Abandoned.
_JOB_RESULT_RE = re.compile(r"completed with result: (\w+)")
JOB_RESULTS_OK = {"Succeeded", "SucceededWithIssues", "Skipped"}


def job_result_from_logs(raw) -> Optional[str]:
    """The result of the last job the runner reports in its container log, or None."""
    if not raw:
        return None
    text = raw.decode("utf-8", errors="replace") if isinstance(raw, (bytes, bytearray)) else str(raw)
    matches = _JOB_RESULT_RE.findall(text)
    return matches[-1] if matches else None


def exited_outcome(exit_code: Optional[int], job_result: Optional[str]) -> Dict:
    """State fields for a runner container that exited on its own.

    The runner process exits 0 after its one job whether that job passed or
    failed, so a clean exit code alone does not mean the job succeeded: the
    job result it logged decides. Without a logged result, the exit code is all
    there is to go on.
    """
    if exit_code != 0:
        return {"state": "failed", "exit_code": exit_code,
                "failure_reason": f"runner_exit_code:{exit_code if exit_code is not None else 'unknown'}"}
    if job_result and job_result not in JOB_RESULTS_OK:
        return {"state": "failed", "exit_code": exit_code, "failure_reason": f"job_result:{job_result}"}
    return {"state": "completed", "exit_code": exit_code, "failure_reason": None}


def archive_and_remove(container, reason: str) -> None:
    execution_id = container.labels.get(LABEL_EXECUTION, "")
    log_path = None
    exit_code = None
    job_result = None
    try:
        container.reload()
        exit_code = (getattr(container, "attrs", None) or {}).get("State", {}).get("ExitCode")
    except Exception:
        logger.exception("exit_code_read_failed", extra={"component": "cleanup", "runner": container.name})
    try:
        raw = container.logs(stdout=True, stderr=True, timestamps=True)
        job_result = job_result_from_logs(raw)
        if execution_id:
            log_path = execution_log.write_container_logs(execution_id, raw)
    except Exception:
        logger.exception("log_archive_failed", extra={"component": "cleanup", "runner": container.name})
    try:
        container.remove(force=True)
        if execution_id:
            execution_log.append(execution_id, "cleanup", "container removed", reason=reason,
                                 exit_code=exit_code, job_result=job_result)
            fields = {"completed_at": datetime.now(timezone.utc), "log_path": log_path}
            if reason == "exited":
                fields.update(exited_outcome(exit_code, job_result))
                # Mail only when the runner itself broke (non-zero exit); a job
                # that failed on a working runner is GitHub's to report.
                if exit_code != 0:
                    try:
                        from app.mailer import send_notification
                        exec_rec = database.get_execution(execution_id) or {}
                        repo = exec_rec.get("repository") or "unknown"
                        wf = exec_rec.get("workflow_name") or exec_rec.get("job_name") or container.name
                        send_notification(
                            "runner_failure",
                            f"[GHA Runners] Runner failed: {repo} ({wf})",
                            f"Runner {container.name} exited with code {exit_code}.\nRepository: {repo}\nWorkflow: {wf}\nExecution ID: {execution_id}\n",
                        )
                    except Exception:
                        pass
            else:
                fields.update(state=reason, exit_code=exit_code)
            database.update_execution(execution_id, **fields)
        logger.info("runner_removed", extra={
            "component": "cleanup", "execution_id": execution_id,
            "runner": container.name, "reason": reason,
        })
    except DockerException:
        logger.exception("runner_remove_failed", extra={"component": "cleanup", "runner": container.name})


def live_container_logs(execution_id: str, tail: int = 500) -> str:
    """Return live stdout/stderr from a running or un-archived runner container."""
    if not execution_id:
        return ""
    try:
        found = client_().containers.list(
            all=True,
            filters={"label": [f"{LABEL_MANAGED}=true", f"{LABEL_EXECUTION}={execution_id}"]},
        )
        if not found:
            return ""
        raw = found[0].logs(stdout=True, stderr=True, timestamps=True, tail=tail)
        return raw.decode("utf-8", errors="replace") if isinstance(raw, (bytes, bytearray)) else str(raw or "")
    except Exception:
        return ""


def busy_runner_names() -> Optional[set]:
    """Names of runners GitHub reports as executing a job; None when GitHub cannot be asked."""
    try:
        return {r.get("name", "") for r in list_org_runners() if r.get("busy")}
    except Exception:
        logger.exception("busy_runner_lookup_failed", extra={"component": "cleanup"})
        return None


def executing_job(container, busy: Optional[set]) -> bool:
    """A running container is treated as executing a job unless GitHub says its runner is not busy."""
    return container.status == "running" and (busy is None or container.name in busy)


def reap_once() -> int:
    """Remove exited containers, and stale ones that are not executing a job."""
    removed = 0
    now = int(time.time())
    stale_after = settings().stale_seconds
    busy = busy_runner_names()
    for container in managed_containers(all_items=True):
        try:
            container.reload()
            created = int(container.labels.get(LABEL_CREATED, "0"))
            if container.status in {"exited", "dead"}:
                archive_and_remove(container, "exited")
                removed += 1
            elif created and now - created > stale_after and not executing_job(container, busy):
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
        if not is_managed and database.available():
            is_managed = bool(database.get_execution_by_runner_name(name))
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
    """Managed containers older than the threshold whose runner GitHub reports as not busy.

    When GitHub cannot be asked, every running container is treated as busy and left alone.
    """
    result = []
    now = int(time.time())
    busy = busy_runner_names()
    for container in managed_containers():
        created = int(container.labels.get(LABEL_CREATED, "0"))
        if not created or now - created <= idle_threshold_secs:
            continue
        if executing_job(container, busy):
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
    last_retention_sweep = 0.0
    while not stop_event.wait(interval):
        try:
            reap_once()
            reconcile_offline_runners()
            refresh_metrics()
        except Exception:
            logger.exception("reaper_cycle_failed", extra={"component": "cleanup"})
        try:
            now_ts = time.monotonic()
            if now_ts - last_retention_sweep >= 900:
                ret_cfg = database.get_retention_settings()
                if ret_cfg.get("enabled", True):
                    deleted = database.purge_old_data(ret_cfg.get("retention_hours", 24))
                    logger.info("retention_sweep_complete", extra={"component": "cleanup", "deleted": deleted})
                last_retention_sweep = now_ts
        except Exception:
            logger.exception("retention_sweep_failed", extra={"component": "cleanup"})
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
        if container.labels.get(LABEL_MANAGED) != "true":
            logger.warning("runner_termination_refused_unmanaged", extra={"component": "runners", "identifier": identifier})
            return False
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
