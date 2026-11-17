"""Release Management — normalized release visibility layer.

This module provides a clean, isolated release-visibility abstraction.
It does NOT provision runners, deploy software, or replace Kargo/ArgoCD.

Integration hierarchy:
    ReleaseProvider (abstract)
    ├── KargoProvider   — reads Kargo API for promotion/freight data
    ├── ArgoCDProvider  — reads Argo CD API for sync/health data
    └── CompositeProvider — merges data from all configured providers

When no provider is configured the API returns an explicit
"not_configured" status with zero fake data.
"""

import base64
import json
import logging
import os
import time
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional, Protocol, Tuple

import requests

logger = logging.getLogger("runner-controller")


# ---------------------------------------------------------------------------
# Normalized state model
# ---------------------------------------------------------------------------

class ReleaseState(str, Enum):
    """Normalized release / stage states visible to operators."""
    AVAILABLE = "available"
    DEPLOYING = "deploying"
    DEPLOYED = "deployed"
    VERIFYING = "verifying"
    PROMOTION_PENDING = "promotion_pending"
    PROMOTING = "promoting"
    BLOCKED = "blocked"
    FAILED = "failed"
    HEALTHY = "healthy"
    UNHEALTHY = "unhealthy"
    UNKNOWN = "unknown"


class IntegrationState(str, Enum):
    """Health of an optional integration."""
    HEALTHY = "healthy"
    DEGRADED = "degraded"
    UNAVAILABLE = "unavailable"
    NOT_CONFIGURED = "not_configured"


# ---------------------------------------------------------------------------
# Data classes — the normalized release model
# ---------------------------------------------------------------------------

@dataclass
class ArtifactInfo:
    """Container image, Helm chart, or Git revision associated with a release."""
    git_revision: str = ""
    git_repo: str = ""
    git_url: str = ""
    image: str = ""
    image_tag: str = ""
    chart_name: str = ""
    chart_version: str = ""


@dataclass
class BlockerInfo:
    """Why a release is not progressing."""
    reason: str = ""
    detail: str = ""
    since: Optional[str] = None  # ISO-8601


@dataclass
class StageStatus:
    """Deployment state of a release in one environment/stage."""
    stage: str = ""
    version: str = ""
    git_sha: str = ""
    semver: str = ""
    state: str = ReleaseState.UNKNOWN.value
    health: str = ""
    sync_state: str = ""
    promotion_state: str = ""
    deployed_at: Optional[str] = None  # ISO-8601
    age_seconds: Optional[int] = None
    behind_count: Optional[int] = None
    behind_label: str = ""
    blocker: Optional[Dict[str, str]] = None
    artifacts: Optional[Dict[str, str]] = None
    ingress_hosts: List[str] = field(default_factory=list)
    customers: List[str] = field(default_factory=list)


@dataclass
class ApplicationRelease:
    """One row in the release matrix: an application and its stages."""
    application: str = ""
    latest_version: str = ""
    latest_revision: str = ""
    current_semver: str = ""
    latest_artifacts: Optional[Dict[str, str]] = None
    stages: List[StageStatus] = field(default_factory=list)
    needs_attention: bool = False
    attention_reasons: List[str] = field(default_factory=list)
    environment_customers: Dict[str, List[str]] = field(default_factory=dict)


@dataclass
class ReleaseSummary:
    """Top-level summary cards."""
    total_releases: int = 0
    deploying: int = 0
    pending: int = 0
    failed: int = 0
    healthy: int = 0
    behind: int = 0


@dataclass
class IntegrationStatus:
    """Status of one optional integration."""
    name: str = ""
    state: str = IntegrationState.NOT_CONFIGURED.value
    message: str = ""
    url: str = ""


@dataclass
class DeploymentEvent:
    """A chronological deployment event for the activity timeline."""
    timestamp: str = ""  # ISO-8601
    application: str = ""
    environment: str = ""
    version: str = ""
    status: str = "deployed"  # deployed, deploying, failed, awaiting_promotion
    actor: str = ""
    commit_sha: str = ""
    duration_seconds: Optional[int] = None


@dataclass
class ReleaseOverview:
    """Full payload returned by GET /api/releases/overview."""
    summary: ReleaseSummary = field(default_factory=ReleaseSummary)
    stages: List[str] = field(default_factory=list)
    applications: List[ApplicationRelease] = field(default_factory=list)
    needs_attention: List[Dict[str, Any]] = field(default_factory=list)
    timeline: List[Dict[str, Any]] = field(default_factory=list)
    leading_summary: str = ""
    integrations: Dict[str, Dict[str, str]] = field(default_factory=dict)
    last_updated: str = ""


@dataclass
class ReleaseDetail:
    """Detailed view for a single application/release."""
    application: str = ""
    latest_version: str = ""
    latest_revision: str = ""
    artifacts: Optional[Dict[str, str]] = None
    pipeline: List[Dict[str, Any]] = field(default_factory=list)
    stages: List[StageStatus] = field(default_factory=list)
    history: List[Dict[str, Any]] = field(default_factory=list)
    changes: List[str] = field(default_factory=list)
    blocker: Optional[Dict[str, str]] = None
    source_links: Dict[str, str] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ReleaseConfig:
    """Release management integration configuration."""
    kargo_enabled: bool = False
    kargo_api_url: str = ""
    kargo_namespace: str = ""
    kargo_token: str = ""
    argocd_enabled: bool = False
    argocd_api_url: str = ""
    argocd_token: str = ""
    k8s_enabled: bool = False
    kubeconfig_path: str = ""
    k8s_namespace: str = ""
    release_app: str = ""
    deploy_repo: str = ""
    source_repo: str = ""
    configured_environments: List[str] = field(default_factory=list)
    refresh_interval: int = 30  # seconds

    @classmethod
    def from_env(cls) -> "ReleaseConfig":
        def _bool(name: str, default: bool = False) -> bool:
            return os.getenv(name, str(default)).lower() in {"1", "true", "yes", "on"}

        raw_envs = os.getenv("RELEASE_ENVIRONMENTS", "").strip()
        envs = [e.strip().upper() for e in raw_envs.split(",") if e.strip()] if raw_envs else []

        return cls(
            kargo_enabled=_bool("KARGO_ENABLED", False),
            kargo_api_url=os.getenv("KARGO_API_URL", ""),
            kargo_namespace=os.getenv("KARGO_NAMESPACE", ""),
            kargo_token=os.getenv("KARGO_TOKEN", ""),
            argocd_enabled=_bool("ARGOCD_ENABLED", False),
            argocd_api_url=os.getenv("ARGOCD_API_URL", ""),
            argocd_token=os.getenv("ARGOCD_TOKEN", ""),
            k8s_enabled=_bool("K8S_ENABLED", False),
            kubeconfig_path=os.getenv("KUBECONFIG", "").strip(),
            k8s_namespace=os.getenv("K8S_NAMESPACE", "").strip(),
            release_app=os.getenv("RELEASE_APP", "").strip(),
            deploy_repo=os.getenv("RELEASE_DEPLOY_REPO", "").strip(),
            source_repo=os.getenv("RELEASE_SOURCE_REPO", "").strip(),
            configured_environments=envs,
            refresh_interval=int(os.getenv("RELEASE_REFRESH_INTERVAL", "30")),
        )



# ---------------------------------------------------------------------------
# Provider protocol
# ---------------------------------------------------------------------------

class ReleaseProvider(Protocol):
    """Abstract interface for release data sources."""

    def get_overview(self) -> ReleaseOverview: ...
    def get_application_detail(self, app_name: str) -> Optional[ReleaseDetail]: ...
    def get_integration_status(self) -> IntegrationStatus: ...


# ---------------------------------------------------------------------------
# Kargo provider
# ---------------------------------------------------------------------------

class KargoProvider:
    """Reads promotion/freight data from Kargo REST API.

    When Kargo is not configured, all methods return NOT_CONFIGURED.
    When Kargo is configured but unreachable, returns UNAVAILABLE.
    """

    def __init__(self, config: ReleaseConfig):
        self._config = config

    @property
    def enabled(self) -> bool:
        return self._config.kargo_enabled and bool(self._config.kargo_api_url)

    def get_integration_status(self) -> IntegrationStatus:
        if not self._config.kargo_enabled:
            return IntegrationStatus(
                name="kargo",
                state=IntegrationState.NOT_CONFIGURED.value,
                message="Kargo integration is disabled or not configured. "
                        "Set KARGO_ENABLED=true and KARGO_API_URL to enable.",
            )
        if not self._config.kargo_api_url:
            return IntegrationStatus(
                name="kargo",
                state=IntegrationState.NOT_CONFIGURED.value,
                message="KARGO_API_URL is not set. Configure the Kargo API endpoint to enable.",
            )

        # Attempt connectivity check
        try:
            import urllib.request
            import urllib.error
            req = urllib.request.Request(
                f"{self._config.kargo_api_url.rstrip('/')}/healthz",
                method="GET",
            )
            if self._config.kargo_token:
                req.add_header("Authorization", f"Bearer {self._config.kargo_token}")
            with urllib.request.urlopen(req, timeout=5):
                pass
            return IntegrationStatus(
                name="kargo",
                state=IntegrationState.HEALTHY.value,
                message="Kargo API is reachable.",
                url=self._config.kargo_api_url,
            )
        except Exception as exc:
            return IntegrationStatus(
                name="kargo",
                state=IntegrationState.UNAVAILABLE.value,
                message=f"Cannot reach Kargo API: {exc}",
                url=self._config.kargo_api_url,
            )

    def get_overview(self) -> Optional[ReleaseOverview]:
        """Fetch release data from Kargo. Returns None when not configured."""
        if not self.enabled:
            return None
        # Future: query Kargo REST API for warehouses/freight/stages/promotions
        # and normalize into ReleaseOverview.
        # For now, return None until a live Kargo instance is available.
        logger.info("Kargo provider: enabled but live query not yet implemented")
        return None

    def get_application_detail(self, app_name: str) -> Optional[ReleaseDetail]:
        if not self.enabled:
            return None
        return None


# ---------------------------------------------------------------------------
# Argo CD provider
# ---------------------------------------------------------------------------

class ArgoCDProvider:
    """Reads sync/health data from Argo CD REST API.

    When Argo CD is not configured, all methods return NOT_CONFIGURED.
    """

    def __init__(self, config: ReleaseConfig):
        self._config = config

    @property
    def enabled(self) -> bool:
        return self._config.argocd_enabled and bool(self._config.argocd_api_url)

    def get_integration_status(self) -> IntegrationStatus:
        if not self._config.argocd_enabled:
            return IntegrationStatus(
                name="argocd",
                state=IntegrationState.NOT_CONFIGURED.value,
                message="Argo CD integration is disabled or not configured. "
                        "Set ARGOCD_ENABLED=true and ARGOCD_API_URL to enable.",
            )
        if not self._config.argocd_api_url:
            return IntegrationStatus(
                name="argocd",
                state=IntegrationState.NOT_CONFIGURED.value,
                message="ARGOCD_API_URL is not set. Configure the Argo CD API endpoint to enable.",
            )

        try:
            import urllib.request
            import urllib.error
            req = urllib.request.Request(
                f"{self._config.argocd_api_url.rstrip('/')}/api/version",
                method="GET",
            )
            if self._config.argocd_token:
                req.add_header("Authorization", f"Bearer {self._config.argocd_token}")
            with urllib.request.urlopen(req, timeout=5):
                pass
            return IntegrationStatus(
                name="argocd",
                state=IntegrationState.HEALTHY.value,
                message="Argo CD API is reachable.",
                url=self._config.argocd_api_url,
            )
        except Exception as exc:
            return IntegrationStatus(
                name="argocd",
                state=IntegrationState.UNAVAILABLE.value,
                message=f"Cannot reach Argo CD API: {exc}",
                url=self._config.argocd_api_url,
            )

    def get_overview(self) -> Optional[ReleaseOverview]:
        if not self.enabled:
            return None
        # Future: query Argo CD REST API for applications and normalize.
        logger.info("Argo CD provider: enabled but live query not yet implemented")
        return None

    def get_application_detail(self, app_name: str) -> Optional[ReleaseDetail]:
        if not self.enabled:
            return None
        return None


# ---------------------------------------------------------------------------
# Kubernetes / GitOps provider
# ---------------------------------------------------------------------------

class KubernetesReleaseProvider:
    """Discovers workloads and active image tags/revisions from Kubernetes cluster.

    Uses kubeconfig (e.g. from KUBECONFIG env var or default host locations such
    as ~/.kube/config).
    Optionally correlates with GitOps configuration files (for example a deploy
    repository's manifests) if available.
    """

    def __init__(self, config: ReleaseConfig):
        self._config = config

    def _candidate_paths(self) -> List[Path]:
        candidates: List[Path] = []
        if self._config.kubeconfig_path:
            candidates.append(Path(self._config.kubeconfig_path))
        env_kc = os.getenv("KUBECONFIG", "").strip()
        if env_kc:
            candidates.append(Path(env_kc))
        host_home = os.getenv("HOST_HOME", "").strip()
        if host_home:
            candidates.append(Path(host_home) / ".kube" / "config")
        candidates.append(Path("/run/secrets/kubeconfig"))
        candidates.append(Path("/run/secrets/kube/config"))
        candidates.append(Path.home() / ".kube" / "config")
        candidates.append(Path("/home/runner/.kube/config"))
        return candidates

    def _resolve_kubeconfig(self) -> Optional[Path]:
        for p in self._candidate_paths():
            try:
                if p.is_file() and p.stat().st_size > 0:
                    return p
            except Exception:
                continue
        return None

    @property
    def enabled(self) -> bool:
        # Enabled if Kubernetes/GitOps is enabled and either kubeconfig is present OR deploy_repo is configured
        return self._config.k8s_enabled and (self._resolve_kubeconfig() is not None or bool(self._config.deploy_repo))

    def get_integration_status(self) -> IntegrationStatus:
        status = self._kube_status()
        if self._gitops_errors and status.state != IntegrationState.NOT_CONFIGURED.value:
            problems = "; ".join(f"{repo}: {why}" for repo, why in sorted(self._gitops_errors.items()))
            hint = " Grant the GitHub App Repository > Contents: Read on that repository and accept the permission update on the installation." if "403" in problems else ""
            status = IntegrationStatus(
                name=status.name,
                state=IntegrationState.DEGRADED.value,
                message=f"Environment versions cannot be read from the deploy repository ({problems}).{hint} {status.message}",
                url=status.url,
            )
        return status

    def _kube_status(self) -> IntegrationStatus:
        if not self._config.k8s_enabled:
            return IntegrationStatus(
                name="kubernetes",
                state=IntegrationState.NOT_CONFIGURED.value,
                message="Kubernetes integration is disabled. Set K8S_ENABLED=true to enable.",
            )
        kc = self._resolve_kubeconfig()
        if not kc:
            # When direct cluster kubeconfig is absent, operate in GitOps mode using deployment repo manifests
            if self._config.deploy_repo:
                return IntegrationStatus(
                    name="kubernetes",
                    state=IntegrationState.DEGRADED.value,
                    message=f"No cluster connection: no readable kubeconfig was found. Versions are read from what {self._config.deploy_repo} declares; whether they are running and healthy is not checked.",
                    url=f"https://github.com/{self._config.deploy_repo}",
                )
            checked = [str(c) for c in self._candidate_paths()]
            return IntegrationStatus(
                name="kubernetes",
                state=IntegrationState.NOT_CONFIGURED.value,
                message=f"No readable kubeconfig file found. Checked: {', '.join(checked[:5])}",
            )

        # Quick validation of kubeconfig parseability
        try:
            import yaml
            with open(kc, "r", encoding="utf-8") as f:
                data = yaml.safe_load(f)
            clusters = data.get("clusters", [])
            server = clusters[0].get("cluster", {}).get("server", "") if clusters else ""
            return IntegrationStatus(
                name="kubernetes",
                state=IntegrationState.HEALTHY.value,
                message=f"Kubeconfig {kc.name} is readable. The cluster is contacted when release data is loaded.",
                url=server,
            )
        except Exception as exc:
            return IntegrationStatus(
                name="kubernetes",
                state=IntegrationState.UNAVAILABLE.value,
                message=f"Failed reading kubeconfig: {exc}",
            )

    def _github_headers(self) -> Dict[str, str]:
        """Obtain GitHub API headers using repo-capable token or GitHub App credentials."""
        token = os.getenv("GH_TOKEN", "") or os.getenv("GITHUB_TOKEN", "")
        if not token:
            try:
                from app import github_client
                return github_client.gh_headers()
            except Exception:
                pass

        if not token:
            import shutil
            import subprocess
            gh_bin = shutil.which("gh")
            if gh_bin:
                try:
                    token = subprocess.check_output([gh_bin, "auth", "token"], text=True, stderr=subprocess.DEVNULL).strip()
                except Exception:
                    pass

        headers = {"Accept": "application/vnd.github+json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return headers

    _gitops_tags_cache: Dict[str, Tuple[float, Any]] = {}
    _gitops_errors: Dict[str, str] = {}
    _commit_info_cache: Dict[str, Tuple[float, Any]] = {}
    _compare_cache: Dict[str, Tuple[float, Any]] = {}
    _deploy_commits_cache: Dict[str, Tuple[float, Any]] = {}

    def _fetch_gitops_env_tags(self, env_name: str, deploy_repo: str = "", pattern: str = "_env/{env}.yaml") -> Dict[str, Any]:
        """Fetch GitOps service configuration for a given environment and repository."""
        target_repo = deploy_repo or self._config.deploy_repo
        env_lower = env_name.lower()
        file_subpath = pattern.replace("{env}", env_lower).replace("{ENV}", env_name.upper())

        cache_key = f"{target_repo}:{file_subpath}"
        now_ts = time.time()
        cached = self._gitops_tags_cache.get(cache_key)
        if cached and (now_ts - cached[0] < 120.0):
            return cached[1]

        # 1. First check local filesystem if deployed manifests exist locally
        checkout = (target_repo or "").rsplit("/", 1)[-1]
        for candidate_dir in ([Path(f"./{checkout}"), Path(f"../{checkout}"), Path(f"/opt/{checkout}")] if checkout else []):
            env_file = candidate_dir / file_subpath
            if env_file.is_file():
                try:
                    import yaml
                    with open(env_file, "r", encoding="utf-8") as f:
                        data = yaml.safe_load(f) or {}
                        self._gitops_tags_cache[cache_key] = (now_ts, data)
                        return data
                except Exception as exc:
                    logger.debug("Failed reading local %s: %s", env_file, exc)

        # 2. Query GitHub App API for contents
        try:
            url = f"https://api.github.com/repos/{target_repo}/contents/{file_subpath}"
            resp = requests.get(url, headers=self._github_headers(), timeout=4)
            if resp.status_code == 200:
                import yaml
                data = resp.json()
                content_b64 = data.get("content", "")
                if content_b64:
                    raw = base64.b64decode(content_b64).decode("utf-8")
                    parsed = yaml.safe_load(raw) or {}
                    self._gitops_tags_cache[cache_key] = (now_ts, parsed)
                    self._gitops_errors.pop(target_repo, None)
                    return parsed
            elif resp.status_code != 404:
                try:
                    reason = resp.json().get("message", "")
                except ValueError:
                    reason = ""
                self._gitops_errors[target_repo] = f"HTTP {resp.status_code} reading {file_subpath}: {reason}".strip()
                logger.warning("GitOps read failed for %s: %s", target_repo, self._gitops_errors[target_repo])
            else:
                self._gitops_errors[target_repo] = f"{file_subpath} was not found on the default branch"
        except Exception as exc:
            logger.warning("Failed fetching gitops file for %s in %s: %s", env_name, target_repo, exc)
        return {}

    def _fetch_commit_info(self, sha: str, source_repo: str = "") -> Optional[Dict[str, Any]]:
        """Fetch commit details (message, date, author) from source repository."""
        if not sha or sha in ("pending", "latest", "unknown"):
            return None
        target_repo = source_repo or self._config.source_repo

        cache_key = f"{target_repo}:{sha}"
        now_ts = time.time()
        cached = self._commit_info_cache.get(cache_key)
        if cached and (now_ts - cached[0] < 300.0):
            return cached[1]

        try:
            url = f"https://api.github.com/repos/{target_repo}/commits/{sha}"
            resp = requests.get(url, headers=self._github_headers(), timeout=4)
            if resp.status_code == 200:
                data = resp.json()
                self._commit_info_cache[cache_key] = (now_ts, data)
                return data
        except Exception as exc:
            logger.debug("Failed fetching commit info for %s in %s: %s", sha, target_repo, exc)
        return None

    def _compare_commits(self, base_sha: str, head_sha: str, source_repo: str = "") -> Dict[str, Any]:
        """Compare two Git commits mathematically using the GitHub compare API."""
        if not base_sha or not head_sha or base_sha == head_sha:
            return {"status": "identical", "ahead_by": 0, "behind_by": 0}
        target_repo = source_repo or self._config.source_repo

        cache_key = f"{target_repo}:{base_sha}...{head_sha}"
        now_ts = time.time()
        cached = self._compare_cache.get(cache_key)
        if cached and (now_ts - cached[0] < 300.0):
            return cached[1]

        try:
            url = f"https://api.github.com/repos/{target_repo}/compare/{base_sha}...{head_sha}"
            resp = requests.get(url, headers=self._github_headers(), timeout=4)
            if resp.status_code == 200:
                data = resp.json()
                self._compare_cache[cache_key] = (now_ts, data)
                return data
        except Exception as exc:
            logger.debug("Commit comparison error (%s...%s in %s): %s", base_sha, head_sha, target_repo, exc)
        return {"status": "unavailable", "ahead_by": None, "behind_by": None}

    def _fetch_recent_deploy_commits(self, limit: int = 15, deploy_repo: str = "") -> List[Dict[str, Any]]:
        """Fetch recent deployment commits from deploy repository for activity timeline."""
        target_repo = deploy_repo or self._config.deploy_repo

        cache_key = f"{target_repo}:{limit}"
        now_ts = time.time()
        cached = self._deploy_commits_cache.get(cache_key)
        if cached and (now_ts - cached[0] < 120.0):
            return cached[1]

        try:
            url = f"https://api.github.com/repos/{target_repo}/commits?per_page={limit}"
            resp = requests.get(url, headers=self._github_headers(), timeout=4)
            if resp.status_code == 200:
                data = resp.json()
                self._deploy_commits_cache[cache_key] = (now_ts, data)
                return data
        except Exception as exc:
            logger.debug("Failed fetching deploy commits for %s: %s", target_repo, exc)
        return []

    def _group_deploy_commits_into_events(self, commits: List[Dict[str, Any]], app_name: str) -> List[Dict[str, Any]]:
        """Group related GitOps commits pushed around the same time into coherent deployment events."""
        if not commits:
            return []

        events: List[Dict[str, Any]] = []
        for c in commits:
            msg = c.get("commit", {}).get("message", "").splitlines()[0]
            author = c.get("commit", {}).get("author", {}).get("name", "")
            ts = c.get("commit", {}).get("author", {}).get("date", "")
            c_sha = c.get("sha", "")[:7]

            # Determine target environment from commit message or path changes
            msg_lower = msg.lower()
            if "gitops(dev2)" in msg_lower or "(dev2)" in msg_lower:
                continue  # Skip non-promoted dev2 branch environments
            elif "tst" in msg_lower or "test" in msg_lower:
                target_env = "TST"
            elif "uat" in msg_lower:
                target_env = "UAT"
            elif "prod" in msg_lower:
                target_env = "PROD"
            elif "dev" in msg_lower:
                target_env = "DEV"
            else:
                target_env = "DEV"

            # Parse timestamp to allow clustering
            c_dt = None
            if ts:
                try:
                    c_dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
                except Exception:
                    pass

            # Extract service and image tag if mentioned in commit message
            import re
            m = re.search(r"update\s+([a-zA-Z0-9_-]+)\s+image\s+tag\s+to\s+([a-zA-Z0-9_-]+)", msg, re.IGNORECASE)
            service_name = m.group(1) if m else ""
            tag_ref = m.group(2)[:7] if m else c_sha

            # Check if this commit can be grouped into an existing event for the same env within 15 minutes
            grouped = False
            if c_dt and events:
                for ev in events:
                    if ev["environment"] == target_env and ev.get("_dt"):
                        time_diff = abs((ev["_dt"] - c_dt).total_seconds())
                        if time_diff <= 900:  # 15 minutes window
                            grouped = True
                            if service_name and service_name not in ev.get("services", []):
                                ev.setdefault("services", []).append(service_name)
                                ev["message"] = f"gitops({target_env.lower()}): coordinated deployment of {', '.join(ev['services'])}"
                            break

            if not grouped:
                events.append({
                    "timestamp": ts,
                    "application": app_name,
                    "environment": target_env,
                    "version": tag_ref,
                    "status": "deployed",
                    "actor": author,
                    "commit_sha": c.get("sha", ""),
                    "message": msg,
                    "services": [service_name] if service_name else [],
                    "_dt": c_dt,
                })

        # Remove internal datetime object before returning
        for ev in events:
            ev.pop("_dt", None)
        return events

    def _fetch_ingress_hosts(self, namespace: str = "", credential_name: str = "kube") -> List[str]:
        """Fetch live ingress hostnames from Kubernetes cluster using kubectl or direct kubeconfig."""
        import shutil
        import subprocess

        kc = self._resolve_kubeconfig()
        if not kc:
            # Check if kubeconfig exists under credentials dir
            for cand in [Path(f"/run/secrets/{credential_name}"), Path(f"/run/secrets/{credential_name}/config")]:
                if cand.is_file():
                    kc = cand
                    break

        kubectl_bin = shutil.which("kubectl") or "/usr/local/bin/kubectl"
        if not kubectl_bin or not (Path(kubectl_bin).is_file() or shutil.which("kubectl")):
            return []

        cmd = [kubectl_bin]
        if kc and Path(kc).is_file():
            cmd.extend(["--kubeconfig", str(kc)])
        cmd.extend(["get", "ingress", *(["-n", namespace] if namespace else ["-A"]), "-o", "json"])

        try:
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=8)
            if res.returncode == 0 and res.stdout.strip():
                data = json.loads(res.stdout)
                hosts = []
                for item in data.get("items", []):
                    for rule in item.get("spec", {}).get("rules", []):
                        h = rule.get("host")
                        if h and h not in hosts:
                            hosts.append(h)
                return hosts
        except Exception as exc:
            logger.debug("Ingress discovery failed for ns %s: %s", namespace, exc)
        return []

    def get_overview(self) -> Optional[ReleaseOverview]:
        if not self.enabled:
            return None

        # Check if user configured custom applications in database
        db_apps = []
        try:
            from app import database
            if database.available():
                db_apps = database.list_release_applications(active_only=True)
        except Exception as exc:
            logger.debug("Could not query release_applications table: %s", exc)

        apps_to_process = []
        if db_apps:
            for da in db_apps:
                apps_to_process.append({
                    "name": da.get("app_name", "app"),
                    "display_name": da.get("display_name") or da.get("app_name", "app"),
                    "source_repo": da.get("source_repo") or self._config.source_repo,
                    "deploy_repo": da.get("deploy_repo") or self._config.deploy_repo,
                    "environments": da.get("environments") or self._config.configured_environments or [],
                    "environment_customers": da.get("environment_customers") or {},
                    "k8s_namespace": da.get("k8s_namespace") or "",
                    "credential_name": da.get("credential_name") or "kube",
                    "gitops_file_pattern": da.get("gitops_file_pattern") or "_env/{env}.yaml",
                })
        elif self._config.release_app:
            apps_to_process.append({
                "name": self._config.release_app,
                "display_name": self._config.release_app,
                "source_repo": self._config.source_repo,
                "deploy_repo": self._config.deploy_repo,
                "environments": self._config.configured_environments or [],
                "environment_customers": {},
                "k8s_namespace": self._config.k8s_namespace or "",
                "credential_name": "kube",
                "gitops_file_pattern": "_env/{env}.yaml",
            })

        all_apps_data: List[ApplicationRelease] = []
        all_stages_collected: List[str] = []
        all_timeline_events: List[Dict[str, Any]] = []
        all_attention_reasons: List[str] = []
        needs_attention_list: List[Dict[str, Any]] = []

        now_dt = datetime.now(timezone.utc)

        # Cache ingress hosts per namespace to prevent redundant kubectl calls
        ingress_cache: Dict[str, List[str]] = {}

        for app_info in apps_to_process:
            app_name = app_info["name"]
            app_source = app_info["source_repo"]
            app_deploy = app_info["deploy_repo"]
            app_pattern = app_info["gitops_file_pattern"]
            env_stages = app_info["environments"]
            ns = app_info["k8s_namespace"]
            cred_name = app_info["credential_name"]

            for s in env_stages:
                if s not in all_stages_collected:
                    all_stages_collected.append(s)

            if ns not in ingress_cache:
                ingress_cache[ns] = self._fetch_ingress_hosts(namespace=ns, credential_name=cred_name) if ns else []
            discovered_hosts = ingress_cache[ns]

            env_shas: Dict[str, str] = {}
            env_workloads: Dict[str, Dict[str, Any]] = {}
            env_dates: Dict[str, Optional[str]] = {}
            env_images: Dict[str, str] = {}
            env_skew: Dict[str, Dict[str, str]] = {}

            for stage_name in env_stages:
                stage_upper = stage_name.upper()
                gitops_data = self._fetch_gitops_env_tags(stage_name, deploy_repo=app_deploy, pattern=app_pattern)
                services = gitops_data.get("services", {}) if isinstance(gitops_data, dict) else {}
                env_workloads[stage_upper] = services

                candidate_sha = ""
                primary_image = ""
                skew_map: Dict[str, str] = {}

                for sname, sdata in sorted(services.items()):
                    if isinstance(sdata, dict):
                        img = sdata.get("image", {}) if isinstance(sdata.get("image"), dict) else {}
                        tag = str(img.get("tag", ""))
                        repo = str(img.get("repository", ""))
                        img_str = f"{repo}:{tag}" if repo and tag else tag
                        skew_map[sname] = img_str or "unspecified"
                        if not candidate_sha and tag and len(tag) >= 30 and sname in ("recording", "execution", "admin", "distribution-service"):
                            candidate_sha = tag
                            primary_image = img_str

                if not candidate_sha:
                    for sname, sdata in sorted(services.items()):
                        if isinstance(sdata, dict):
                            img = sdata.get("image", {}) if isinstance(sdata.get("image"), dict) else {}
                            tag = str(img.get("tag", ""))
                            if tag and len(tag) >= 30:
                                candidate_sha = tag
                                primary_image = f"{img.get('repository', '')}:{tag}"
                                break

                final_sha = candidate_sha if candidate_sha else "unavailable"
                env_shas[stage_upper] = final_sha
                env_images[stage_upper] = primary_image
                env_skew[stage_upper] = skew_map

                if final_sha != "unavailable":
                    cinfo = self._fetch_commit_info(final_sha, source_repo=app_source)
                    if cinfo and "commit" in cinfo:
                        env_dates[stage_upper] = cinfo["commit"]["author"]["date"]
                    else:
                        env_dates[stage_upper] = None
                else:
                    env_dates[stage_upper] = None

            lead_stage = env_stages[0].upper()
            lead_sha = env_shas.get(lead_stage, "unavailable")

            stages_data: List[StageStatus] = []
            app_attention_reasons: List[str] = []

            for idx, stage_name in enumerate(env_stages):
                stage_upper = stage_name.upper()
                curr_sha = env_shas.get(stage_upper, "unavailable")
                tag_short = curr_sha[:7] if (curr_sha and curr_sha != "unavailable" and len(curr_sha) >= 7) else curr_sha

                deployed_at = env_dates.get(stage_upper)
                age_sec = None
                if deployed_at:
                    try:
                        dt = datetime.fromisoformat(deployed_at.replace("Z", "+00:00"))
                        age_sec = max(0, int((now_dt - dt).total_seconds()))
                    except Exception:
                        pass

                behind_count = 0
                behind_label = "CURRENT"

                if curr_sha == "unavailable":
                    behind_count = None
                    behind_label = "Unavailable"
                elif idx == 0:
                    behind_count = 0
                    behind_label = "CURRENT"
                elif lead_sha == "unavailable":
                    behind_count = None
                    behind_label = "Comparison unavailable"
                else:
                    cmp_res = self._compare_commits(curr_sha, lead_sha, source_repo=app_source) if lead_sha and curr_sha else {}
                    status = cmp_res.get("status", "")
                    ahead_by = cmp_res.get("ahead_by")
                    behind_by = cmp_res.get("behind_by")

                    if status == "identical" or curr_sha == lead_sha:
                        behind_count = 0
                        behind_label = "CURRENT"
                    elif status == "ahead":
                        behind_count = ahead_by if ahead_by is not None else 0
                        behind_label = f"{behind_count} BEHIND"
                        app_attention_reasons.append(f"{stage_upper} is {behind_count} commits behind {lead_stage}")
                    elif status == "diverged":
                        behind_count = ahead_by if ahead_by is not None else 1
                        behind_label = f"DIVERGED (+{ahead_by}/-{behind_by})"
                        app_attention_reasons.append(f"{stage_upper} diverged from {lead_stage} (+{ahead_by}/-{behind_by})")
                    elif status == "behind":
                        behind_count = 0
                        behind_label = "AHEAD"
                    else:
                        behind_count = None
                        behind_label = "Comparison unavailable"

                # Filter hosts matching this stage/environment if possible
                stage_hosts = [h for h in discovered_hosts if stage_upper.lower() in h.lower()]
                if not stage_hosts and discovered_hosts:
                    stage_hosts = discovered_hosts

                # Lookup authoritative or matching semver for this stage commit/version
                stage_semver = ""
                try:
                    from app import database
                    if database.available():
                        matching_v = database.get_version_by_name(app_name, tag_short)
                        if not matching_v and curr_sha and curr_sha != "unavailable":
                            # Check if latest deployment recorded version for this env
                            deps = database.list_deployments(app_name=app_name, limit=10)
                            for d in deps:
                                if d.get("environment") == stage_upper:
                                    stage_semver = d.get("version", "")
                                    break
                        if matching_v:
                            stage_semver = matching_v.get("version", "")
                except Exception:
                    pass

                stages_data.append(StageStatus(
                    stage=stage_upper,
                    version=stage_semver or tag_short,
                    git_sha=curr_sha[:7] if curr_sha and curr_sha != "unavailable" else "",
                    semver=stage_semver,
                    state=ReleaseState.DEPLOYED.value if curr_sha != "unavailable" else ReleaseState.UNKNOWN.value,
                    health="unknown",
                    sync_state="Declared in Git" if curr_sha != "unavailable" else "",
                    promotion_state="Promoted" if idx == 0 else "Available",
                    deployed_at=deployed_at,
                    age_seconds=age_sec,
                    behind_count=behind_count,
                    behind_label=behind_label,
                    artifacts={
                        "git_revision": curr_sha,
                        "image": env_images.get(stage_upper, ""),
                        "services": json.dumps(env_skew.get(stage_upper, {})),
                    },
                    ingress_hosts=stage_hosts,
                    customers=(app_info.get("environment_customers") or {}).get(stage_upper, []),
                ))

            # Fetch recent commits for this app
            recent_commits = self._fetch_recent_deploy_commits(limit=20, deploy_repo=app_deploy)
            timeline_events = self._group_deploy_commits_into_events(recent_commits, app_name)
            all_timeline_events.extend(timeline_events)

            if app_attention_reasons:
                needs_attention_list.append({"application": app_name, "reasons": app_attention_reasons})
                all_attention_reasons.extend(app_attention_reasons)

            # Query authoritative current semver from database
            auth_semver = ""
            try:
                from app import database
                if database.available():
                    curr_ver_obj = database.get_current_release_version(app_name)
                    if curr_ver_obj:
                        auth_semver = curr_ver_obj.get("version", "")
            except Exception:
                pass

            app = ApplicationRelease(
                application=app_name,
                latest_version=auth_semver,
                latest_revision=lead_sha,
                current_semver=auth_semver,
                latest_artifacts={
                    "git_repo": app_info["source_repo"],
                    "git_revision": lead_sha,
                    "image": env_images.get(lead_stage, ""),
                },
                stages=stages_data,
                needs_attention=len(app_attention_reasons) > 0,
                attention_reasons=app_attention_reasons,
                environment_customers=app_info.get("environment_customers") or {},
            )
            all_apps_data.append(app)

        # Build overview text
        first_app = all_apps_data[0] if all_apps_data else None
        lead_summary = "All environments aligned"
        if first_app and first_app.stages:
            last_stage = first_app.stages[-1]
            if last_stage.behind_count is not None and last_stage.behind_count > 0:
                lead_summary = f"{first_app.stages[0].stage} is leading {last_stage.stage} by {last_stage.behind_count} commit(s)"
            elif last_stage.version != "unavailable":
                lead_summary = f"{first_app.stages[0].stage} and {last_stage.stage} status: {last_stage.behind_label}"

        return ReleaseOverview(
            summary=ReleaseSummary(
                total_releases=len(all_apps_data),
                healthy=sum(1 for a in all_apps_data for s in a.stages if s.health == "healthy"),
                behind=sum(1 for a in all_apps_data for s in a.stages if s.behind_count and s.behind_count > 0),
            ),
            stages=all_stages_collected,
            applications=all_apps_data,
            needs_attention=needs_attention_list,
            timeline=all_timeline_events[:30],
            leading_summary=lead_summary,
            last_updated=datetime.now(timezone.utc).isoformat(),
        )

    def get_application_detail(self, app_name: str) -> Optional[ReleaseDetail]:
        if not self.enabled:
            return None
        overview = self.get_overview()
        if not overview:
            return None

        # Look up configured app info to get correct source and deploy repo
        app_source = self._config.source_repo
        app_deploy = self._config.deploy_repo
        try:
            from app import database
            if database.available():
                rec = database.get_release_application(app_name)
                if rec:
                    app_source = rec.get("source_repo") or app_source
                    app_deploy = rec.get("deploy_repo") or app_deploy
        except Exception:
            pass

        for app in overview.applications:
            if app.application == app_name:
                # Dynamically retrieve change notes from GitHub compare API or source commits
                changes: List[str] = []
                lead_sha = app.latest_revision
                if lead_sha and lead_sha != "unavailable":
                    # If we have a previous environment (e.g. TST or UAT), compare commits
                    base_sha = ""
                    for s in reversed(app.stages):
                        rev = s.artifacts.get("git_revision") if s.artifacts else ""
                        if rev and rev != "unavailable" and rev != lead_sha:
                            base_sha = rev
                            break

                    if base_sha:
                        cmp_res = self._compare_commits(base_sha, lead_sha, source_repo=app_source)
                        for c in cmp_res.get("commits", [])[:8]:
                            msg = c.get("commit", {}).get("message", "").splitlines()[0]
                            c_sha = c.get("sha", "")[:7]
                            changes.append(f"{c_sha}: {msg}")

                    # Fallback to the latest commit message on lead_sha if compare returned no commits
                    if not changes:
                        cinfo = self._fetch_commit_info(lead_sha, source_repo=app_source)
                        if cinfo and "commit" in cinfo:
                            msg = cinfo["commit"]["message"].splitlines()[0]
                            changes.append(f"{lead_sha[:7]}: {msg}")

                if not changes:
                    changes = ["No change notes available"]

                # Build history list dynamically from stage deployment information
                history: List[Dict[str, Any]] = []
                for s in app.stages:
                    rev = s.artifacts.get("git_revision", "") if s.artifacts else ""
                    if rev and rev != "unavailable":
                        cinfo = self._fetch_commit_info(rev, source_repo=app_source)
                        author = cinfo.get("commit", {}).get("author", {}).get("name", "Unknown") if cinfo else "Unknown"
                        history.append({
                            "version": rev[:7],
                            "stage": s.stage,
                            "timestamp": s.deployed_at or "",
                            "author": author,
                        })

                return ReleaseDetail(
                    application=app.application,
                    latest_version=app.latest_version,
                    latest_revision=app.latest_revision,
                    artifacts=app.latest_artifacts,
                    stages=app.stages,
                    pipeline=[{
                        "stage": s.stage,
                        "state": s.state,
                        "version": s.version,
                        "health": s.health,
                        "behind_count": s.behind_count,
                        "behind_label": s.behind_label,
                        "sync_state": s.sync_state,
                        "age_seconds": s.age_seconds,
                    } for s in app.stages],
                    history=history,
                    changes=changes,
                    source_links={
                        "source_repo": f"https://github.com/{app_source}",
                        "deploy_repo": f"https://github.com/{app_deploy}",
                    }
                )
        return None


# ---------------------------------------------------------------------------
# Composite provider — merges all configured sources
# ---------------------------------------------------------------------------

class CompositeReleaseProvider:
    """Merges data from all configured release providers.

    When no providers are configured or enabled, returns a clean
    "not_configured" response with zero fake data.
    """

    def __init__(self, config: Optional[ReleaseConfig] = None):
        self._config = config or ReleaseConfig.from_env()
        self._kargo = KargoProvider(self._config)
        self._argocd = ArgoCDProvider(self._config)
        self._k8s = KubernetesReleaseProvider(self._config)
        self._overview_cache: Optional[Dict[str, Any]] = None
        self._overview_cache_time: float = 0.0
        self._cache_ttl: float = 120.0  # seconds

    @property
    def any_configured(self) -> bool:
        return self._kargo.enabled or self._argocd.enabled or self._k8s.enabled

    def get_integrations(self) -> Dict[str, Dict[str, str]]:
        """Return health status of all integrations (configured or not)."""
        result = {}
        for provider in (self._kargo, self._argocd, self._k8s):
            status = provider.get_integration_status()
            result[status.name] = {
                "state": status.state,
                "message": status.message,
                "url": status.url,
            }
        return result

    def get_overview(self, force_refresh: bool = False) -> Dict[str, Any]:
        """Build the full release overview payload with in-memory caching."""
        import time
        now_ts = time.time()
        if not force_refresh and self._overview_cache and (now_ts - self._overview_cache_time < self._cache_ttl):
            return self._overview_cache

        now = datetime.now(timezone.utc).isoformat()
        integrations = self.get_integrations()

        if not self.any_configured:
            # If explicit environments were configured via RELEASE_ENVIRONMENTS, expose them even in standby
            env_stages = list(self._config.configured_environments) if self._config.configured_environments else []
            standby_apps: List[Dict[str, Any]] = []
            standby_error = ""
            try:
                from app import database
                if database.available():
                    db_apps = database.list_release_applications(active_only=True)
                    for da in db_apps:
                        app_envs = da.get("environments") or env_stages
                        for ae in app_envs:
                            if ae not in env_stages:
                                env_stages.append(ae)
                        curr_ver_obj = database.get_current_release_version(da.get("app_name", ""))
                        auth_ver = (curr_ver_obj or {}).get("version") or ""
                        auth_sha = (curr_ver_obj or {}).get("commit_sha") or ""
                        env_customers = da.get("environment_customers") or {}
                        standby_apps.append({
                            "application": da.get("app_name", ""),
                            "latest_version": auth_ver,
                            "latest_revision": auth_sha,
                            "current_semver": auth_ver,
                            "latest_artifacts": {
                                "git_repo": da.get("source_repo", ""),
                                "git_revision": auth_sha,
                                "image": "",
                            },
                            "stages": [
                                {
                                    "stage": s,
                                    "version": "",
                                    "git_sha": "",
                                    "semver": "",
                                    "state": "unknown",
                                    "health": "unknown",
                                    "sync_state": "",
                                    "promotion_state": "",
                                    "deployed_at": None,
                                    "age_seconds": None,
                                    "behind_count": None,
                                    "behind_label": "",
                                    "blocker": None,
                                    "artifacts": None,
                                    "ingress_hosts": [],
                                    "customers": env_customers.get(s, []),
                                } for s in app_envs
                            ],
                            "needs_attention": False,
                            "attention_reasons": [],
                            "environment_customers": env_customers,
                        })
            except Exception as exc:
                logger.warning("Could not populate standby applications: %s", exc)
                standby_error = f"Registered applications could not be loaded: {exc}"

            res = {
                "summary": asdict(ReleaseSummary(total_releases=len(standby_apps))),
                "stages": env_stages,
                "applications": standby_apps,
                "needs_attention": [],
                "timeline": [],
                "leading_summary": "Environment state is unknown: no provider is connected" if env_stages else "No environments configured",
                "integrations": integrations,
                "configured": len(standby_apps) > 0,
                "message": standby_error or "No release management integrations are configured. Enable Kubernetes (K8S_ENABLED) or Argo CD (ARGOCD_ENABLED) to see live release data." if not standby_apps else "No live release provider is connected. Showing registered versions only; per-environment deployment state is unknown until Kubernetes (K8S_ENABLED) or Argo CD (ARGOCD_ENABLED) is enabled.",
                "last_updated": now,
            }
            self._overview_cache = res
            self._overview_cache_time = now_ts
            return res

        # Merge data from all enabled providers
        all_apps: List[ApplicationRelease] = []
        all_stages: List[str] = list(self._config.configured_environments)
        timeline_events: List[Dict[str, Any]] = []

        for provider in (self._kargo, self._argocd, self._k8s):
            try:
                overview = provider.get_overview()
                if overview and overview.applications:
                    all_apps.extend(overview.applications)
                if overview and overview.stages:
                    for s in overview.stages:
                        if s not in all_stages:
                            all_stages.append(s)
                if overview and overview.timeline:
                    timeline_events.extend(overview.timeline)
            except Exception as exc:
                logger.warning("Release provider error: %s", exc)

        # Build summary and calculate leading/behind overview
        summary = ReleaseSummary()
        needs_attention: List[Dict[str, Any]] = []
        leading_summary = "All environments aligned"
        max_behind_overall = 0
        leading_stage = all_stages[0] if all_stages else ""
        trailing_stage = all_stages[-1] if all_stages else ""

        for app in all_apps:
            summary.total_releases += 1
            for stage in app.stages:
                if stage.state == ReleaseState.DEPLOYING.value:
                    summary.deploying += 1
                elif stage.state in (ReleaseState.PROMOTION_PENDING.value,
                                     ReleaseState.VERIFYING.value):
                    summary.pending += 1
                elif stage.state == ReleaseState.FAILED.value:
                    summary.failed += 1
                elif stage.state in (ReleaseState.HEALTHY.value,
                                     ReleaseState.DEPLOYED.value):
                    summary.healthy += 1
                if stage.behind_count and stage.behind_count > 0:
                    summary.behind += 1
                    if stage.behind_count > max_behind_overall:
                        max_behind_overall = stage.behind_count

            if app.needs_attention:
                needs_attention.append({
                    "application": app.application,
                    "reasons": app.attention_reasons,
                })

        if max_behind_overall > 0 and leading_stage and trailing_stage:
            leading_summary = f"{leading_stage} is leading {trailing_stage} by {max_behind_overall} release(s)"

        res = {
            "summary": asdict(summary),
            "stages": all_stages,
            "applications": [asdict(a) for a in all_apps],
            "needs_attention": needs_attention,
            "timeline": timeline_events,
            "leading_summary": leading_summary,
            "integrations": integrations,
            "configured": True,
            "last_updated": now,
        }
        self._overview_cache = res
        self._overview_cache_time = now_ts
        return res

    def get_application_detail(self, app_name: str) -> Optional[Dict[str, Any]]:
        """Get detailed view for a single application."""
        for provider in (self._kargo, self._argocd, self._k8s):
            try:
                detail = provider.get_application_detail(app_name)
                if detail:
                    return asdict(detail)
            except Exception as exc:
                logger.warning("Release detail error for %s: %s", app_name, exc)
        return None

    def get_health(self) -> Dict[str, Any]:
        """Return integration health without affecting Dynamic Runner health."""
        integrations = self.get_integrations()
        # Determine overall release-management health
        states = [v["state"] for v in integrations.values()]
        if all(s == IntegrationState.NOT_CONFIGURED.value for s in states):
            overall = IntegrationState.NOT_CONFIGURED.value
        elif any(s == IntegrationState.UNAVAILABLE.value for s in states):
            overall = IntegrationState.DEGRADED.value
        elif any(s == IntegrationState.HEALTHY.value for s in states):
            overall = IntegrationState.HEALTHY.value
        else:
            overall = IntegrationState.NOT_CONFIGURED.value

        return {
            "overall": overall,
            "integrations": integrations,
            "message": "Release management integration health. "
                       "This does NOT affect Dynamic Runner functionality.",
        }


# ---------------------------------------------------------------------------
# Module-level singleton
# ---------------------------------------------------------------------------

_provider: Optional[CompositeReleaseProvider] = None


def get_provider() -> CompositeReleaseProvider:
    global _provider
    if _provider is None:
        _provider = CompositeReleaseProvider()
    return _provider


def reset_provider() -> None:
    """Reset singleton for testing."""
    global _provider
    _provider = None
