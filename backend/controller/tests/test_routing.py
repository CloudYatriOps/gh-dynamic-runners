"""Routing must work for group names the controller has never heard of.

These tests are the executable form of MVP acceptance criteria 20-22.
"""
from app.platform_config import ConfigError, load_platform_config
from app.routing import Rejection, Resolution, labels_from_job, plan_credentials, resolve

DYN = "dynamic-runner"


def test_labels_from_job_handles_both_shapes():
    assert labels_from_job({"labels": ["a", "b", "a"]}) == ["a", "b"]
    assert labels_from_job({"labels": [{"name": "x"}, {"name": "y"}]}) == ["x", "y"]
    assert labels_from_job({}) == []


def test_missing_dynamic_label_is_rejected(cfg):
    # This is what keeps the static bootstrap runner from being a target.
    outcome = resolve(["runner-group-example-build", "linux"], cfg)
    assert isinstance(outcome, Rejection)
    assert outcome.reason == "missing_dynamic_label"


def test_missing_group_label_is_rejected(cfg):
    outcome = resolve([DYN, "linux"], cfg)
    assert isinstance(outcome, Rejection)
    assert outcome.reason == "missing_group_label"


def test_configured_group_resolves(cfg):
    outcome = resolve([DYN, "runner-group-example-build"], cfg)
    assert isinstance(outcome, Resolution)
    assert outcome.group.name == "example-build"
    assert outcome.group.max_runners == 3
    assert outcome.profile.name == "base"


def test_acceptance_21_brand_new_group_works_with_no_config_change(cfg):
    """A group absent from configuration must still route, on defaults.

    This is the generic requirement: no Python edit AND no config edit needed
    to start using another-test-group / another-label.
    """
    outcome = resolve([DYN, "runner-group-another-test-group", "another-label"], cfg)
    assert isinstance(outcome, Resolution)
    assert outcome.group.name == "another-test-group"
    assert outcome.group.max_runners == cfg.default_max_runners
    assert outcome.profile.name == cfg.default_profile


def test_arbitrary_group_names_all_route(cfg):
    for name in ("foo", "bar", "build-runners", "security-runners", "Weird.Name_1"):
        outcome = resolve([DYN, f"runner-group-{name}"], cfg)
        assert isinstance(outcome, Resolution), name
        assert outcome.group.name == name


def test_profile_label_overrides_group_default(cfg):
    outcome = resolve([DYN, "runner-group-example-build", "runner-profile-needs-nothing"], cfg)
    assert isinstance(outcome, Resolution)
    assert outcome.profile.name == "needs-nothing"


def test_unknown_profile_is_rejected_not_defaulted(cfg):
    outcome = resolve([DYN, "runner-group-x", "runner-profile-does-not-exist"], cfg)
    assert isinstance(outcome, Rejection)
    assert outcome.reason == "unknown_profile"


def test_group_with_zero_capacity_is_disabled(cfg):
    outcome = resolve([DYN, "runner-group-example-disabled"], cfg)
    assert isinstance(outcome, Rejection)
    assert outcome.reason == "group_disabled"


# --- credential isolation: acceptance criterion 22 -------------------------


def test_acceptance_22_absent_optional_credential_does_not_block(cfg):
    """HOST_HOME points at a nonexistent path, so no credential is available.
    A profile with only optional credentials must still be provisionable."""
    profile = cfg.profiles["needs-nothing"]
    mounts, env, missing = plan_credentials(profile, cfg)
    assert missing == []
    assert mounts == {}
    assert env == {}


def test_absent_required_credential_fails_only_that_profile(cfg):
    profile = cfg.profiles["needs-alpha"]
    _, _, missing = plan_credentials(profile, cfg)
    assert missing == ["alpha"]
    # And the unrelated profile is unaffected by alpha's absence.
    _, _, other_missing = plan_credentials(cfg.profiles["needs-nothing"], cfg)
    assert other_missing == []


def test_present_credential_is_mounted_with_env(cfg, tmp_path):
    """Rebuild config against a host home where alpha actually exists."""
    (tmp_path / ".alpha").mkdir()
    live = load_platform_config(
        str(__import__("pathlib").Path(__file__).parent / "fixtures" / "runners.test.yml"),
        str(tmp_path),
    )
    mounts, env, missing = plan_credentials(live.profiles["needs-alpha"], live)
    assert missing == []
    assert "alpha" in mounts
    assert mounts["alpha"].target == "/home/runner/.alpha"
    assert mounts["alpha"].mode == "ro"
    assert env["ALPHA_CONFIG"] == "/home/runner/.alpha/config"


# --- configuration validation ---------------------------------------------


def test_config_rejects_min_above_max(tmp_path):
    bad = tmp_path / "bad.yml"
    bad.write_text(
        "profiles:\n  base:\n    image: x\n"
        "defaults:\n  profile: base\n"
        "groups:\n  g:\n    min_runners: 5\n    max_runners: 2\n",
        encoding="utf-8",
    )
    try:
        load_platform_config(str(bad), "/tmp")
        raise AssertionError("expected ConfigError")
    except ConfigError as exc:
        assert "min_runners" in str(exc)


def test_config_rejects_undefined_credential_reference(tmp_path):
    bad = tmp_path / "bad.yml"
    bad.write_text(
        "profiles:\n  base:\n    image: x\n    required_credentials: [ghost]\n"
        "defaults:\n  profile: base\n",
        encoding="utf-8",
    )
    try:
        load_platform_config(str(bad), "/tmp")
        raise AssertionError("expected ConfigError")
    except ConfigError as exc:
        assert "ghost" in str(exc)


def test_config_rejects_missing_file(tmp_path):
    try:
        load_platform_config(str(tmp_path / "nope.yml"), "/tmp")
        raise AssertionError("expected ConfigError")
    except ConfigError as exc:
        assert "not found" in str(exc)
