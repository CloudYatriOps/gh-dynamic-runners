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

import logging
import os
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional, Protocol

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


@dataclass
class ApplicationRelease:
    """One row in the release matrix: an application and its stages."""
    application: str = ""
    latest_version: str = ""
    latest_revision: str = ""
    latest_artifacts: Optional[Dict[str, str]] = None
    stages: List[StageStatus] = field(default_factory=list)
    needs_attention: bool = False
    attention_reasons: List[str] = field(default_factory=list)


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
class ReleaseOverview:
    """Full payload returned by GET /api/releases/overview."""
    summary: ReleaseSummary = field(default_factory=ReleaseSummary)
    stages: List[str] = field(default_factory=list)
    applications: List[ApplicationRelease] = field(default_factory=list)
    needs_attention: List[Dict[str, Any]] = field(default_factory=list)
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
    refresh_interval: int = 30  # seconds

    @classmethod
    def from_env(cls) -> "ReleaseConfig":
        def _bool(name: str, default: bool = False) -> bool:
            return os.getenv(name, str(default)).lower() in {"1", "true", "yes", "on"}

        return cls(
            kargo_enabled=_bool("KARGO_ENABLED", False),
            kargo_api_url=os.getenv("KARGO_API_URL", ""),
            kargo_namespace=os.getenv("KARGO_NAMESPACE", ""),
            kargo_token=os.getenv("KARGO_TOKEN", ""),
            argocd_enabled=_bool("ARGOCD_ENABLED", False),
            argocd_api_url=os.getenv("ARGOCD_API_URL", ""),
            argocd_token=os.getenv("ARGOCD_TOKEN", ""),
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

    @property
    def any_configured(self) -> bool:
        return self._kargo.enabled or self._argocd.enabled

    def get_integrations(self) -> Dict[str, Dict[str, str]]:
        """Return health status of all integrations (configured or not)."""
        result = {}
        for provider in (self._kargo, self._argocd):
            status = provider.get_integration_status()
            result[status.name] = {
                "state": status.state,
                "message": status.message,
                "url": status.url,
            }
        return result

    def get_overview(self) -> Dict[str, Any]:
        """Build the full release overview payload."""
        now = datetime.now(timezone.utc).isoformat()
        integrations = self.get_integrations()

        if not self.any_configured:
            return {
                "summary": asdict(ReleaseSummary()),
                "stages": [],
                "applications": [],
                "needs_attention": [],
                "integrations": integrations,
                "configured": False,
                "message": "No release management integrations are configured. "
                           "Enable Kargo (KARGO_ENABLED, KARGO_API_URL) or "
                           "Argo CD (ARGOCD_ENABLED, ARGOCD_API_URL) to see live release data.",
                "last_updated": now,
            }

        # Merge data from all enabled providers
        all_apps: List[ApplicationRelease] = []
        all_stages: List[str] = []

        for provider in (self._kargo, self._argocd):
            try:
                overview = provider.get_overview()
                if overview and overview.applications:
                    all_apps.extend(overview.applications)
                if overview and overview.stages:
                    for s in overview.stages:
                        if s not in all_stages:
                            all_stages.append(s)
            except Exception as exc:
                logger.warning("Release provider error: %s", exc)

        # Build summary
        summary = ReleaseSummary()
        needs_attention: List[Dict[str, Any]] = []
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

            if app.needs_attention:
                needs_attention.append({
                    "application": app.application,
                    "reasons": app.attention_reasons,
                })

        return {
            "summary": asdict(summary),
            "stages": all_stages,
            "applications": [asdict(a) for a in all_apps],
            "needs_attention": needs_attention,
            "integrations": integrations,
            "configured": True,
            "last_updated": now,
        }

    def get_application_detail(self, app_name: str) -> Optional[Dict[str, Any]]:
        """Get detailed view for a single application."""
        for provider in (self._kargo, self._argocd):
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
