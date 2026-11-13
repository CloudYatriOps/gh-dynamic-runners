"""Runtime configuration: environment for deployment wiring, YAML for the
generic runner model (groups, labels, profiles, credentials).

Nothing here knows the name of any particular runner group, label, image or
credential. Adding one is a YAML change.
"""
import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

import yaml
from pythonjsonlogger import jsonlogger


def env_bool(name: str, default: bool = False) -> bool:
    return os.getenv(name, str(default)).lower() in {"1", "true", "yes", "on"}


class ConfigError(RuntimeError):
    """Configuration is unusable. Raised at startup, never per-request."""


def detect_host_home() -> str:
    env_home = os.getenv("HOST_HOME")
    if env_home and env_home != "/home/runner" and Path(env_home).exists():
        return env_home
    for candidate in (env_home, "/home/runner", "/root", str(Path.home())):
        if candidate and Path(candidate).exists():
            return candidate
    return env_home or str(Path.home())


# --------------------------------------------------------------------------
# Deployment wiring (environment)
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Settings:
    github_org: str
    github_org_url: str
    github_api_url: str
    app_id: str
    installation_id: str
    app_key_path: str
    host_home: str
    log_dir: str
    config_path: str
    docker_socket: str
    start_timeout: int
    stale_seconds: int
    cleanup_interval: int
    database_url: str
    poll_enabled: bool
    poll_interval: int

    @classmethod
    def from_env(cls) -> "Settings":
        missing = [k for k in ("GITHUB_ORG", "GITHUB_ORG_URL") if not os.getenv(k)]
        if missing:
            raise ConfigError(f"required environment variables are unset: {', '.join(missing)}")
        return cls(
            github_org=os.environ["GITHUB_ORG"],
            github_org_url=os.environ["GITHUB_ORG_URL"],
            github_api_url=os.getenv("GITHUB_API_URL", "https://api.github.com"),
            app_id=os.getenv("GITHUB_APP_ID", ""),
            installation_id=os.getenv("GITHUB_APP_INSTALLATION_ID", ""),
            app_key_path=os.getenv("GITHUB_APP_PRIVATE_KEY_PATH", "/run/secrets/github-app.pem"),
            host_home=os.getenv("HOST_HOME") or detect_host_home(),
            log_dir=os.getenv("LOG_DIR", "/app/logs"),
            config_path=os.getenv("RUNNER_CONFIG_PATH", "/app/config/runners.yml"),
            docker_socket=os.getenv("DOCKER_SOCKET", "/var/run/docker.sock"),
            start_timeout=int(os.getenv("RUNNER_START_TIMEOUT_SECONDS", "120")),
            stale_seconds=int(os.getenv("RUNNER_STALE_SECONDS", "600")),
            cleanup_interval=int(os.getenv("CLEANUP_INTERVAL_SECONDS", "60")),
            database_url=os.getenv("DATABASE_URL", ""),
            poll_enabled=env_bool("CONTROLLER_POLL_ENABLED", True),
            poll_interval=int(os.getenv("CONTROLLER_POLL_INTERVAL_SECONDS", "5")),
        )


# --------------------------------------------------------------------------
# Generic runner model (YAML)
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Credential:
    name: str
    source: str
    target: str
    mode: str = "ro"
    env: Dict[str, str] = field(default_factory=dict)
    content: Optional[str] = None

    def available(self) -> bool:
        if self.content is not None:
            return True
        if not self.source:
            return False
        try:
            return Path(self.source).exists()
        except Exception:
            return False


@dataclass(frozen=True)
class Profile:
    name: str
    image: str
    required_credentials: List[str] = field(default_factory=list)
    optional_credentials: List[str] = field(default_factory=list)
    cpu_limit: float = 1.0
    memory_limit: str = "2g"
    pids_limit: int = 512
    runner_group: str = "Default"
    runner_tags: List[str] = field(default_factory=list)
    is_active: bool = True
    docker_socket: bool = False
    app_token: bool = False


@dataclass(frozen=True)
class Group:
    name: str
    max_runners: int
    min_runners: int
    profile: str


@dataclass(frozen=True)
class PlatformConfig:
    dynamic_label: str
    group_prefix: str
    default_group: str
    max_runners_total: int
    default_max_runners: int
    default_min_runners: int
    default_profile: str
    profiles: Dict[str, Profile]
    groups: Dict[str, Group]
    credentials: Dict[str, Credential]

    def group(self, name: str) -> Group:
        """Groups absent from config are legal and use defaults - that is what
        makes a brand-new GitHub runner group work with no config change at
        all, so long as it actually exists (validated separately, against
        GitHub's runner-groups API, in app.routing.resolve - this method only
        supplies the Docker-side policy, never GitHub-side existence)."""
        if name in self.groups:
            return self.groups[name]
        return Group(
            name=name,
            max_runners=self.default_max_runners,
            min_runners=self.default_min_runners,
            profile=self.default_profile,
        )


def _expand(value: str, host_home: str) -> str:
    return value.replace("${HOST_HOME}", host_home)


def _from_env(value: str, where: str) -> str:
    def lookup(match):
        name = match.group(1)
        resolved = os.environ.get(name, "").strip()
        if not resolved:
            raise ConfigError(f"{where} refers to ${{{name}}} but the environment variable {name} is not set")
        return resolved
    return re.sub(r"\$\{([A-Z][A-Z0-9_]*)\}", lookup, value)


def load_platform_config(path: str, host_home: str) -> PlatformConfig:
    raw_path = Path(path)
    if not raw_path.is_file():
        raise ConfigError(f"runner configuration not found at {path} (set RUNNER_CONFIG_PATH)")
    try:
        raw = yaml.safe_load(raw_path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        raise ConfigError(f"runner configuration at {path} is not valid YAML: {exc}") from exc

    prefixes = raw.get("label_prefixes") or {}
    defaults = raw.get("defaults") or {}

    credentials = {}
    for name, spec in (raw.get("credentials") or {}).items():
        if not spec.get("source") or not spec.get("target"):
            raise ConfigError(f"credential '{name}' needs both 'source' and 'target'")
        credentials[name] = Credential(
            name=name,
            source=_expand(str(spec["source"]), host_home),
            target=_expand(str(spec["target"]), host_home),
            mode=spec.get("mode", "ro"),
            env={k: _expand(str(v), host_home) for k, v in (spec.get("env") or {}).items()},
        )

    profiles = {}
    for name, spec in (raw.get("profiles") or {}).items():
        if not spec.get("image"):
            raise ConfigError(f"profile '{name}' has no image")
        for key in ("required_credentials", "optional_credentials"):
            for cred in spec.get(key) or []:
                if cred not in credentials:
                    raise ConfigError(f"profile '{name}' references undefined credential '{cred}'")
        runner_group = _from_env(str(spec.get("runner_group", "")), f"profile '{name}' runner_group")
        if not runner_group:
            for g_name, g_spec in (raw.get("groups") or {}).items():
                if (g_spec or {}).get("profile") == name:
                    runner_group = g_name
                    break
        if not runner_group:
            runner_group = raw.get("default_group") or "Default"

        runner_tags = list(spec.get("runner_tags") or [])
        if not runner_tags:
            if name == "base":
                dyn_label = str(raw.get("dynamic_label") or "").strip()
                runner_tags = [dyn_label] if dyn_label else ["base"]
            else:
                runner_tags = [name]

        profiles[name] = Profile(
            name=name,
            image=_from_env(str(spec["image"]), f"profile '{name}' image"),
            required_credentials=list(spec.get("required_credentials") or []),
            optional_credentials=list(spec.get("optional_credentials") or []),
            cpu_limit=float(spec.get("cpu_limit", 1.0)),
            memory_limit=str(spec.get("memory_limit", "2g")),
            pids_limit=int(spec.get("pids_limit", 512)),
            runner_group=runner_group,
            runner_tags=runner_tags,
            is_active=bool(spec.get("is_active", True)),
            docker_socket=bool(spec.get("docker_socket", False)),
            app_token=bool(spec.get("app_token", False)),
        )
    if not profiles:
        raise ConfigError("configuration defines no profiles")

    default_profile = defaults.get("profile", "base")
    if default_profile not in profiles:
        raise ConfigError(f"defaults.profile '{default_profile}' is not a defined profile")

    groups = {}
    for name, spec in (raw.get("groups") or {}).items():
        spec = spec or {}
        prof = spec.get("profile", default_profile)
        if prof not in profiles:
            raise ConfigError(f"group '{name}' references undefined profile '{prof}'")
        max_runners = int(spec.get("max_runners", defaults.get("max_runners", 3)))
        min_runners = int(spec.get("min_runners", defaults.get("min_runners", 0)))
        if min_runners > max_runners:
            raise ConfigError(f"group '{name}': min_runners ({min_runners}) exceeds max_runners ({max_runners})")
        if max_runners < 0 or min_runners < 0:
            raise ConfigError(f"group '{name}': runner counts must not be negative")
        groups[name] = Group(name=name, max_runners=max_runners, min_runners=min_runners, profile=prof)

    default_max = int(defaults.get("max_runners", 3))
    default_min = int(defaults.get("min_runners", 0))
    if default_min > default_max:
        raise ConfigError(f"defaults: min_runners ({default_min}) exceeds max_runners ({default_max})")

    return PlatformConfig(
        dynamic_label=str(raw.get("dynamic_label") or "dynamic-runner"),
        group_prefix=str(prefixes.get("group") or "dynamic-group-"),
        default_group=str(raw.get("default_group") or ""),
        max_runners_total=int(raw.get("max_runners_total", 10)),
        default_max_runners=default_max,
        default_min_runners=default_min,
        default_profile=default_profile,
        profiles=profiles,
        groups=groups,
        credentials=credentials,
    )


# --------------------------------------------------------------------------
# Logging
# --------------------------------------------------------------------------

logger = logging.getLogger("runner-controller")
if not logger.handlers:
    _handler = logging.StreamHandler()
    _handler.setFormatter(jsonlogger.JsonFormatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    logger.addHandler(_handler)
logger.setLevel(os.getenv("LOG_LEVEL", "INFO"))

_settings: Optional[Settings] = None
_platform: Optional[PlatformConfig] = None


def settings() -> Settings:
    global _settings
    if _settings is None:
        _settings = Settings.from_env()
    return _settings


def platform() -> PlatformConfig:
    global _platform
    if _platform is None:
        s = settings()
        _platform = load_platform_config(s.config_path, s.host_home)
    return _platform


def reset_for_tests() -> None:
    global _settings, _platform
    _settings = None
    _platform = None
