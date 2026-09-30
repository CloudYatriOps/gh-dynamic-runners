import pytest
from flask import Flask

import app.database as db
from app.api import bp
from app.platform_config import ConfigError

EXISTING_APP = {
    "app_name": "svc", "source_repo": "acme/svc", "environments": ["DEV", "PRD"],
    "environment_customers": {"DEV": ["tenant-a"]}, "deploy_workflow": "deploy.yaml", "deploy_ref": "main",
    "deploy_inputs": {"env": "{target}", "ver": "{version_tag}", "run": "{deployment_id}", "cust": "{customer}"},
}
SOURCE_APP = {
    "app_name": "builder", "source_repo": "acme/builder", "environments": ["DEV", "TST"],
    "environment_customers": {"DEV": ["dev2"]}, "deploy_workflow": "build-and-deploy.yaml", "deploy_ref": "release-branch",
    "deploy_inputs": {"deploy_env": "{target}", "source_ref": "{source_ref}", "service": "{service}", "change_type": "{change_type}"},
}
DUAL_APP = {
    "app_name": "dual", "source_repo": "acme/dual", "environments": ["DEV", "TST"],
    "environment_customers": {"DEV": ["dev2"]}, "deploy_workflow": "release.yaml", "deploy_ref": "Dev2_Master",
    "deploy_inputs": {"deploy_env": "{target}", "version": "{version}", "deployment_id": "{deployment_id}", "source_ref": "{source_ref}", "service": "{service}", "change_type": "{change_type}"},
}
UNCONFIGURED_APP = {"app_name": "bare", "source_repo": "acme/bare", "environments": ["DEV"], "environment_customers": {}, "deploy_workflow": "", "deploy_ref": "", "deploy_inputs": {}}
VERSIONS = {
    ("svc", "1.6.0"): {"version": "1.6.0", "commit_sha": "abc1234", "image": "", "image_digest": "", "artifacts": [{"service": "frontend", "image": "r/f:1.6.0", "image_digest": "sha256:aa"}]},
    ("svc", "1.5.0"): {"version": "1.5.0", "commit_sha": "def5678", "image": "", "image_digest": "", "artifacts": []},
    ("dual", "3.1.0"): {"version": "3.1.0", "commit_sha": "c310c31", "image": "", "image_digest": "", "artifacts": [
        {"service": "frontend", "image": "r/dev2/frontend:v3.1.0", "image_digest": "sha256:" + "1" * 64},
        {"service": "admin", "image": "r/dev2/admin:v3.1.0", "image_digest": "sha256:" + "2" * 64}]},
    ("dual", "3.0.0"): {"version": "3.0.0", "commit_sha": "c300c30", "image": "", "image_digest": "", "artifacts": [
        {"service": "scheduler-service", "image": "r/dev2/scheduler-service:v3.0.0", "image_digest": "sha256:" + "3" * 64}]},
    ("builder", "2.0.0"): {"version": "2.0.0", "commit_sha": "0011223", "image": "r/b:2.0.0", "image_digest": "sha256:bb", "artifacts": []},
}


class Fake:
    def __init__(self):
        self.apps = {a["app_name"]: a for a in (EXISTING_APP, SOURCE_APP, DUAL_APP, UNCONFIGURED_APP)}
        self.deployments = {}
        self.dispatches = []
        self.dispatch_response = (204, {})
        self.token = "ghs_test"


@pytest.fixture
def env(monkeypatch):
    fake = Fake()
    role = {"is_admin": True}
    app = Flask(__name__)
    app.register_blueprint(bp)
    monkeypatch.setattr("app.api.get_authenticated_user", lambda: {"username": "op", "role": "admin", "is_admin": role["is_admin"], "can_read": True, "can_audit": True})
    monkeypatch.setattr(db, "available", lambda: True)
    monkeypatch.setattr(db, "audit", lambda *a, **k: None)
    monkeypatch.setattr(db, "get_release_application", lambda name: fake.apps.get(name))
    monkeypatch.setattr(db, "list_release_applications", lambda active_only=False: list(fake.apps.values()))
    monkeypatch.setattr(db, "get_version_by_name", lambda name, v: VERSIONS.get((name, v.lstrip("v"))))
    monkeypatch.setattr(db, "get_current_release_version", lambda name: VERSIONS.get((name, "1.6.0")) if name == "svc" else None)

    def forbidden(*args, **kwargs):
        raise AssertionError("a deploy path allocated or registered a SemVer")

    monkeypatch.setattr(db, "register_release_version", forbidden)
    monkeypatch.setattr(db, "record_release_artifact", forbidden)

    def create(app_name, version, environment, commit_sha, initiated_by, action_type="deploy", customer=None, image="", image_digest="", steps=None, **kw):
        dep_id = f"dep-{len(fake.deployments) + 1}"
        fake.deployments[dep_id] = {
            "deployment_id": dep_id, "app_name": app_name, "version": version, "environment": environment, "customer": customer,
            "status": "running", "current_step": "Preparing release", "action_type": action_type, "commit_sha": commit_sha,
            "steps": steps or [], "logs": "", "error_message": None,
        }
        return dict(fake.deployments[dep_id])

    def update(deployment_id, current_step, status, step_name=None, step_status=None, log_append="", error_message=None):
        dep = fake.deployments[deployment_id]
        for st in dep["steps"]:
            if step_name and st["name"] == step_name:
                st["status"] = step_status or "completed"
        dep.update(current_step=current_step, status=status, logs=dep["logs"] + log_append + "\n")
        if error_message:
            dep["error_message"] = error_message
        return dict(dep)

    def set_version(dep_id, version):
        if not fake.deployments[dep_id]["version"]:
            fake.deployments[dep_id]["version"] = version

    monkeypatch.setattr(db, "set_deployment_version", set_version)
    monkeypatch.setattr(db, "create_release_deployment", create)
    monkeypatch.setattr(db, "update_deployment_step", update)
    monkeypatch.setattr(db, "get_deployment", lambda dep_id: dict(fake.deployments[dep_id]) if dep_id in fake.deployments else None)

    def token():
        if fake.token == "raise":
            raise ConfigError("GITHUB_APP_ID and GITHUB_APP_INSTALLATION_ID must be set")
        return fake.token

    monkeypatch.setattr("app.api.github_client.api_token", token)

    class Resp:
        def __init__(self, status, payload):
            self.status_code, self._payload = status, payload

        def json(self):
            return self._payload

    def post(url, **kwargs):
        fake.dispatches.append((url, kwargs.get("json"), kwargs.get("headers")))
        return Resp(*fake.dispatch_response)

    monkeypatch.setattr("app.api.requests.post", post)
    fake.client = app.test_client()
    fake.role = role
    return fake


def only(fake):
    assert len(fake.deployments) == 1
    return next(iter(fake.deployments.values()))


def test_deploy_dispatches_the_configured_workflow_with_the_registered_version(env):
    res = env.client.post("/api/releases/svc/deploy", json={"version": "1.6.0", "environment": "dev", "customer": "tenant-a"})
    assert res.status_code == 202
    url, body, headers = env.dispatches[-1]
    assert url == "https://api.github.com/repos/acme/svc/actions/workflows/deploy.yaml/dispatches"
    assert body == {"ref": "main", "inputs": {"env": "tenant-a", "ver": "v1.6.0", "run": "dep-1", "cust": "tenant-a"}}
    dep = only(env)
    assert dep["status"] == "dispatched" and dep["action_type"] == "deploy" and dep["version"] == "1.6.0"
    assert dep["steps"][1]["status"] == "completed"
    assert headers["Authorization"] == "Bearer ghs_test"
    assert "ghs_test" not in str(res.get_json())


def test_deploy_without_an_overlay_targets_the_environment_and_omits_empty_inputs(env):
    env.client.post("/api/releases/svc/deploy", json={"version": "1.6.0", "environment": "PRD"})
    assert env.dispatches[-1][1]["inputs"] == {"env": "prd", "ver": "v1.6.0", "run": "dep-1"}


def test_promote_and_rollback_dispatch_an_existing_registered_version_with_their_own_action(env):
    assert env.client.post("/api/releases/svc/promote", json={"version": "1.6.0", "to_environment": "PRD"}).status_code == 202
    assert env.client.post("/api/releases/svc/rollback", json={"environment": "DEV", "target_version": "1.6.0"}).status_code == 202
    assert [d["action_type"] for d in env.deployments.values()] == ["promote", "rollback"]
    promote_inputs, rollback_inputs = env.dispatches[0][1]["inputs"], env.dispatches[1][1]["inputs"]
    assert promote_inputs["env"] == "prd" and rollback_inputs["env"] == "dev"
    assert promote_inputs["ver"] == rollback_inputs["ver"] == "v1.6.0"
    assert all(d["status"] == "dispatched" for d in env.deployments.values())


def test_source_building_workflow_cannot_deploy_promote_or_rollback_an_existing_version(env):
    for path, body in (("deploy", {"version": "2.0.0", "environment": "DEV"}),
                       ("promote", {"version": "2.0.0", "to_environment": "TST"}),
                       ("rollback", {"environment": "DEV", "target_version": "2.0.0"})):
        res = env.client.post(f"/api/releases/builder/{path}", json=body)
        assert res.status_code == 409, path
        data = res.get_json()
        assert data["error"] == "existing_version_not_supported" and data["initiated"] is False
        assert "builds and registers a new release from source" in data["detail"] and "v2.0.0" in data["detail"]
        assert data["deployment"]["status"] == "failed"
    assert env.dispatches == []
    assert len(env.deployments) == 3


def test_release_from_source_sends_only_the_inputs_it_was_given_and_assigns_no_version(env):
    res = env.client.post("/api/releases/builder/release", json={"environment": "DEV", "customer": "dev2", "source_ref": "feature/x", "change_type": "minor"})
    assert res.status_code == 202
    url, body, _ = env.dispatches[-1]
    assert url.endswith("/repos/acme/builder/actions/workflows/build-and-deploy.yaml/dispatches")
    assert body == {"ref": "release-branch", "inputs": {"deploy_env": "dev2", "source_ref": "feature/x", "change_type": "MINOR"}}
    dep = only(env)
    assert dep["action_type"] == "release" and dep["version"] == "" and dep["status"] == "dispatched"
    assert "registers a new version" in dep["steps"][1]["name"]


def test_release_from_source_input_validation_and_mode_guard(env):
    assert env.client.post("/api/releases/builder/release", json={"environment": "DEV", "change_type": "HUGE"}).status_code == 400
    assert env.client.post("/api/releases/builder/release", json={"environment": "DEV", "source_ref": "a b"}).status_code == 400
    existing = env.client.post("/api/releases/svc/release", json={"environment": "DEV"})
    assert existing.status_code == 409 and "Use Deploy with a registered version" in existing.get_json()["detail"]
    assert env.dispatches == []


def test_unconfigured_application_fails_visibly_and_persists_the_failure(env):
    res = env.client.post("/api/releases/bare/release", json={"environment": "DEV"})
    assert res.status_code == 409
    assert res.get_json()["error"] == "deploy_not_available"
    dep = only(env)
    assert dep["status"] == "failed" and "No deploy workflow is configured" in dep["error_message"]
    assert env.dispatches == []


def test_github_rejection_reason_is_returned_and_persisted(env):
    env.dispatch_response = (422, {"message": "Unexpected inputs provided: [\"ver\"]"})
    res = env.client.post("/api/releases/svc/deploy", json={"version": "1.6.0", "environment": "DEV"})
    assert res.status_code == 502
    data = res.get_json()
    assert data["initiated"] is False and "HTTP 422" in data["detail"] and "Unexpected inputs provided" in data["detail"]
    dep = only(env)
    assert dep["status"] == "failed" and dep["error_message"] == data["detail"]
    env.dispatch_response = (404, {"message": "Not Found"})
    res = env.client.post("/api/releases/svc/deploy", json={"version": "1.6.0", "environment": "DEV"})
    assert res.status_code == 502 and "deploy.yaml on main in acme/svc (HTTP 404): Not Found" in res.get_json()["detail"]


@pytest.mark.parametrize("token", [None, "raise"])
def test_missing_github_credentials_fail_and_are_persisted(env, token):
    env.token = token
    res = env.client.post("/api/releases/svc/deploy", json={"version": "1.6.0", "environment": "DEV"})
    assert res.status_code == 502 and res.get_json()["deployment"]["status"] == "failed"
    assert env.dispatches == []


def test_request_validation_happens_before_any_deployment_is_recorded(env):
    assert env.client.post("/api/releases/svc/deploy", json={"version": "1.6.0", "environment": "UAT"}).status_code == 400
    assert env.client.post("/api/releases/svc/deploy", json={"version": "1.6.0", "environment": "DEV", "customer": "a b"}).status_code == 400
    assert env.client.post("/api/releases/svc/deploy", json={"version": "9.9.9", "environment": "DEV"}).status_code == 404
    assert env.client.post("/api/releases/ghost/deploy", json={"version": "1.0.0", "environment": "DEV"}).status_code == 404
    assert env.client.post("/api/releases/svc/deploy", json={"version": "1.6.0"}).status_code == 400
    assert env.deployments == {} and env.dispatches == []


def test_version_without_linked_artifacts_is_not_deployed(env):
    res = env.client.post("/api/releases/svc/deploy", json={"version": "1.5.0", "environment": "DEV"})
    assert res.status_code == 409 and "no linked build artifacts" in res.get_json()["detail"]
    assert env.dispatches == [] and only(env)["status"] == "failed"


def test_only_a_workflow_callback_moves_a_dispatched_deployment_and_finished_is_final(env):
    env.client.post("/api/releases/svc/deploy", json={"version": "1.6.0", "environment": "DEV"})
    assert env.client.get("/api/releases/deployments/dep-1").get_json()["deployment"]["status"] == "dispatched"
    assert env.client.get("/api/releases/deployments/dep-1").get_json()["deployment"]["status"] == "dispatched"
    assert env.client.post("/api/releases/deployments/dep-1/callback", json={"status": "success"}).status_code == 400
    assert env.client.post("/api/releases/deployments/dep-1/callback", json={"status": "running", "current_step": "Updating manifests"}).get_json()["deployment"]["status"] == "running"
    done = env.client.post("/api/releases/deployments/dep-1/callback", json={"status": "completed", "log_append": "synced"})
    assert done.status_code == 200 and done.get_json()["deployment"]["status"] == "completed"
    again = env.client.post("/api/releases/deployments/dep-1/callback", json={"status": "failed"})
    assert again.status_code == 409 and only(env)["status"] == "completed"


@pytest.mark.parametrize("method,path,body", [
    ("post", "/api/releases/svc/versions/register", {"change_type": "PATCH", "commit_sha": "abc"}),
    ("post", "/api/releases/svc/versions/1.6.0/artifacts", {"service": "x", "image": "i", "image_digest": "d"}),
    ("post", "/api/releases/svc/deploy", {"version": "1.6.0", "environment": "DEV"}),
    ("post", "/api/releases/svc/promote", {"version": "1.6.0", "to_environment": "PRD"}),
    ("post", "/api/releases/svc/rollback", {"environment": "DEV", "target_version": "1.6.0"}),
    ("post", "/api/releases/svc/release", {"environment": "DEV"}),
    ("post", "/api/releases/deployments/dep-1/callback", {"status": "completed"}),
])
def test_read_only_users_cannot_change_releases(env, method, path, body):
    env.role["is_admin"] = False
    res = getattr(env.client, method)(path, json=body)
    assert res.status_code == 403
    assert env.dispatches == [] and env.deployments == {}


def test_adding_an_overlay_never_invents_tenants_and_is_validated(env, monkeypatch):
    saved = {}
    monkeypatch.setattr(db, "set_environment_customers", lambda name, custs: saved.update({name: custs}))
    ok = env.client.post("/api/release-applications/bare/customers", json={"environment": "DEV", "customer": "Tenant-Z"})
    assert ok.status_code == 200 and saved == {"bare": {"DEV": ["tenant-z"]}}
    assert env.client.post("/api/release-applications/bare/customers", json={"environment": "PRD", "customer": "x"}).status_code == 400
    assert env.client.post("/api/release-applications/bare/customers", json={"environment": "DEV", "customer": "a b"}).status_code == 400


def test_payloads_carry_the_deploy_mode_the_ui_switches_on(env, monkeypatch):
    class Provider:
        def get_overview(self):
            return {"applications": [{"application": "svc"}, {"application": "builder"}, {"application": "bare"}, {"application": "unregistered"}], "stages": [], "configured": True, "last_updated": ""}

        def get_application_detail(self, name):
            return {"application": name}

    monkeypatch.setattr("app.api.release_management.get_provider", lambda: Provider())
    expected = {"svc": "existing_version", "builder": "source_release", "bare": "unconfigured", "unregistered": "unconfigured"}
    for path in ("/api/releases/overview", "/api/releases/matrix"):
        apps = env.client.get(path).get_json()["applications"]
        assert {a["application"]: a["deploy_mode"] for a in apps} == expected, path
    assert env.client.get("/api/releases/builder").get_json()["deploy_mode"] == "source_release"
    listed = env.client.get("/api/release-applications").get_json()["applications"]
    assert {a["app_name"]: a["deploy_mode"] for a in listed} == {"svc": "existing_version", "builder": "source_release", "dual": "both", "bare": "unconfigured"}
    assert env.client.get("/api/release-applications/svc").get_json()["deploy_mode"] == "existing_version"


def test_refusals_carry_a_detail_the_ui_can_show_and_the_deployment_to_inspect(env):
    for path, body in (("/api/releases/builder/deploy", {"version": "2.0.0", "environment": "DEV"}), ("/api/releases/bare/release", {"environment": "DEV"}), ("/api/releases/svc/deploy", {"version": "9.9.9", "environment": "DEV"})):
        data = env.client.post(path, json=body).get_json()
        assert data["detail"] and data["error"]
    refused = env.client.post("/api/releases/builder/deploy", json={"version": "2.0.0", "environment": "DEV"}).get_json()
    assert refused["deployment"]["deployment_id"] and refused["deployment"]["error_message"] == refused["detail"]


def test_discovery_reports_nothing_found_instead_of_inventing_environments_and_is_admin_only(env, monkeypatch):
    class Provider:
        _k8s = None

    monkeypatch.setattr("app.api.release_management.get_provider", lambda: Provider())
    found = env.client.post("/api/release-applications/discover", json={"source_repo": "acme/svc", "deploy_repo": "acme/svc-deploy"})
    assert found.status_code == 200
    assert found.get_json()["discovered_environments"] == []
    env.role["is_admin"] = False
    assert env.client.post("/api/release-applications/discover", json={"source_repo": "acme/svc", "deploy_repo": "acme/svc-deploy"}).status_code == 403


def test_dual_workflow_deploys_the_registered_version_and_sends_no_source_inputs(env):
    res = env.client.post("/api/releases/dual/deploy", json={"version": "v3.1.0", "environment": "dev", "customer": "dev2"})
    assert res.status_code == 202 and res.get_json()["deploy_mode"] == "both"
    url, body, _ = env.dispatches[-1]
    assert url.endswith("/repos/acme/dual/actions/workflows/release.yaml/dispatches")
    assert body == {"ref": "Dev2_Master", "inputs": {"deploy_env": "dev2", "version": "3.1.0", "deployment_id": "dep-1"}}
    dep = only(env)
    assert dep["version"] == "3.1.0" and dep["commit_sha"] == "c310c31" and dep["action_type"] == "deploy"


def test_dual_workflow_releases_from_source_without_a_version(env):
    res = env.client.post("/api/releases/dual/release", json={"environment": "TST", "source_ref": "feature/x", "service": "frontend", "change_type": "patch"})
    assert res.status_code == 202
    assert env.dispatches[-1][1] == {"ref": "Dev2_Master", "inputs": {"deploy_env": "tst", "deployment_id": "dep-1", "source_ref": "feature/x", "service": "frontend", "change_type": "PATCH"}}
    assert "version" not in env.dispatches[-1][1]["inputs"]
    dep = only(env)
    assert dep["action_type"] == "release" and dep["version"] == "" and dep["status"] == "dispatched"


def test_promote_and_rollback_send_exactly_the_requested_version_to_the_requested_target(env):
    assert env.client.post("/api/releases/dual/promote", json={"version": "3.1.0", "to_environment": "TST"}).status_code == 202
    assert env.client.post("/api/releases/dual/rollback", json={"environment": "DEV", "target_version": "3.0.0"}).status_code == 202
    promote, rollback = env.dispatches[0][1]["inputs"], env.dispatches[1][1]["inputs"]
    assert promote == {"deploy_env": "tst", "version": "3.1.0", "deployment_id": "dep-1"}
    assert rollback == {"deploy_env": "dev", "version": "3.0.0", "deployment_id": "dep-2"}
    assert [d["version"] for d in env.deployments.values()] == ["3.1.0", "3.0.0"]
    assert [d["action_type"] for d in env.deployments.values()] == ["promote", "rollback"]


def test_a_deploy_never_allocates_or_relinks_a_version_and_unregistered_versions_fail(env):
    assert env.client.post("/api/releases/dual/deploy", json={"version": "3.1.0", "environment": "DEV"}).status_code == 202
    assert env.client.post("/api/releases/dual/release", json={"environment": "DEV"}).status_code == 202
    assert env.client.post("/api/releases/dual/deploy", json={"version": "3.9.9", "environment": "DEV"}).status_code == 404
    assert env.client.post("/api/releases/dual/rollback", json={"environment": "DEV", "target_version": "0.0.1"}).status_code == 404
    assert len(env.dispatches) == 2


def test_the_registered_version_endpoint_returns_that_versions_own_artifacts_only(env):
    res = env.client.get("/api/releases/dual/versions/v3.0.0")
    assert res.status_code == 200
    release = res.get_json()["release"]
    assert release["version"] == "3.0.0" and [a["service"] for a in release["artifacts"]] == ["scheduler-service"]
    other = env.client.get("/api/releases/dual/versions/3.1.0").get_json()["release"]
    assert sorted(a["service"] for a in other["artifacts"]) == ["admin", "frontend"]
    missing = env.client.get("/api/releases/dual/versions/9.9.9")
    assert missing.status_code == 404 and missing.get_json()["error"] == "version_not_registered"
    env.role["is_admin"] = False
    assert env.client.get("/api/releases/dual/versions/3.1.0").status_code == 200


def test_the_version_a_source_release_allocated_is_recorded_once_and_must_be_registered(env):
    env.client.post("/api/releases/dual/release", json={"environment": "DEV"})
    bad = env.client.post("/api/releases/deployments/dep-1/callback", json={"status": "running", "version": "9.9.9"})
    assert bad.status_code == 200 and only(env)["version"] == "" and "not registered" in only(env)["logs"]
    lost = env.client.post("/api/releases/deployments/dep-1/callback", json={"status": "failed", "version": "9.9.9", "error_message": "build failed"})
    assert lost.status_code == 200 and only(env)["status"] == "failed" and only(env)["error_message"] == "build failed"
    env.client.post("/api/releases/dual/release", json={"environment": "DEV"})
    ok_id = "dep-2"
    ok = env.client.post(f"/api/releases/deployments/{ok_id}/callback", json={"status": "running", "version": "v3.1.0"})
    assert ok.status_code == 200 and env.deployments[ok_id]["version"] == "3.1.0"
    env.client.post(f"/api/releases/deployments/{ok_id}/callback", json={"status": "completed", "version": "3.0.0"})
    assert env.deployments[ok_id]["version"] == "3.1.0"


def test_current_version_endpoint_never_invents_a_base_version(env):
    data = env.client.get("/api/releases/bare/versions/current").get_json()
    assert data["current_version"] is None and data["current_release"] is None
    assert data["next_versions"] == {"patch": "0.0.1", "minor": "0.1.0", "major": "1.0.0"}
    known = env.client.get("/api/releases/svc/versions/current").get_json()
    assert known["current_version"] == "1.6.0"


def _migration(number):
    return next(m for m in db.MIGRATIONS if m[0] == number)


def test_migrations_18_to_20_keep_history_and_only_make_the_required_transitions():
    numbers = [m[0] for m in db.MIGRATIONS]
    assert numbers == sorted(set(numbers)) and numbers[-3:] == [18, 19, 20]
    m18, m19, m20 = _migration(18)[2], _migration(19)[2], _migration(20)[2]
    assert '"version"' not in m18 and "{deployment_id}" not in m18
    assert m19.count("UPDATE") == 1 and "SET deploy_inputs =" in m19 and "SET deploy_workflow" not in m19 and "k8s_namespace" not in m19 and "environments" not in m19
    old_mapping = '{"deploy_env": "{target}", "source_ref": "{source_ref}", "service": "{service}", "change_type": "{change_type}"}'
    assert f"AND deploy_inputs = '{old_mapping}'::jsonb" in m19 and "app_name = 'winfotest2.0'" in m19
    assert "DROP" not in m20.upper() and "ADD COLUMN IF NOT EXISTS source_ref TEXT NOT NULL DEFAULT ''" in m20


def test_register_passes_the_source_ref_and_rejects_an_unsafe_one(env, monkeypatch):
    seen = {}

    def fake_register(**kwargs):
        seen.update(kwargs)
        return {"version": "1.7.0", **{k: kwargs[k] for k in ("source_ref",)}}

    monkeypatch.setattr(db, "register_release_version", fake_register)
    ok = env.client.post("/api/releases/svc/versions/register", json={"change_type": "MINOR", "commit_sha": "abc", "source_ref": "Dev2_Master"})
    assert ok.status_code == 201 and seen["source_ref"] == "Dev2_Master" and seen["explicit_version"] is None
    assert env.client.post("/api/releases/svc/versions/register", json={"change_type": "MINOR", "source_ref": "a b;rm"}).status_code == 400
    seen.clear()
    assert env.client.post("/api/releases/svc/versions/register", json={"change_type": "PATCH"}).status_code == 201 and seen["source_ref"] == ""


def test_the_registered_version_endpoint_exposes_source_ref_for_the_workflow_guard(env, monkeypatch):
    monkeypatch.setitem(VERSIONS, ("svc", "1.7.0"), {"version": "1.7.0", "source_ref": "multi-tenants", "artifacts": []})
    assert env.client.get("/api/releases/svc/versions/1.7.0").get_json()["release"]["source_ref"] == "multi-tenants"


def test_editing_a_stored_credential_without_new_content_keeps_the_stored_secret(env, monkeypatch):
    calls = []
    monkeypatch.setattr(db, "get_credential_config", lambda name: {"name": name, "source": "/home/runner/.credentials/k", "has_content": True})
    monkeypatch.setattr(db, "upsert_credential_config", lambda **kw: calls.append(kw))
    ok = env.client.put("/api/credentials", json={"name": "k", "target": "/home/runner/.k", "mode": "rw", "env": {}})
    assert ok.status_code == 200 and calls[-1]["keep_content"] is True and calls[-1]["content"] is None
    assert ok.get_json()["has_content"] is True
    env.client.put("/api/credentials", json={"name": "k", "target": "/t", "content": "new-secret", "file_name": "k.txt"})
    assert calls[-1]["keep_content"] is False and calls[-1]["content"] == "new-secret"
    env.client.put("/api/credentials", json={"name": "k", "target": "/t", "source": "/home/runner/.k"})
    assert calls[-1]["keep_content"] is False
    env.client.put("/api/credentials", json={"name": "k", "target": "/t", "clear_content": True, "source": "/home/runner/.k"})
    assert calls[-1]["keep_content"] is False


def test_recent_deployments_endpoint_lists_across_applications_and_is_read_only_accessible(env, monkeypatch):
    seen = {}

    def fake_list(app_name=None, limit=50):
        seen.update(app_name=app_name, limit=limit)
        return [{"deployment_id": "dep-9", "app_name": "svc", "status": "failed"}]

    monkeypatch.setattr(db, "list_deployments", fake_list)
    env.role["is_admin"] = False
    res = env.client.get("/api/releases/deployments?limit=500")
    assert res.status_code == 200 and res.get_json()["deployments"][0]["deployment_id"] == "dep-9"
    assert seen == {"app_name": None, "limit": 100}
    assert env.client.get("/api/releases/deployments/dep-1").status_code == 404


def test_provider_reports_no_version_instead_of_inventing_one(monkeypatch):
    import inspect
    from app import release_management

    assert '"1.0.0"' not in inspect.getsource(release_management.KubernetesReleaseProvider)
