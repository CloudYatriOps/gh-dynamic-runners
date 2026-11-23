import pytest
from flask import Flask

from app import activity


class Resp:
    def __init__(self, status, payload, headers=None):
        self.status_code, self._payload, self.headers = status, payload, headers or {}

    def json(self):
        return self._payload


@pytest.fixture()
def client(monkeypatch):
    activity._cache.clear()
    app = Flask(__name__)
    app.register_blueprint(activity.bp)
    monkeypatch.setattr("app.api.get_authenticated_user", lambda: {"username": "u", "auth_type": "token", "is_admin": False})
    monkeypatch.setattr(activity.github_client, "gh_headers", lambda: {"Authorization": "Bearer t"})
    return app.test_client()


def stub(monkeypatch, responses):
    calls = []

    def get(url, **kwargs):
        calls.append((url, kwargs.get("params")))
        for suffix, resp in responses.items():
            if url.endswith(suffix):
                return resp
        return Resp(404, {})

    monkeypatch.setattr(activity.requests, "get", get)
    return calls


def test_classify_reads_conventional_commits_and_reverts():
    assert activity.classify("feat(api)!: drop v1\n\nbody")["breaking"] is True
    assert activity.classify("fix: a bug")["type"] == "fix"
    assert activity.classify("Revert \"feat: x\"")["revert"] is True
    assert activity.classify("tidy things")["type"] == "other"


def test_commits_are_normalised_and_cached(client, monkeypatch):
    commit = {"sha": "a" * 40, "html_url": "u", "parents": [{}, {}], "author": {"login": "alice"},
              "commit": {"message": "fix: thing\n\nlong", "author": {"name": "A", "date": "2026-11-01T00:00:00Z"}}}
    calls = stub(monkeypatch, {"/commits": Resp(200, [commit])})
    first = client.get("/api/activity/commits/test-org/svc?branch=main").get_json()["commits"][0]
    assert first["short"] == "aaaaaaa" and first["type"] == "fix" and first["author"] == "alice" and first["merge"] is True
    client.get("/api/activity/commits/test-org/svc?branch=main")
    assert len(calls) == 1
    assert calls[0][1] == {"per_page": 30, "sha": "main"}


def test_other_organizations_and_bad_names_are_refused(client, monkeypatch):
    calls = stub(monkeypatch, {})
    assert client.get("/api/activity/commits/someone-else/svc").status_code == 400
    assert client.get("/api/activity/commits/test-org/a%2Fb").status_code in (400, 404)
    assert client.get("/api/activity/commits/test-org/svc?branch=a b").status_code == 400
    assert calls == []


def test_a_permission_failure_names_the_missing_permission(client, monkeypatch):
    stub(monkeypatch, {"/pulls": Resp(403, {"message": "Resource not accessible by integration"}, {"X-Accepted-GitHub-Permissions": "pull_requests=read"})})
    res = client.get("/api/activity/pulls/test-org/svc")
    body = res.get_json()
    assert res.status_code == 502 and body["error"] == "github_permission"
    assert "pull_requests=read" in body["detail"]


def test_pulls_and_runs_are_normalised(client, monkeypatch):
    stub(monkeypatch, {
        "/pulls": Resp(200, [{"number": 7, "title": "T", "state": "closed", "merged_at": "2026-11-02T00:00:00Z", "user": {"login": "bob"},
                              "base": {"ref": "main"}, "head": {"ref": "f"}, "labels": [{"name": "x"}]}]),
        "/actions/runs": Resp(200, {"workflow_runs": [{"id": 1, "name": "Build", "head_sha": "b" * 40, "status": "completed", "conclusion": "success"}]}),
    })
    pull = client.get("/api/activity/pulls/test-org/svc").get_json()["pulls"][0]
    assert pull["state"] == "merged" and pull["labels"] == ["x"]
    run = client.get("/api/activity/runs/test-org/svc").get_json()["runs"][0]
    assert run["sha"] == "bbbbbbb" and run["conclusion"] == "success"
