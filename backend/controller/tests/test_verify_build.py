import importlib.util
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location("verify_build", Path(__file__).resolve().parents[3] / "infra/scripts/verify_build.py")
vb = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(vb)

REPO, SHA, RUN = "Acme-Labs/ci-runners", "a" * 40, "12345"


def run(**changes):
    value = {"repository": {"full_name": REPO}, "head_repository": {"full_name": REPO}, "workflow_id": 7, "status": "completed",
             "conclusion": "success", "event": "push", "head_sha": SHA}
    value.update(changes)
    return value


def manifest(**changes):
    value = {"schema": 1, "repository": REPO, "source_sha": SHA, "build_run_id": RUN,
             "controller": {"image": "ghcr.io/acme-labs/ci-runners-controller:sha-" + SHA, "digest": "sha256:" + "1" * 64},
             "runner": {"image": "ghcr.io/acme-labs/ci-runners-runner:sha-" + SHA, "digest": "sha256:" + "2" * 64}}
    value.update(changes)
    return value


def test_a_successful_push_build_of_this_repository_is_accepted_and_resolves_digest_references():
    assert vb.check_run(run(), REPO, 7) == SHA
    refs = vb.check_manifest(manifest(), REPO, SHA, RUN)
    assert refs["controller"] == "ghcr.io/acme-labs/ci-runners-controller@sha256:" + "1" * 64
    assert refs["runner"].endswith("@sha256:" + "2" * 64)


@pytest.mark.parametrize("changes", [
    {"repository": {"full_name": "other/repo"}}, {"head_repository": {"full_name": "fork/ci-runners"}}, {"workflow_id": 8},
    {"conclusion": "failure"}, {"status": "in_progress", "conclusion": None}, {"conclusion": "cancelled"},
    {"event": "pull_request"}, {"event": "release"}, {"head_sha": "short"},
])
def test_a_run_that_is_not_a_successful_build_of_this_repository_is_rejected(changes):
    with pytest.raises(vb.Rejected):
        vb.check_run(run(**changes), REPO, 7)


@pytest.mark.parametrize("changes", [
    {"schema": 2}, {"repository": "other/repo"}, {"source_sha": "b" * 40}, {"build_run_id": "999"},
    {"controller": {"image": "ghcr.io/acme-labs/ci-runners-controller:x", "digest": "sha256:abc"}},
    {"controller": {"image": "ghcr.io/acme-labs/ci-runners-controller:x", "digest": ""}},
    {"runner": {"image": "ghcr.io/someone-else/ci-runners-runner:x", "digest": "sha256:" + "2" * 64}},
    {"runner": {"image": "docker.io/acme-labs/ci-runners-runner:x", "digest": "sha256:" + "2" * 64}},
    {"controller": {}},
])
def test_a_manifest_that_does_not_match_the_run_or_has_a_synthetic_digest_is_rejected(changes):
    with pytest.raises(vb.Rejected):
        vb.check_manifest(manifest(**changes), REPO, SHA, RUN)


def test_the_run_id_must_be_numeric_before_anything_is_fetched(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "t")
    monkeypatch.setenv("GITHUB_REPOSITORY", REPO)
    monkeypatch.setenv("BUILD_RUN_ID", "../../x")
    monkeypatch.setattr(vb, "fetch", lambda *a, **k: pytest.fail("fetched with an invalid run id"))
    with pytest.raises(vb.Rejected):
        vb.main()
