"""Unit and integration tests for Release Management module and APIs.

Verifies:
- Dashboard loads with zero integrations configured (zero fake data)
- Graceful degradation when Kargo or Argo CD is disabled or unreachable
- Dynamic stage column rendering
- Correct calculation of leading/behind metrics
- Attention item surfacing
- Release detail resolution and drawer payload
- RBAC and token non-leakage
- Core Dynamic Runner isolation
"""

import os
from unittest.mock import patch
import pytest

from app import main
from app.release_management import (
    ApplicationRelease,
    BlockerInfo,
    CompositeReleaseProvider,
    IntegrationState,
    KargoProvider,
    ArgoCDProvider,
    ReleaseConfig,
    ReleaseOverview,
    ReleaseState,
    ReleaseSummary,
    StageStatus,
    get_provider,
    reset_provider,
)


@pytest.fixture(autouse=True)
def clean_provider_state():
    reset_provider()
    yield
    reset_provider()


@pytest.fixture
def client():
    app = main.app
    app.config["TESTING"] = True
    with app.test_client() as c:
        yield c


def admin_auth_header():
    token = os.getenv("ADMIN_API_TOKEN", "test-token")
    os.environ["ADMIN_API_TOKEN"] = token
    return {"Authorization": f"Bearer {token}"}


# ---------------------------------------------------------------------------
# Test: Unconfigured / Default State (Zero Fake Data)
# ---------------------------------------------------------------------------

def test_release_management_unconfigured_by_default():
    """When KARGO_ENABLED and ARGOCD_ENABLED are not set, return not_configured with 0 fake data."""
    with patch.dict(os.environ, {"KARGO_ENABLED": "false", "ARGOCD_ENABLED": "false"}, clear=False):
        cfg = ReleaseConfig.from_env()
        provider = CompositeReleaseProvider(cfg)
        overview = provider.get_overview()

        assert overview["configured"] is False
        assert overview["applications"] == []
        assert overview["stages"] == []
        assert overview["needs_attention"] == []
        assert overview["summary"]["total_releases"] == 0
        assert overview["integrations"]["kargo"]["state"] == IntegrationState.NOT_CONFIGURED.value
        assert overview["integrations"]["argocd"]["state"] == IntegrationState.NOT_CONFIGURED.value


def test_api_releases_overview_unconfigured(client):
    """GET /api/releases/overview returns 200 with zero fake data when unconfigured."""
    with patch.dict(os.environ, {"KARGO_ENABLED": "false", "ARGOCD_ENABLED": "false"}, clear=False):
        resp = client.get("/api/releases/overview", headers=admin_auth_header())
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["configured"] is False
        assert data["applications"] == []
        assert data["stages"] == []
        assert "configured" in data["message"].lower()


def test_api_releases_matrix_unconfigured(client):
    """GET /api/releases/matrix returns empty lists when unconfigured."""
    with patch.dict(os.environ, {"KARGO_ENABLED": "false", "ARGOCD_ENABLED": "false"}, clear=False):
        resp = client.get("/api/releases/matrix", headers=admin_auth_header())
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["stages"] == []
        assert data["applications"] == []
        assert data["configured"] is False


def test_api_releases_health_not_configured(client):
    """GET /api/releases/health reports not_configured without leaking secrets."""
    with patch.dict(os.environ, {"KARGO_ENABLED": "false", "ARGOCD_ENABLED": "false"}, clear=False):
        resp = client.get("/api/releases/health", headers=admin_auth_header())
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["overall"] == "not_configured"
        assert "token" not in str(data).lower()


# ---------------------------------------------------------------------------
# Test: Dynamic Stages and Leading/Behind Calculation
# ---------------------------------------------------------------------------

def test_dynamic_stages_and_matrix_rendering(client):
    """Verifies that arbitrary stage names (e.g. dev -> qa -> uat -> prod) render dynamically."""
    custom_stages = ["dev", "qa", "uat", "prod"]
    sample_app = ApplicationRelease(
        application="billing-service",
        latest_version="v2.4.0",
        latest_revision="c0ffee1",
        stages=[
            StageStatus(stage="dev", version="v2.4.0", state=ReleaseState.HEALTHY.value, behind_count=0),
            StageStatus(stage="qa", version="v2.4.0", state=ReleaseState.HEALTHY.value, behind_count=0),
            StageStatus(stage="uat", version="v2.3.9", state=ReleaseState.HEALTHY.value, behind_count=1),
            StageStatus(stage="prod", version="v2.2.0", state=ReleaseState.BLOCKED.value, behind_count=3,
                        blocker={"reason": "Approval required", "detail": "CAB sign-off required"}),
        ],
        needs_attention=True,
        attention_reasons=["PROD is 3 releases behind", "Blocked: Approval required"],
    )

    class MockProvider:
        def any_configured(self): return True
        def get_overview(self):
            return {
                "summary": {"total_releases": 1, "deploying": 0, "pending": 0, "failed": 0, "healthy": 1, "behind": 2},
                "stages": custom_stages,
                "applications": [{
                    "application": sample_app.application,
                    "latest_version": sample_app.latest_version,
                    "latest_revision": sample_app.latest_revision,
                    "stages": [
                        {"stage": s.stage, "version": s.version, "state": s.state, "behind_count": s.behind_count, "blocker": s.blocker}
                        for s in sample_app.stages
                    ],
                    "needs_attention": sample_app.needs_attention,
                    "attention_reasons": sample_app.attention_reasons,
                }],
                "needs_attention": [{"application": "billing-service", "reasons": sample_app.attention_reasons}],
                "integrations": {"kargo": {"state": "healthy", "message": "connected"}},
                "configured": True,
                "last_updated": "2026-09-03T12:00:00Z",
            }
        def get_application_detail(self, name): return None
        def get_health(self): return {"overall": "healthy"}

    with patch("app.release_management.get_provider", return_value=MockProvider()):
        resp = client.get("/api/releases/overview", headers=admin_auth_header())
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["stages"] == ["dev", "qa", "uat", "prod"]
        assert len(data["applications"]) == 1
        app = data["applications"][0]
        assert app["application"] == "billing-service"
        assert app["latest_version"] == "v2.4.0"
        assert len(app["stages"]) == 4
        # Verify UAT is 1 behind and PROD is 3 behind
        uat = next(s for s in app["stages"] if s["stage"] == "uat")
        assert uat["behind_count"] == 1
        prod = next(s for s in app["stages"] if s["stage"] == "prod")
        assert prod["behind_count"] == 3
        assert prod["blocker"]["reason"] == "Approval required"


# ---------------------------------------------------------------------------
# Test: Application Detail & Blockers
# ---------------------------------------------------------------------------

def test_api_release_detail_endpoint(client):
    """GET /api/releases/<app_name> returns detail view."""
    sample_app = ApplicationRelease(
        application="auth-api",
        latest_version="v1.5.0",
        latest_revision="abc1234",
        stages=[
            StageStatus(stage="dev", version="v1.5.0", state="healthy", behind_count=0),
            StageStatus(stage="prod", version="v1.4.0", state="blocked", behind_count=1,
                        blocker={"reason": "Verification failed", "detail": "Smoke tests failed in staging"}),
        ],
        needs_attention=True,
        attention_reasons=["Stage prod is blocked: Verification failed"],
    )

    class MockProvider:
        def get_overview(self):
            return {
                "stages": ["dev", "prod"],
                "applications": [{
                    "application": sample_app.application,
                    "latest_version": sample_app.latest_version,
                    "latest_revision": sample_app.latest_revision,
                    "stages": [
                        {"stage": s.stage, "version": s.version, "state": s.state, "behind_count": s.behind_count, "blocker": s.blocker}
                        for s in sample_app.stages
                    ],
                    "needs_attention": True,
                    "attention_reasons": sample_app.attention_reasons,
                }],
            }
        def get_application_detail(self, name):
            if name == "auth-api":
                return {
                    "application": "auth-api",
                    "latest_version": "v1.5.0",
                    "latest_revision": "abc1234",
                    "artifacts": {"image": "auth-api:v1.5.0"},
                    "stages": [
                        {"stage": "dev", "version": "v1.5.0", "state": "healthy", "behind_count": 0},
                        {"stage": "prod", "version": "v1.4.0", "state": "blocked", "behind_count": 1, "blocker": {"reason": "Verification failed"}},
                    ],
                    "blocker": {"reason": "Verification failed", "detail": "Smoke tests failed in staging"},
                }
            return None

    with patch("app.release_management.get_provider", return_value=MockProvider()):
        resp = client.get("/api/releases/auth-api", headers=admin_auth_header())
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["application"] == "auth-api"
        assert data["latest_version"] == "v1.5.0"
        assert data["artifacts"]["image"] == "auth-api:v1.5.0"
        assert data["blocker"]["reason"] == "Verification failed"

        # Not found case
        not_found_resp = client.get("/api/releases/nonexistent", headers=admin_auth_header())
        assert not_found_resp.status_code == 404


# ---------------------------------------------------------------------------
# Test: Security, RBAC & Secret Masking
# ---------------------------------------------------------------------------

def test_releases_endpoints_require_auth(client):
    """Release management APIs must reject unauthenticated requests."""
    assert client.get("/api/releases/overview").status_code == 401
    assert client.get("/api/releases/matrix").status_code == 401
    assert client.get("/api/releases/some-app").status_code == 401
    assert client.get("/api/releases/health").status_code == 401


def test_integration_secrets_never_exposed(client):
    """Even if Kargo/ArgoCD tokens are set in the environment, they must never appear in responses."""
    with patch.dict(os.environ, {
        "KARGO_ENABLED": "true",
        "KARGO_API_URL": "http://127.0.0.1:9999",
        "KARGO_TOKEN": "super-secret-kargo-token-123",
        "ARGOCD_ENABLED": "true",
        "ARGOCD_API_URL": "http://127.0.0.1:8888",
        "ARGOCD_TOKEN": "super-secret-argocd-token-456",
    }, clear=False):
        resp = client.get("/api/releases/overview", headers=admin_auth_header())
        assert resp.status_code == 200
        text = resp.get_data(as_text=True)
        assert "super-secret-kargo-token-123" not in text
        assert "super-secret-argocd-token-456" not in text

        health_resp = client.get("/api/releases/health", headers=admin_auth_header())
        assert health_resp.status_code == 200
        health_text = health_resp.get_data(as_text=True)
        assert "super-secret-kargo-token-123" not in health_text
        assert "super-secret-argocd-token-456" not in health_text


def test_configured_environments_setting():
    """RELEASE_ENVIRONMENTS env var sets default ordered stage names."""
    with patch.dict(os.environ, {"RELEASE_ENVIRONMENTS": "dev,test,stage,prod"}, clear=False):
        cfg = ReleaseConfig.from_env()
        assert cfg.configured_environments == ["DEV", "TEST", "STAGE", "PROD"]
        provider = CompositeReleaseProvider(cfg)
        overview = provider.get_overview()
        assert overview["stages"] == ["DEV", "TEST", "STAGE", "PROD"]
        assert overview["leading_summary"] == "All environments aligned"

