import io
import tarfile

import pytest
from flask import Flask

import app.api as api
import app.database as db
import app.mailer as mailer
import app.runners as rn


@pytest.fixture
def client(monkeypatch):
    flask_app = Flask(__name__)
    flask_app.register_blueprint(api.bp)
    monkeypatch.setattr(db, "audit", lambda *a, **k: None)
    test_client = flask_app.test_client()
    test_client.environ_base["HTTP_X_REQUESTED_WITH"] = "gh-dynamic-runners"
    return test_client


def as_user(monkeypatch, **overrides):
    user = {"username": "op", "role": "admin", "is_admin": True, "can_audit": True, "can_read": True, "auth_type": "session", "token": "tok"}
    user.update(overrides)
    monkeypatch.setattr(api, "get_authenticated_user", lambda: user)


def start(monkeypatch, tmp_path, profile, credentials=()):
    captured = {}

    class Container:
        id = "cid"
        name = "runner"

        def put_archive(self, path, data):
            captured["archive"] = (path, data)

        def start(self):
            captured["started"] = True

    class Containers:
        def list(self, **kwargs):
            return []

        def create(self, **kwargs):
            captured.update(kwargs)
            return Container()

    class Client:
        containers = Containers()
        images = type("Images", (), {"get": lambda self, name: None})()

    socket = tmp_path / "docker.sock"
    socket.write_text("")
    row = {"name": "p", "runner_group": "grp", "runner_tags": ["cap"], "image": "img:1", "cpu_limit": 1.0, "memory_limit": "2g",
           "pids_limit": 512, "required_credentials": [], "optional_credentials": [], "env": {}, "is_active": True}
    row.update(profile)
    monkeypatch.setattr(db, "available", lambda: True)
    monkeypatch.setattr(db, "list_credential_configs", lambda: list(credentials))
    monkeypatch.setattr(db, "get_credential_config", lambda name, include_secret=False: {"content": "s3cret"})
    monkeypatch.setattr(db, "list_runner_profiles", lambda: [row])
    monkeypatch.setattr(db, "get_capacity_overrides", lambda: {})
    monkeypatch.setattr(db, "record_execution", lambda **kwargs: None)
    monkeypatch.setattr(db, "update_execution", lambda *a, **k: None)
    monkeypatch.setattr(rn, "DOCKER_SOCKETS", (str(socket),))
    monkeypatch.setattr(rn, "api_token", lambda: "ghs_app_token")
    monkeypatch.setattr(rn, "managed_containers", lambda: [])
    monkeypatch.setattr(rn, "known_runner_groups", lambda: {"grp": {"id": 4, "default": False}})
    monkeypatch.setattr(rn, "generate_jit_config", lambda name, gid, labels: {"encoded_jit_config": "jit"})
    monkeypatch.setattr(rn, "client_", lambda: Client())
    result = rn.start_runner({"id": 1, "run_id": 2, "name": "job", "labels": ["self-hosted", "cap"]}, delivery="d", repository="o/r")
    assert result.get("started") is True and captured["started"] is True
    return captured


def test_a_runner_gets_no_host_docker_no_app_token_and_only_its_profile_credentials(monkeypatch, tmp_path):
    host_dir = tmp_path / "kube"
    host_dir.mkdir()
    unlisted = {"name": "unlisted", "source": str(host_dir), "target": "/home/runner/.kube", "mode": "ro", "env": {}, "is_active": True, "has_content": False}
    captured = start(monkeypatch, tmp_path, {}, [unlisted])
    assert captured["volumes"] == {} and captured["group_add"] is None
    assert set(captured["environment"]) == {"JIT_CONFIG", "EXECUTION_ID"}
    assert "archive" not in captured


def test_a_profile_that_opts_in_gets_host_docker_and_the_app_token(monkeypatch, tmp_path):
    captured = start(monkeypatch, tmp_path, {"docker_socket": True, "app_token": True})
    assert list(captured["volumes"].values()) == [
        {"bind": "/var/run/docker.sock", "mode": "rw"},
        {"bind": "/home/runner/actions-runner/_work", "mode": "rw"},
    ]
    assert captured["environment"]["RUNNER_HOST_WORK_DIR"].startswith("/var/lib/gha-runner-work/")
    assert captured["group_add"] and captured["environment"]["GH_TOKEN"] == "ghs_app_token"


def test_stored_credential_content_is_copied_into_the_runner_before_it_starts(monkeypatch, tmp_path):
    stored = {"name": "tok", "source": "/home/runner/.credentials/tok", "target": "/home/runner/.secrets/token", "mode": "ro", "env": {}, "is_active": True, "has_content": True}
    captured = start(monkeypatch, tmp_path, {"optional_credentials": ["tok"]}, [stored])
    path, data = captured["archive"]
    member = tarfile.open(fileobj=io.BytesIO(data)).getmembers()[0]
    assert path == "/" and member.name == "home/runner/.secrets/token" and member.uid == 10001 and member.mode == 0o400
    assert tarfile.open(fileobj=io.BytesIO(data)).extractfile(member).read() == b"s3cret"
    assert captured["volumes"] == {}


class StubContainer:
    def __init__(self, name, status="running", managed=True, age=10_000):
        import time
        self.name, self.status, self.removed = name, status, False
        self.labels = {rn.LABEL_CREATED: str(int(time.time()) - age)}
        if managed:
            self.labels[rn.LABEL_MANAGED] = "true"

    def reload(self):
        pass


def test_cleanup_never_removes_a_runner_that_is_executing_a_job(monkeypatch):
    busy, idle, exited = StubContainer("busy"), StubContainer("idle"), StubContainer("done", status="exited")
    removed = []
    monkeypatch.setattr(rn, "managed_containers", lambda all_items=False: [busy, idle, exited])
    monkeypatch.setattr(rn, "archive_and_remove", lambda container, reason: removed.append((container.name, reason)))
    monkeypatch.setattr(rn, "list_org_runners", lambda: [{"name": "busy", "busy": True}, {"name": "idle", "busy": False}])
    monkeypatch.setattr(rn, "settings", lambda: type("S", (), {"stale_seconds": 600})())
    rn.reap_once()
    assert removed == [("idle", "stale"), ("done", "exited")]
    assert [c.name for c in rn.idle_containers(60)] == ["idle", "done"]

    def unreachable():
        raise RuntimeError("github down")

    removed.clear()
    monkeypatch.setattr(rn, "list_org_runners", unreachable)
    rn.reap_once()
    assert removed == [("done", "exited")]


def test_terminate_refuses_a_container_this_platform_does_not_manage(monkeypatch):
    foreign = StubContainer("postgres", managed=False)
    monkeypatch.setattr(rn, "client_", lambda: type("C", (), {"containers": type("X", (), {"get": lambda self, i: foreign})()})())
    monkeypatch.setattr(rn, "archive_and_remove", lambda *a: pytest.fail("removed an unmanaged container"))
    assert rn.terminate_runner("postgres") is False


def test_a_session_whose_user_no_longer_exists_is_rejected_not_promoted(monkeypatch):
    deleted = []
    monkeypatch.setattr(api, "admin_token", lambda: "admin-token")
    monkeypatch.setattr(db, "get_session", lambda token: {"username": "bob"})
    monkeypatch.setattr(db, "get_user_by_username_or_email", lambda name: None)
    monkeypatch.setattr(db, "delete_session", deleted.append)
    flask_app = Flask(__name__)
    with flask_app.test_request_context(headers={"Cookie": "ui_session=session-token"}):
        assert api.get_authenticated_user() is None and deleted == ["session-token"]
    with flask_app.test_request_context(headers={"Authorization": "Bearer töken"}):
        assert api.get_authenticated_user() is None
    with flask_app.test_request_context(headers={"Authorization": "Bearer session-token"}):
        assert api.get_authenticated_user() is None


def test_a_user_who_must_change_password_can_do_nothing_else(client, monkeypatch):
    as_user(monkeypatch, force_reset=True)
    assert client.get("/api/status").get_json()["error"] == "password_change_required"
    assert client.post("/api/platform/provisioning/pause").status_code == 403
    monkeypatch.setattr(db, "get_user_by_username_or_email", lambda name: {"username": "op", "role": "admin", "password_hash": "h"})
    monkeypatch.setattr(db, "verify_password", lambda password, hashed: True)
    monkeypatch.setattr(db, "set_user_password", lambda *a, **k: True)
    monkeypatch.setattr(db, "delete_sessions_for_user", lambda *a, **k: 0)
    assert client.post("/api/auth/change-password", json={"current_password": "x", "new_password": "longenough"}).status_code == 200


def test_admin_reset_never_leaves_the_user_without_a_usable_credential(client, monkeypatch):
    as_user(monkeypatch)
    changed, revoked = [], []
    monkeypatch.setattr(db, "get_user_by_username_or_email", lambda name: {"username": "bob", "email": "bob@example.test", "role": "read"})
    monkeypatch.setattr(db, "set_user_password", lambda username, password, **kw: changed.append((username, password, kw)))
    monkeypatch.setattr(db, "delete_sessions_for_user", lambda username, **kw: revoked.append(username))
    monkeypatch.setattr(db, "create_password_reset_token", lambda username, ttl_seconds=3600: "reset-code")

    monkeypatch.setattr(mailer, "smtp_configured", lambda: False)
    res = client.post("/api/users/bob/reset-password", json={})
    assert res.status_code == 409 and res.get_json()["error"] == "delivery_unavailable" and changed == []

    monkeypatch.setattr(mailer, "smtp_configured", lambda: True)
    monkeypatch.setattr(mailer, "send_email", lambda to, subject, text: (False, "relay refused"))
    assert client.post("/api/users/bob/reset-password", json={}).status_code == 502 and changed == []

    sent = []
    monkeypatch.setattr(mailer, "send_email", lambda to, subject, text: (sent.append(text), (True, ""))[1])
    ok = client.post("/api/users/bob/reset-password", json={}).get_json()
    assert ok["delivery"] == "email" and "reset-code" in sent[0] and changed == [] and "reset-code" not in str(ok)

    assert client.post("/api/users/bob/reset-password", json={"temporary_password": "short"}).status_code == 400
    supplied = client.post("/api/users/bob/reset-password", json={"temporary_password": "a-long-temporary-pass"}).get_json()
    assert supplied["delivery"] == "admin_supplied" and "a-long-temporary-pass" not in str(supplied)
    assert changed == [("bob", "a-long-temporary-pass", {"force_reset": True, "expires_in_seconds": 3600})] and revoked == ["bob"]


def test_a_generated_password_is_never_returned_and_needs_a_delivery_route(client, monkeypatch):
    as_user(monkeypatch)
    created, deleted = [], []
    monkeypatch.setattr(db, "get_user_by_username_or_email", lambda name: None)
    monkeypatch.setattr(db, "upsert_user", lambda **kw: created.append(kw))
    monkeypatch.setattr(db, "delete_user", deleted.append)
    monkeypatch.setattr(mailer, "smtp_configured", lambda: False)
    body = {"username": "newbie", "email": "n@example.test", "role": "read"}
    assert client.post("/api/users", json=body).status_code == 409 and created == []
    ok = client.post("/api/users", json={**body, "password": "chosen-by-admin"})
    assert ok.status_code == 200 and "password" not in str(ok.get_json()) and created[0]["password"] == "chosen-by-admin"

    monkeypatch.setattr(mailer, "smtp_configured", lambda: True)
    monkeypatch.setattr(mailer, "send_email", lambda to, subject, text: (False, "relay refused"))
    assert client.post("/api/users", json=body).status_code == 502 and deleted == ["newbie"]


def test_the_last_active_administrator_cannot_be_disabled_or_demoted(client, monkeypatch):
    as_user(monkeypatch)
    users = [{"username": "root", "role": "admin", "is_active": True}, {"username": "old", "role": "admin", "is_active": False}]
    monkeypatch.setattr(db, "get_user_by_username_or_email", lambda name: users[0])
    monkeypatch.setattr(db, "list_users", lambda: users)
    monkeypatch.setattr(db, "update_user_profile", lambda **kw: pytest.fail("the last administrator was changed"))
    assert client.put("/api/users/root", json={"is_active": False}).get_json()["error"] == "last_administrator"
    assert client.put("/api/users/root", json={"role": "read"}).status_code == 409


def test_credential_sources_are_confined_to_home_directories(monkeypatch):
    monkeypatch.setenv("HOST_HOME", "/home/svc")
    ok = api.validate_credential_source_path
    assert ok("${HOST_HOME}/.kube") is None and ok("/home/other/.oci") is None
    for bad in ("/", "/etc", "/var/run/docker.sock", "/home/svc/docker.sock", "/root/.ssh", "/home"):
        assert ok(bad), bad
    assert api.validate_credential_target_path("/var/run/docker.sock") and api.validate_credential_target_path("/") and api.validate_credential_target_path("relative")
    assert api.validate_credential_target_path("/etc/ssl/custom.pem") is None


def test_a_pause_that_was_not_saved_is_not_reported_as_paused(client, monkeypatch):
    as_user(monkeypatch)

    def failing(paused, updated_by="admin"):
        raise RuntimeError("database down")

    monkeypatch.setattr(db, "set_provisioning_paused", failing)
    res = client.post("/api/platform/provisioning/pause")
    assert res.status_code == 503 and "NOT been paused" in res.get_json()["detail"]


def test_login_is_refused_while_throttled_and_the_password_is_never_checked(client, monkeypatch):
    checked = []
    monkeypatch.setattr(db, "login_retry_after", lambda identifier, ip: 42)
    monkeypatch.setattr(db, "verify_user_credentials", lambda *a: checked.append(a) or (True, {"username": "u", "role": "admin"}, None))
    response = client.post("/api/auth/login", json={"username": "u", "password": "right-password"}, headers={"X-Forwarded-For": "1.1.1.1, 9.9.9.9"})
    assert response.status_code == 429 and response.headers["Retry-After"] == "42" and not checked
    assert "right-password" not in response.get_data(as_text=True)


def test_failed_logins_are_recorded_against_the_proxy_reported_address_and_success_clears_them(client, monkeypatch):
    failures, cleared = [], []
    monkeypatch.setattr(db, "login_retry_after", lambda identifier, ip: 0)
    monkeypatch.setattr(db, "record_login_failure", lambda identifier, ip: failures.append((identifier, ip)))
    monkeypatch.setattr(db, "clear_login_failures", lambda identifier, ip: cleared.append((identifier, ip)))
    monkeypatch.setattr(db, "create_session", lambda *a, **k: {"session_token": "t", "username": "u"})
    monkeypatch.setattr(db, "verify_user_credentials", lambda i, p: (False, None, "invalid_credentials"))
    bad = client.post("/api/auth/login", json={"username": "u", "password": "nope"}, headers={"X-Forwarded-For": "1.1.1.1, 203.0.113.7"})
    assert bad.status_code == 401 and failures == [("u", "203.0.113.7")]
    monkeypatch.setattr(db, "verify_user_credentials", lambda i, p: (True, {"username": "u", "role": "admin"}, None))
    good = client.post("/api/auth/login", json={"username": "u", "password": "ok"}, headers={"X-Forwarded-For": "203.0.113.7"})
    assert good.status_code == 200 and cleared == [("u", "203.0.113.7")]


def test_open_first_admin_endpoint_is_permanently_disabled(client):
    assert client.get("/api/auth/bootstrap-status").get_json() == {"needs_bootstrap": False}
    response = client.post("/api/auth/bootstrap", json={"username": "attacker", "email": "a@b.c", "password": "x" * 20})
    assert response.status_code == 403 and response.get_json()["error"] == "bootstrap_disabled"


def test_credential_content_is_refused_with_503_when_encryption_is_unavailable(client, monkeypatch):
    as_user(monkeypatch)

    def refuse(**kwargs):
        raise api.secrets_store.SecretsError("APP_MASTER_KEY is not set")

    monkeypatch.setattr(db, "upsert_credential_config", refuse)
    monkeypatch.setattr(db, "get_credential_config", lambda name, include_secret=False: None)
    response = client.put("/api/credentials", json={"name": "aws", "target": "/home/runner/.aws/credentials", "content": "[default]\naws_access_key_id=A\n", "file_name": "credentials"})
    assert response.status_code == 503 and response.get_json()["error"] == "encryption_unavailable"


class FakeContainer:
    def __init__(self, registry, kwargs):
        self.registry, self.name, self.labels, self.status, self.id = registry, kwargs["name"], dict(kwargs["labels"]), "created", f"id-{len(registry.items)}"

    def put_archive(self, path, data):
        pass

    def start(self):
        self.status = "running"


class FakeRegistry:
    def __init__(self):
        import threading
        self.items, self.guard = [], threading.Lock()

    def list(self, all=False, filters=None):
        wanted = dict(item.split("=", 1) for item in (filters or {}).get("label", []))
        with self.guard:
            return [c for c in self.items if (all or c.status == "running") and all_labels(c, wanted)]

    def create(self, **kwargs):
        import time
        time.sleep(0.02)
        container = FakeContainer(self, kwargs)
        with self.guard:
            self.items.append(container)
        return container


def all_labels(container, wanted):
    return all(container.labels.get(key) == value for key, value in wanted.items())


def harness(monkeypatch, tmp_path):
    registry = FakeRegistry()
    records = []
    row = {"name": "p", "runner_group": "grp", "runner_tags": ["cap"], "image": "img:1", "cpu_limit": 1.0, "memory_limit": "2g",
           "pids_limit": 512, "required_credentials": [], "optional_credentials": [], "env": {}, "is_active": True}
    monkeypatch.setattr(db, "available", lambda: True)
    monkeypatch.setattr(db, "list_credential_configs", lambda: [])
    monkeypatch.setattr(db, "list_runner_profiles", lambda: [row])
    monkeypatch.setattr(db, "get_capacity_overrides", lambda: {})
    monkeypatch.setattr(db, "record_execution", lambda **kwargs: records.append(kwargs))
    monkeypatch.setattr(db, "update_execution", lambda *a, **k: None)
    monkeypatch.setattr(rn, "managed_containers", lambda all_items=False: [])
    monkeypatch.setattr(rn, "known_runner_groups", lambda: {"grp": {"id": 4, "default": False}})
    monkeypatch.setattr(rn, "generate_jit_config", lambda name, gid, labels: {"encoded_jit_config": "jit"})
    monkeypatch.setattr(rn, "client_", lambda: type("Client", (), {"containers": registry, "images": type("I", (), {"get": lambda self, n: None})()})())
    return registry, records


def test_simultaneous_events_for_one_job_create_exactly_one_runner(monkeypatch, tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    registry, records = harness(monkeypatch, tmp_path)
    job = {"id": 77, "run_id": 5, "name": "build", "labels": ["self-hosted", "cap"]}
    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(lambda _: rn.start_runner(job, delivery="", repository="o/r"), range(8)))
    assert [r.get("started") for r in results].count(True) == 1
    assert {r["reason"] for r in results if not r.get("started")} == {"already_provisioned"}
    assert len(registry.items) == 1 and len(records) == 1


def test_runners_for_different_jobs_get_distinct_names_even_within_one_second(monkeypatch, tmp_path):
    registry, records = harness(monkeypatch, tmp_path)
    for job_id in (1, 2):
        assert rn.start_runner({"id": job_id, "run_id": 5, "name": "m", "labels": ["cap"]}, delivery="", repository="o/r", metadata={"actor": "octocat"})["started"]
    names = [c.name for c in registry.items]
    assert len(set(names)) == 2 and all(len(n) <= 64 for n in names)


def test_a_finished_runner_for_a_job_does_not_block_its_reprovisioning_and_the_retry_count_is_carried(monkeypatch, tmp_path):
    registry, records = harness(monkeypatch, tmp_path)
    job = {"id": 9, "run_id": 5, "name": "b", "labels": ["cap"]}
    assert rn.start_runner(job, delivery="", repository="o/r", metadata={"retry_count": 0})["started"]
    registry.items[0].status = "exited"
    assert rn.start_runner(job, delivery="", repository="o/r", metadata={"retry_count": 1})["started"]
    assert [r["retry_count"] for r in records] == [0, 1]


class RunnerStub(StubContainer):
    def __init__(self, name, exit_code, status="exited", log=b""):
        super().__init__(name, status=status)
        self.attrs = {"State": {"ExitCode": exit_code}}
        self.labels[rn.LABEL_EXECUTION] = f"exec-{name}"
        self.id = name
        self._log = log

    def logs(self, **kwargs):
        return self._log

    def remove(self, force=False):
        self.removed = True


def test_the_runner_exit_code_decides_whether_an_execution_is_recorded_as_completed(monkeypatch):
    updates = {}
    monkeypatch.setattr(rn.execution_log, "write_container_logs", lambda execution_id, raw: "/log")
    monkeypatch.setattr(rn.execution_log, "append", lambda *a, **k: None)
    monkeypatch.setattr(db, "update_execution", lambda execution_id, **fields: updates.update({execution_id: fields}))
    for name, code in (("ok", 0), ("crashed", 137), ("unknown", None)):
        rn.archive_and_remove(RunnerStub(name, code), "exited")
    assert updates["exec-ok"]["state"] == "completed" and updates["exec-ok"]["exit_code"] == 0 and updates["exec-ok"]["failure_reason"] is None
    assert updates["exec-crashed"]["state"] == "failed" and updates["exec-crashed"]["failure_reason"] == "runner_exit_code:137"
    assert updates["exec-unknown"]["state"] == "failed" and updates["exec-unknown"]["failure_reason"] == "runner_exit_code:unknown"
    rn.archive_and_remove(RunnerStub("stale", 0, status="running"), "stale")
    assert updates["exec-stale"]["state"] == "stale"


def _runner_log(result):
    return (
        "2026-12-11T10:00:00.000000000Z 2026-12-11 10:00:00Z: Listening for Jobs\n"
        "2026-12-11T10:00:05.000000000Z 2026-12-11 10:00:05Z: Running job: build (linux)\n"
        f"2026-12-11T10:01:00.000000000Z 2026-12-11 10:01:00Z: Job build (linux) completed with result: {result}\n"
    ).encode()


def test_a_runner_that_exits_0_after_a_failed_job_is_recorded_as_failed(monkeypatch):
    updates = {}
    monkeypatch.setattr(rn.execution_log, "write_container_logs", lambda execution_id, raw: "/log")
    monkeypatch.setattr(rn.execution_log, "append", lambda *a, **k: None)
    monkeypatch.setattr(db, "update_execution", lambda execution_id, **fields: updates.update({execution_id: fields}))
    for name, result in (("passed", "Succeeded"), ("warned", "SucceededWithIssues"),
                         ("broke", "Failed"), ("cancelled", "Canceled")):
        rn.archive_and_remove(RunnerStub(name, 0, log=_runner_log(result)), "exited")
    assert updates["exec-passed"]["state"] == "completed" and updates["exec-passed"]["failure_reason"] is None
    assert updates["exec-warned"]["state"] == "completed"
    assert updates["exec-broke"]["state"] == "failed" and updates["exec-broke"]["failure_reason"] == "job_result:Failed"
    assert updates["exec-broke"]["exit_code"] == 0
    assert updates["exec-cancelled"]["state"] == "failed" and updates["exec-cancelled"]["failure_reason"] == "job_result:Canceled"
    # A crashed runner keeps its exit-code reason even if it logged a job result.
    rn.archive_and_remove(RunnerStub("oom", 137, log=_runner_log("Succeeded")), "exited")
    assert updates["exec-oom"]["failure_reason"] == "runner_exit_code:137"


def test_orphan_cleanup_only_deletes_runners_this_controller_created(monkeypatch):
    deleted = []
    runners = [
        {"id": 1, "name": "someone-elses-20260101-101010", "status": "offline", "busy": False},
        {"id": 2, "name": "octocat-grp-cap-20260101-101010-abc123", "status": "offline", "busy": False},
        {"id": 3, "name": "octocat-grp-cap-20260101-101011-def456", "status": "offline", "busy": True},
        {"id": 4, "name": "octocat-grp-cap-20260101-101012-fed654", "status": "online", "busy": False},
    ]
    monkeypatch.setattr(rn, "managed_containers", lambda all_items=False: [])
    monkeypatch.setattr(rn, "list_org_runners", lambda: runners)
    monkeypatch.setattr(rn, "delete_org_runner", deleted.append)
    monkeypatch.setattr(db, "available", lambda: True)
    monkeypatch.setattr(db, "audit", lambda *a, **k: None)
    monkeypatch.setattr(db, "get_execution_by_runner_name", lambda name: {"execution_id": "x"} if name.startswith("octocat") else None)
    assert rn.reconcile_offline_runners() == 1 and deleted == [2]


def test_session_cookie_is_httponly_strict_secure_over_https_and_never_in_the_body(client, monkeypatch):
    monkeypatch.setattr(db, "login_retry_after", lambda i, p: 0)
    monkeypatch.setattr(db, "clear_login_failures", lambda *a: None)
    monkeypatch.setattr(db, "verify_user_credentials", lambda i, p: (True, {"username": "u", "role": "admin"}, None))
    monkeypatch.setattr(db, "create_session", lambda *a, **k: {"session_token": "raw-token-value", "username": "u"})
    https = client.post("/api/auth/login", json={"username": "u", "password": "p"}, headers={"X-Forwarded-Proto": "https"})
    cookie = https.headers["Set-Cookie"]
    assert "ui_session=raw-token-value" in cookie and "HttpOnly" in cookie and "Secure" in cookie and "SameSite=Strict" in cookie
    assert "raw-token-value" not in https.get_data(as_text=True)
    plain = client.post("/api/auth/login", json={"username": "u", "password": "p"})
    assert "Secure" not in plain.headers["Set-Cookie"]


def test_cookie_sessions_need_the_csrf_header_for_changes_but_not_reads(monkeypatch):
    flask_app = Flask(__name__)
    flask_app.register_blueprint(api.bp)
    monkeypatch.setattr(db, "audit", lambda *a, **k: None)
    client = flask_app.test_client()
    monkeypatch.setattr(db, "get_session", lambda token: {"username": "op", "expires_at": None})
    monkeypatch.setattr(db, "get_user_by_username_or_email", lambda n: {"username": "op", "role": "admin", "is_active": True})
    monkeypatch.setattr(db, "set_provisioning_paused", lambda *a, **k: None)
    monkeypatch.setattr(db, "is_provisioning_paused", lambda: False)
    client.set_cookie("ui_session", "t")
    cookie = {}
    assert client.get("/api/platform/provisioning", headers=cookie).status_code == 200
    rejected = client.post("/api/platform/provisioning/pause", headers=cookie)
    assert rejected.status_code == 403 and rejected.get_json()["error"] == "csrf_rejected"
    assert client.post("/api/platform/provisioning/pause", headers={**cookie, "X-Requested-With": "gh-dynamic-runners"}).status_code == 200


def test_logout_revokes_the_session_and_clears_the_cookie(client, monkeypatch):
    removed = []
    monkeypatch.setattr(db, "get_session", lambda token: {"username": "op", "expires_at": None})
    monkeypatch.setattr(db, "get_user_by_username_or_email", lambda n: {"username": "op", "role": "admin", "is_active": True})
    monkeypatch.setattr(db, "delete_session", removed.append)
    client.set_cookie("ui_session", "t")
    response = client.post("/api/auth/logout")
    assert removed == ["t"] and "ui_session=;" in response.headers["Set-Cookie"] and "Max-Age=0" in response.headers["Set-Cookie"]


def test_a_runner_image_already_on_the_host_is_used_without_any_registry_call(monkeypatch, tmp_path):
    registry, records = harness(monkeypatch, tmp_path)
    calls = []

    class Images:
        def get(self, name):
            calls.append(("get", name))

        def pull(self, name):
            calls.append(("pull", name))
            raise AssertionError("a cached image must never be pulled; the deployment token has expired by now")

    monkeypatch.setattr(rn, "client_", lambda: type("Client", (), {"containers": registry, "images": Images()})())
    assert rn.start_runner({"id": 5, "run_id": 1, "name": "b", "labels": ["cap"]}, delivery="", repository="o/r")["started"]
    assert calls == [("get", "img:1")]


def test_client_address_counts_proxy_hops_from_the_right_so_a_spoofed_header_cannot_dodge_the_limit(client, monkeypatch):
    seen = []
    monkeypatch.setattr(db, "login_retry_after", lambda i, p: seen.append(p) or 0)
    monkeypatch.setattr(db, "record_login_failure", lambda i, p: None)
    monkeypatch.setattr(db, "verify_user_credentials", lambda i, p: (False, None, "invalid_credentials"))
    chain = {"X-Forwarded-For": "6.6.6.6, 203.0.113.9, 10.0.0.2"}
    monkeypatch.setenv("TRUSTED_PROXY_HOPS", "1")
    client.post("/api/auth/login", json={"username": "u", "password": "p"}, headers=chain)
    monkeypatch.setenv("TRUSTED_PROXY_HOPS", "2")
    client.post("/api/auth/login", json={"username": "u", "password": "p"}, headers=chain)
    monkeypatch.setenv("TRUSTED_PROXY_HOPS", "garbage")
    client.post("/api/auth/login", json={"username": "u", "password": "p"}, headers=chain)
    monkeypatch.setenv("TRUSTED_PROXY_HOPS", "9")
    client.post("/api/auth/login", json={"username": "u", "password": "p"}, headers={"X-Forwarded-For": "198.51.100.1"})
    assert seen == ["10.0.0.2", "203.0.113.9", "10.0.0.2", "198.51.100.1"]


def test_cookies_are_secure_behind_a_tls_terminating_load_balancer_when_forced(client, monkeypatch):
    monkeypatch.setattr(db, "login_retry_after", lambda i, p: 0)
    monkeypatch.setattr(db, "clear_login_failures", lambda *a: None)
    monkeypatch.setattr(db, "verify_user_credentials", lambda i, p: (True, {"username": "u", "role": "admin"}, None))
    monkeypatch.setattr(db, "create_session", lambda *a, **k: {"session_token": "t", "username": "u"})
    monkeypatch.delenv("FORCE_SECURE_COOKIES", raising=False)
    assert "Secure" not in client.post("/api/auth/login", json={"username": "u", "password": "p"}).headers["Set-Cookie"]
    monkeypatch.setenv("FORCE_SECURE_COOKIES", "1")
    assert "Secure" in client.post("/api/auth/login", json={"username": "u", "password": "p"}).headers["Set-Cookie"]
