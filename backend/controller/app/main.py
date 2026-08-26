import hashlib
import hmac
import json
import logging
import os
import signal
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional

import docker
import jwt
import requests
from docker.errors import DockerException, ImageNotFound
from flask import Flask, abort, jsonify, request
from prometheus_client import Counter, Gauge, Histogram, start_http_server
from pythonjsonlogger import jsonlogger


def env_bool(name: str, default: bool = False) -> bool:
    return os.getenv(name, str(default)).lower() in {"1", "true", "yes", "on"}


def csv_map(value: str) -> Dict[str, str]:
    result: Dict[str, str] = {}
    for item in value.split(","):
        if "=" in item:
            key, val = item.split("=", 1)
            result[key.strip()] = val.strip()
    return result


@dataclass(frozen=True)
class Settings:
    github_org: str = os.environ["GITHUB_ORG"]
    github_org_url: str = os.environ["GITHUB_ORG_URL"]
    github_api_url: str = os.getenv("GITHUB_API_URL", "https://api.github.com")
    webhook_secret: str = os.environ["WEBHOOK_SECRET"]
    auth_mode: str = os.getenv("AUTH_MODE", "github_app")
    app_id: str = os.getenv("GITHUB_APP_ID", "")
    installation_id: str = os.getenv("GITHUB_APP_INSTALLATION_ID", "")
    app_key_path: str = os.getenv("GITHUB_APP_PRIVATE_KEY_PATH", "/run/secrets/github-app.pem")
    pat: str = os.getenv("GITHUB_PAT", "")
    max_total: int = int(os.getenv("MAX_RUNNERS_TOTAL", "5"))
    cpu_limit: float = float(os.getenv("RUNNER_CPU_LIMIT", "1.0"))
    memory_limit: str = os.getenv("RUNNER_MEMORY_LIMIT", "2g")
    pids_limit: int = int(os.getenv("RUNNER_PIDS_LIMIT", "512"))
    start_timeout: int = int(os.getenv("RUNNER_START_TIMEOUT_SECONDS", "120"))
    stale_seconds: int = int(os.getenv("RUNNER_STALE_SECONDS", "14400"))
    cleanup_interval: int = int(os.getenv("CLEANUP_INTERVAL_SECONDS", "60"))
    host_home: str = os.getenv("HOST_HOME", "/home/oci")
    required_label: str = os.getenv("REQUIRED_DYNAMIC_LABEL", "winfo-dynamic")
    default_image: str = os.getenv("DEFAULT_RUNNER_IMAGE", "winfo-gh-runner-platform:latest")
    log_dir: str = os.getenv("LOG_DIR", "/app/logs")


S = Settings()
GROUP_MAP = csv_map(os.getenv("GROUP_LABEL_MAP", "winfo-group-winfotest=winfotest,winfo-group-psai=psai,winfo-group-oci=oci"))
IMAGE_MAP = csv_map(os.getenv("IMAGE_LABEL_MAP", "winfo-image-security=winfo-gh-runner-security:latest"))
SUPPORTED_GROUPS = {x.strip() for x in os.getenv("SUPPORTED_RUNNER_GROUPS", "winfotest,psai,oci").split(",") if x.strip()}
GROUP_LIMITS = {
    "winfotest": int(os.getenv("MAX_RUNNERS_WINFOTEST", "2")),
    "psai": int(os.getenv("MAX_RUNNERS_PSAI", "2")),
    "oci": int(os.getenv("MAX_RUNNERS_OCI", "1")),
}

logger = logging.getLogger("runner-controller")
handler = logging.StreamHandler()
handler.setFormatter(jsonlogger.JsonFormatter("%(asctime)s %(levelname)s %(message)s"))
logger.addHandler(handler)
logger.setLevel(os.getenv("LOG_LEVEL", "INFO"))

WEBHOOKS = Counter("runner_controller_webhooks_total", "Webhook deliveries", ["event", "action", "result"])
RUNNERS_STARTED = Counter("runner_controller_runners_started_total", "Started runner containers", ["group", "image"])
RUNNER_FAILURES = Counter("runner_controller_runner_failures_total", "Runner start failures", ["group", "reason"])
ACTIVE = Gauge("runner_controller_active_runners", "Active dynamic runners", ["group"])
START_TIME = Histogram("runner_controller_runner_start_seconds", "Container create request duration", ["group"])

app = Flask(__name__)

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


seen_deliveries: Dict[str, float] = {}
seen_lock = threading.Lock()
stop_event = threading.Event()


def verify_signature(body: bytes, supplied: str) -> bool:
    if not supplied:
        return False
    expected = "sha256=" + hmac.new(S.webhook_secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, supplied)


def github_app_token() -> str:
    key = Path(S.app_key_path).read_text(encoding="utf-8")
    now = int(time.time())
    app_jwt = jwt.encode({"iat": now - 60, "exp": now + 540, "iss": S.app_id}, key, algorithm="RS256")
    response = requests.post(
        f"{S.github_api_url}/app/installations/{S.installation_id}/access_tokens",
        headers={"Authorization": f"Bearer {app_jwt}", "Accept": "application/vnd.github+json"},
        timeout=20,
    )
    response.raise_for_status()
    return response.json()["token"]


def api_token() -> str:
    if S.auth_mode == "github_app":
        return github_app_token()
    if S.auth_mode == "pat" and S.pat:
        return S.pat
    raise RuntimeError("No valid GitHub authentication configured")


def gh_headers() -> Dict[str, str]:
    return {
        "Authorization": f"Bearer {api_token()}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def registration_token() -> str:
    response = requests.post(
        f"{S.github_api_url}/orgs/{S.github_org}/actions/runners/registration-token",
        headers=gh_headers(), timeout=20,
    )
    response.raise_for_status()
    return response.json()["token"]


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


def is_duplicate(delivery: str) -> bool:
    now = time.time()
    with seen_lock:
        expired = [key for key, stamp in seen_deliveries.items() if now - stamp > 86400]
        for key in expired:
            seen_deliveries.pop(key, None)
        if delivery in seen_deliveries:
            return True
        seen_deliveries[delivery] = now
    return False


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


@app.get("/healthz")
def healthz():
    try:
        client_().ping()
        return jsonify({"status": "ok", "active": len(dynamic_containers()), "groups": sorted(SUPPORTED_GROUPS)})
    except DockerException:
        return jsonify({"status": "degraded", "reason": "docker_unavailable"}), 503


@app.post("/github/webhook")
def webhook():
    body = request.get_data()
    if not verify_signature(body, request.headers.get("X-Hub-Signature-256", "")):
        abort(401)
    event = request.headers.get("X-GitHub-Event", "unknown")
    delivery = request.headers.get("X-GitHub-Delivery", "")
    payload = json.loads(body.decode("utf-8"))
    action = payload.get("action", "unknown")
    if delivery and is_duplicate(delivery):
        WEBHOOKS.labels(event, action, "duplicate").inc()
        return jsonify({"ignored": True, "reason": "duplicate_delivery"})
    if event != "workflow_job" or action != "queued":
        WEBHOOKS.labels(event, action, "ignored").inc()
        return jsonify({"ignored": True, "reason": "unsupported_event_or_action"})
    try:
        result = start_runner(payload.get("workflow_job", {}), delivery)
        WEBHOOKS.labels(event, action, "started" if result.get("started") else "capacity_or_filter").inc()
        return jsonify(result), 202 if result.get("started") else 200
    except ImageNotFound:
        RUNNER_FAILURES.labels(group="unknown", reason="image_not_found").inc()
        return jsonify({"started": False, "reason": "runner_image_not_found"}), 500
    except Exception as exc:
        RUNNER_FAILURES.labels(group="unknown", reason=type(exc).__name__).inc()
        logger.exception("runner_start_failed")
        return jsonify({"started": False, "reason": "internal_error"}), 500


def shutdown(*_args):
    stop_event.set()


_background_started = False


def start_background() -> None:
    """Bind the metrics port and launch the reaper. Must run in exactly one process.

    This used to execute at import. Under the shipped `gunicorn --workers 2` that
    meant two reapers racing to remove the same containers, and worker two failing
    to bind the metrics port. Serving it is now an explicit call, and the server
    runs a single worker with threads instead.
    """
    global _background_started
    if _background_started:
        return
    _background_started = True
    start_http_server(int(os.getenv("PROMETHEUS_PORT", "9090")))
    threading.Thread(target=reaper, name="runner-reaper", daemon=True).start()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            signal.signal(sig, shutdown)
        except ValueError:
            # Not the main thread (some WSGI servers import off-thread); the
            # daemon reaper still dies with the process.
            logger.warning("signal_handler_not_installed", extra={"signal": sig})


if env_bool("CONTROLLER_START_BACKGROUND", True):
    start_background()
