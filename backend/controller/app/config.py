import logging
import os
from dataclasses import dataclass
from typing import Dict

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
