import os
import threading
import time
from pathlib import Path
from typing import Dict, List, Optional

import docker
from docker.errors import DockerException

from app.config import GROUP_LIMITS, GROUP_MAP, IMAGE_MAP, S, SUPPORTED_GROUPS, env_bool, logger
from app.github_client import registration_token
from app.metrics import ACTIVE, RUNNERS_STARTED, START_TIME

_docker_client = None
_docker_lock = threading.Lock()


def client_():
    """Connect to Docker on first use, not at import.

    Importing this module must stay side-effect free so the pure helpers can be
    tested without a Docker daemon, and so a dead daemon surfaces as a 503 from
    /healthz rather than a crash before the app object exists.
    """
    global _docker_client
    if _docker_client is None:
        with _docker_lock:
            if _docker_client is None:
                _docker_client = docker.from_env()
    return _docker_client


stop_event = threading.Event()


def labels_from_job(job: Dict) -> List[str]:
    raw = job.get("labels") or []
    labels = []
    for item in raw:
        if isinstance(item, str):
            labels.append(item)
        elif isinstance(item, dict) and item.get("name"):
            labels.append(item["name"])
    return list(dict.fromkeys(labels))


def select_group(labels: List[str]) -> Optional[str]:
    for label in labels:
        group = GROUP_MAP.get(label)
        if group in SUPPORTED_GROUPS:
            return group
    return None


def select_image(labels: List[str]) -> str:
    for label in labels:
        if label in IMAGE_MAP:
            return IMAGE_MAP[label]
    return S.default_image


def dynamic_containers(all_items: bool = False):
    return client_().containers.list(all=all_items, filters={"label": "winfo.dynamic-runner=true"})


def group_count(group: str) -> int:
    return len(client_().containers.list(filters={"label": ["winfo.dynamic-runner=true", f"winfo.runner-group={group}"]}))


def refresh_metrics() -> None:
    for group in SUPPORTED_GROUPS:
        ACTIVE.labels(group=group).set(group_count(group))


def host_auth_mounts() -> Dict[str, Dict[str, str]]:
    source_root = S.host_home
    options = {
        ".oci": ("/home/oci/.oci", "ro", "MOUNT_OCI_AUTH"),
        ".aws": ("/home/runner/.aws", "ro", "MOUNT_AWS_AUTH"),
        ".azure": ("/home/runner/.azure", "rw", "MOUNT_AZURE_AUTH"),
        ".kube": ("/home/oci/.kube", "ro", "MOUNT_KUBE_AUTH"),
        ".docker": ("/home/runner/.docker", "ro", "MOUNT_DOCKER_AUTH"),
        ".config/argocd": ("/home/runner/.config/argocd", "ro", "MOUNT_ARGOCD_AUTH"),
        ".gitconfig": ("/home/runner/.gitconfig", "ro", "MOUNT_GIT_CONFIG"),
    }
    mounts = {}
    for relative, (target, mode, toggle) in options.items():
        source = f"{source_root}/{relative}"
        if env_bool(toggle, True) and Path(source).exists():
            mounts[source] = {"bind": target, "mode": mode}
    return mounts


def start_runner(job: Dict, delivery: str) -> Dict:
    labels = labels_from_job(job)
    if S.required_label not in labels:
        return {"started": False, "reason": "missing_dynamic_label"}
    group = select_group(labels)
    if not group:
        return {"started": False, "reason": "missing_or_unsupported_group_label", "labels": labels}
    if len(dynamic_containers()) >= S.max_total:
        return {"started": False, "reason": "total_capacity_reached"}
    if group_count(group) >= GROUP_LIMITS.get(group, S.max_total):
        return {"started": False, "reason": "group_capacity_reached", "group": group}

    image = select_image(labels)
    job_id, run_id = str(job.get("id", "unknown")), str(job.get("run_id", "unknown"))
    name = f"winfo-gh-{group}-{job_id}-{int(time.time())}"
    volumes = {os.getenv("DOCKER_SOCKET", "/var/run/docker.sock"): {"bind": "/var/run/docker.sock", "mode": "rw"}}
    volumes.update(host_auth_mounts())

    environment = {
        "GITHUB_URL": S.github_org_url,
        "RUNNER_TOKEN": registration_token(),
        "RUNNER_NAME": name,
        "RUNNER_GROUP": group,
        "RUNNER_LABELS": ",".join(labels),
        "RUNNER_WORKDIR": "_work",
        "HOME": "/home/runner",
        "AZURE_CONFIG_DIR": "/home/runner/.azure",
        "OCI_CONFIG_FILE": "/home/oci/.oci/config",
        "KUBECONFIG": os.getenv("RUNNER_KUBECONFIG", "/home/oci/.kube/config"),
    }
    with START_TIME.labels(group=group).time():
        container = client_().containers.run(
            image=image, name=name, detach=True, environment=environment, volumes=volumes,
            labels={
                "winfo.dynamic-runner": "true", "winfo.runner-group": group,
                "winfo.github-job-id": job_id, "winfo.github-run-id": run_id,
                "winfo.webhook-delivery": delivery, "winfo.created-at": str(int(time.time())),
            },
            mem_limit=S.memory_limit, nano_cpus=int(S.cpu_limit * 1_000_000_000),
            pids_limit=S.pids_limit, auto_remove=False,
            security_opt=["no-new-privileges:true"],
        )
    RUNNERS_STARTED.labels(group=group, image=image).inc()
    refresh_metrics()
    logger.info("runner_started", extra={"runner": name, "group": group, "job_id": job_id, "image": image})
    return {"started": True, "runner": name, "group": group, "container_id": container.id}


def archive_and_remove(container, reason: str) -> None:
    Path(S.log_dir).mkdir(parents=True, exist_ok=True)
    try:
        logs = container.logs(stdout=True, stderr=True, timestamps=True)
        Path(S.log_dir, f"{container.name}.log").write_bytes(logs)
    except Exception:
        logger.exception("log_archive_failed", extra={"runner": container.name})
    try:
        container.remove(force=True)
        logger.info("runner_removed", extra={"runner": container.name, "reason": reason})
    except DockerException:
        logger.exception("runner_remove_failed", extra={"runner": container.name})


def reaper() -> None:
    while not stop_event.wait(S.cleanup_interval):
        now = int(time.time())
        for container in dynamic_containers(all_items=True):
            try:
                container.reload()
                created = int(container.labels.get("winfo.created-at", "0"))
                if container.status in {"exited", "dead"}:
                    archive_and_remove(container, "exited")
                elif created and now - created > S.stale_seconds:
                    archive_and_remove(container, "stale")
            except Exception:
                logger.exception("reaper_error", extra={"runner": getattr(container, "name", "unknown")})
        refresh_metrics()
