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
    CompositeReleaseProvider,
    IntegrationState,
    KubernetesReleaseProvider,
    ReleaseConfig,
    ReleaseState,
    StageStatus,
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


def test_kubernetes_release_provider_disabled():
    """Kubernetes provider disabled by default or without kubeconfig."""
    with patch.dict(os.environ, {"K8S_ENABLED": "false"}, clear=False):
        cfg = ReleaseConfig.from_env()
        k8s_provider = KubernetesReleaseProvider(cfg)
        assert k8s_provider.enabled is False
        status = k8s_provider.get_integration_status()
        assert status.state == IntegrationState.NOT_CONFIGURED.value
        assert k8s_provider.get_overview() is None


def test_kubernetes_release_provider_with_mock_kubeconfig(tmp_path):
    """Kubernetes provider discovers workloads and stages when enabled with kubeconfig."""
    kubeconfig_file = tmp_path / "kubeconfig"
    kubeconfig_file.write_text("clusters:\n- cluster:\n    server: https://10.0.0.1:6443\n  name: k8s-test\n")
    
    mock_gitops = {
        "dev": {"services": {"recording": {"image": {"tag": "fbaf868541dcecef8a24f4517be30d8a43b09c73", "repository": "dev/recording"}}}},
        "tst": {"services": {"recording": {"image": {"tag": "e7c21f078a1fb1e3130303f1358f0357c6d7226e", "repository": "tst/recording"}}}},
        "uat": {"services": {"recording": {"image": {"tag": "16a5e31b8160d6f677cf7c2d168f5b38b1ecb4ea", "repository": "uat/recording"}}}},
    }

    def mock_fetch_gitops(self, env):
        return mock_gitops.get(env.lower(), {})

    def mock_compare(self, base, head):
        if base == head:
            return {"status": "identical", "ahead_by": 0, "behind_by": 0}
        if "e7c21f0" in base:
            return {"status": "ahead", "ahead_by": 17, "behind_by": 0}
        if "16a5e31" in base:
            return {"status": "diverged", "ahead_by": 140, "behind_by": 1}
        return {"status": "identical", "ahead_by": 0, "behind_by": 0}

    with patch.dict(os.environ, {
        "K8S_ENABLED": "true",
        "KUBECONFIG": str(kubeconfig_file),
        "RELEASE_ENVIRONMENTS": "dev,tst,uat",
        "RELEASE_APP": "winfotest2.0",
    }, clear=False), \
    patch.object(KubernetesReleaseProvider, "_fetch_gitops_env_tags", mock_fetch_gitops), \
    patch.object(KubernetesReleaseProvider, "_compare_commits", mock_compare), \
    patch.object(KubernetesReleaseProvider, "_fetch_recent_deploy_commits", return_value=[{"sha": "12345678", "commit": {"message": "gitops(dev): update recording", "author": {"name": "Bot", "date": "2026-09-03T12:00:00Z"}}}]):
        cfg = ReleaseConfig.from_env()
        assert cfg.k8s_enabled is True
        assert cfg.configured_environments == ["DEV", "TST", "UAT"]
        assert cfg.release_app == "winfotest2.0"
        
        provider = CompositeReleaseProvider(cfg)
        assert provider.any_configured is True
        
        overview = provider.get_overview()
        assert overview["configured"] is True
        assert overview["stages"] == ["DEV", "TST", "UAT"]
        assert len(overview["applications"]) == 1
        app = overview["applications"][0]
        assert app["application"] == "winfotest2.0"
        assert len(app["stages"]) == 3
        assert [s["stage"] for s in app["stages"]] == ["DEV", "TST", "UAT"]
        
        integrations = overview["integrations"]
        assert "kubernetes" in integrations
        assert integrations["kubernetes"]["state"] == IntegrationState.HEALTHY.value
        assert overview["summary"]["total_releases"] == 1
        assert overview["summary"]["healthy"] == 3
        assert overview["summary"]["behind"] == 2
        assert len(overview["timeline"]) > 0
        assert "DEV is leading UAT" in overview["leading_summary"]


def test_kubernetes_release_provider_ancestry_and_detail(tmp_path):
    """Verifies that Kubernetes provider computes mathematical Git ancestry (behind / diverged) and resolves detail drawer."""
    kubeconfig_file = tmp_path / "kubeconfig"
    kubeconfig_file.write_text("clusters:\n- cluster:\n    server: https://10.0.0.1:6443\n  name: k8s-test\n")

    mock_gitops = {
        "dev": {"services": {"recording": {"image": {"tag": "fbaf868541dcecef8a24f4517be30d8a43b09c73", "repository": "dev/recording"}}}},
        "tst": {"services": {"recording": {"image": {"tag": "e7c21f078a1fb1e3130303f1358f0357c6d7226e", "repository": "tst/recording"}}}},
        "uat": {"services": {"recording": {"image": {"tag": "16a5e31b8160d6f677cf7c2d168f5b38b1ecb4ea", "repository": "uat/recording"}}}},
    }

    def mock_fetch_gitops(self, env):
        return mock_gitops.get(env.lower(), {})

    def mock_compare(self, base, head):
        if base == head:
            return {"status": "identical", "ahead_by": 0, "behind_by": 0, "commits": []}
        if "e7c21f0" in base:
            return {"status": "ahead", "ahead_by": 17, "behind_by": 0, "commits": [{"sha": "e1af31f", "commit": {"message": "Centralize frontend URLs"}}]}
        if "16a5e31" in base:
            return {"status": "diverged", "ahead_by": 140, "behind_by": 1, "commits": []}
        return {"status": "identical", "ahead_by": 0, "behind_by": 0, "commits": []}

    with patch.dict(os.environ, {
        "K8S_ENABLED": "true",
        "KUBECONFIG": str(kubeconfig_file),
        "RELEASE_ENVIRONMENTS": "dev,tst,uat",
        "RELEASE_APP": "winfotest2.0",
    }, clear=False), \
    patch.object(KubernetesReleaseProvider, "_fetch_gitops_env_tags", mock_fetch_gitops), \
    patch.object(KubernetesReleaseProvider, "_compare_commits", mock_compare):
        cfg = ReleaseConfig.from_env()
        k8s_provider = KubernetesReleaseProvider(cfg)
        overview = k8s_provider.get_overview()
        assert overview is not None
        app = overview.applications[0]
        assert app.application == "winfotest2.0"

        stage_map = {s.stage: s for s in app.stages}
        assert stage_map["DEV"].behind_count == 0
        assert stage_map["DEV"].behind_label == "CURRENT"
        assert stage_map["TST"].behind_count == 17
        assert "BEHIND" in stage_map["TST"].behind_label
        assert stage_map["UAT"].behind_count == 140
        assert "DIVERGED" in stage_map["UAT"].behind_label

        detail = k8s_provider.get_application_detail("winfotest2.0")
        assert detail is not None
        assert detail.application == "winfotest2.0"
        assert len(detail.pipeline) == 3
        assert len(detail.changes) > 0
        assert len(detail.history) == 3
        assert "source_repo" in detail.source_links


def test_kubernetes_provider_missing_gitops_returns_unavailable_not_stale_fallback(tmp_path):
    """Proves that when GitOps manifests or GitHub API data are unreachable, provider returns unavailable, never stale production data."""
    kubeconfig_file = tmp_path / "kubeconfig"
    kubeconfig_file.write_text("clusters:\n- cluster:\n    server: https://10.0.0.1:6443\n  name: k8s-test\n")

    with patch.dict(os.environ, {
        "K8S_ENABLED": "true",
        "KUBECONFIG": str(kubeconfig_file),
        "RELEASE_ENVIRONMENTS": "dev,tst,uat",
        "RELEASE_APP": "winfotest2.0",
    }, clear=False):
        cfg = ReleaseConfig.from_env()
        provider = KubernetesReleaseProvider(cfg)
        # Mock _fetch_gitops_env_tags to return empty dictionary (unreachable / no services)
        with patch.object(provider, "_fetch_gitops_env_tags", return_value={}):
            overview = provider.get_overview()
            assert overview is not None
            app = overview.applications[0]
            for s in app.stages:
                assert s.version == "unavailable"
                assert s.health == "unknown"
                assert s.behind_count is None
                assert s.behind_label == "Unavailable"


def test_timeline_grouping_clusters_service_updates():
    """Proves that multiple image-update commits within 15 minutes are grouped into a coherent deployment event."""
    cfg = ReleaseConfig(release_app="winfotest2.0", deploy_repo="WinfoSolutions/winfotest-deploy")
    provider = KubernetesReleaseProvider(cfg)

    raw_commits = [
        {
            "sha": "84c2367b11111111111111111111111111111111",
            "commit": {
                "message": "gitops(dev): update execution image tag to fbaf868541dcecef8a24f4517be30d8a43b09c73",
                "author": {"name": "CI Bot (Deploy)", "date": "2026-09-03T12:54:36Z"}
            }
        },
        {
            "sha": "8efd096f22222222222222222222222222222222",
            "commit": {
                "message": "gitops(dev): update admin image tag to fbaf868541dcecef8a24f4517be30d8a43b09c73",
                "author": {"name": "CI Bot (Deploy)", "date": "2026-09-03T12:52:02Z"}
            }
        },
        {
            "sha": "ee69101e33333333333333333333333333333333",
            "commit": {
                "message": "gitops(dev): update recording image tag to fbaf868541dcecef8a24f4517be30d8a43b09c73",
                "author": {"name": "CI Bot (Deploy)", "date": "2026-09-03T12:51:48Z"}
            }
        },
        {
            "sha": "08c3b30a44444444444444444444444444444444",
            "commit": {
                "message": "gitops(tst): update execution image tag to e7c21f078a1fb1e3130303f1358f0357c6d7226e",
                "author": {"name": "CI Bot (Deploy)", "date": "2026-09-03T06:32:24Z"}
            }
        }
    ]

    events = provider._group_deploy_commits_into_events(raw_commits, "winfotest2.0")
    # The 3 DEV commits within 3 minutes must be grouped into 1 event
    assert len(events) == 2
    dev_event = next(e for e in events if e["environment"] == "DEV")
    assert dev_event["actor"] == "CI Bot (Deploy)"
    assert "coordinated deployment of execution, admin, recording" in dev_event["message"]
    assert "execution" in dev_event["services"]
    assert "admin" in dev_event["services"]
    assert "recording" in dev_event["services"]

    tst_event = next(e for e in events if e["environment"] == "TST")
    assert tst_event["environment"] == "TST"


# ---------------------------------------------------------------------------
# Test: Semantic Release Authority APIs (Version Query, Claim, History, Callback)
# ---------------------------------------------------------------------------

def test_api_release_version_query_default(client):
    """GET /api/releases/<app>/version returns authoritative baseline version 1.4.7 with SemVer breakdown."""
    with patch("app.database.get_release_application") as mock_get_app:
        mock_get_app.return_value = {
            "app_name": "winfotest2.0",
            "current_version": "1.4.7",
            "previous_version": "1.4.6",
            "last_release_sha": "a1b2c3d4",
            "last_release_type": "patch",
            "last_released_at": "2026-09-08T12:00:00Z"
        }
        resp = client.get("/api/releases/winfotest2.0/version", headers=admin_auth_header())
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["application"] == "winfotest2.0"
        assert data["current_version"] == "1.4.7"
        assert data["major"] == 1
        assert data["minor"] == 4
        assert data["patch"] == 7
        assert data["next_calculated"]["patch"] == "1.4.8"
        assert data["next_calculated"]["minor"] == "1.5.0"
        assert data["next_calculated"]["major"] == "2.0.0"


def test_api_release_claim_version_success_and_conflict(client):
    """POST /api/releases/<app>/claim-version handles optimistic locking and atomic CAS."""
    # 1. Successful claim
    with patch("app.database.claim_next_version") as mock_claim:
        mock_claim.return_value = (
            True,
            "1.4.8",
            {
                "status": "claimed",
                "application": "winfotest2.0",
                "version": "1.4.8",
                "previous_version": "1.4.7",
                "source_sha": "abc1234",
                "pr_number": 42,
                "release_type": "patch",
            },
        )
        payload = {
            "expected_previous_version": "1.4.7",
            "next_version": "1.4.8",
            "source_sha": "abc1234",
            "pr_number": 42,
            "release_type": "patch",
            "source_branch": "master",
            "release_actor": "github-actions[bot]",
        }
        resp = client.post("/api/releases/winfotest2.0/claim-version", json=payload, headers=admin_auth_header())
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["status"] == "claimed"
        assert data["version"] == "1.4.8"

    # 2. Concurrency Conflict (409)
    with patch("app.database.claim_next_version") as mock_claim:
        mock_claim.return_value = (
            False,
            "1.4.8",
            {
                "error": "version_conflict",
                "message": "Version conflict: expected 1.4.7 but current version is 1.4.8",
                "authoritative_current_version": "1.4.8",
            },
        )
        resp = client.post("/api/releases/winfotest2.0/claim-version", json=payload, headers=admin_auth_header())
        assert resp.status_code == 409
        err_data = resp.get_json()
        assert err_data["error"] == "version_conflict"
        assert err_data["authoritative_current_version"] == "1.4.8"


def test_api_release_callback_success(client):
    """POST /api/releases/<app>/callback records deployment completion and triggers timeline update."""
    with patch("app.database.record_release_deployment") as mock_rec, \
         patch("app.database.get_release_application") as mock_get_app:
        mock_rec.return_value = {
            "id": 1,
            "app_name": "winfotest2.0",
            "version": "1.4.8",
            "environment": "DEV",
            "status": "success",
            "deployed_at": "2026-09-09T12:00:00Z"
        }
        mock_get_app.return_value = {"app_name": "winfotest2.0", "is_active": True}

        payload = {
            "version": "1.4.8",
            "environment": "DEV",
            "deployment_status": "success",
            "commit_sha": "abcdef123456",
            "image": "ghcr.io/winfosolutions/winfotest-backend:1.4.8",
            "image_digest": "sha256:4f53cda18c2b...mock",
            "workflow_run_id": "12345678",
            "action": "release",
            "actor": "github-actions[bot]",
        }
        resp = client.post("/api/releases/winfotest2.0/callback", json=payload, headers=admin_auth_header())
        assert resp.status_code == 201
        data = resp.get_json()
        assert data["status"] == "recorded"
        assert data["release"]["version"] == "1.4.8"


def test_api_release_history(client):
    """GET /api/releases/<app>/history returns past release events."""
    with patch("app.database.list_release_history") as mock_list:
        mock_list.return_value = [
            {
                "id": 1,
                "app_name": "winfotest2.0",
                "version": "1.4.8",
                "environment": "DEV",
                "status": "success",
                "image": "ghcr.io/winfosolutions/winfotest-backend:1.4.8",
                "image_digest": "sha256:abcdef",
                "deployed_at": "2026-09-09T10:00:00Z",
            }
        ]
        resp = client.get("/api/releases/winfotest2.0/history", headers=admin_auth_header())
        assert resp.status_code == 200
        data = resp.get_json()
        assert len(data["history"]) == 1
        assert data["history"][0]["version"] == "1.4.8"


def test_api_release_dispatch_workflow(client):
    """POST /api/releases/<app>/dispatch triggers GitHub workflow_dispatch."""
    with patch("app.database.get_release_application") as mock_get_app, \
         patch("app.database.audit") as mock_audit, \
         patch("requests.post") as mock_post:
        
        mock_get_app.return_value = {
            "app_name": "winfotest2.0",
            "source_repo": "winfosolutions/winfotest2.0",
            "deploy_repo": "winfosolutions/winfotest-deploy",
            "is_active": True,
        }

        mock_resp = mock_post.return_value
        mock_resp.status_code = 204
        mock_resp.text = ""

        payload = {
            "action_type": "promote",
            "environment": "DEV",
            "target_environment": "TST",
            "service": "all",
            "version": "1.4.8",
        }
        resp = client.post("/api/releases/winfotest2.0/dispatch", json=payload, headers=admin_auth_header())
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["status"] == "dispatched"
        assert data["inputs"]["action_type"] == "promote"
        assert data["inputs"]["target_environment"] == "TST"




