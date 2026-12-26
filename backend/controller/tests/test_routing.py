"""Label -> (GitHub runner group, Docker profile) resolution tests.

Tests the CORE ROUTING CONTRACT:
The Admin UI Runner Profiles / Tag Catalog is the ONLY source of truth.
There are NO special or hardcoded tags (custom-label, self-hosted, oci, sample-app, etc.).
Generic labels like 'self-hosted' are ignored for capability matching.
"""
from pathlib import Path

from app.platform_config import ConfigError, PlatformConfig, Profile, load_platform_config
from app.routing import Rejection, Resolution, labels_from_job, plan_credentials, resolve

KNOWN_GROUPS = {
    "Default": {"id": 1, "default": True},
    "team-grp": {"id": 2, "default": False},
    "k8s-rg": {"id": 3, "default": False},
    "group-alpha": {"id": 4, "default": False},
    "group-beta": {"id": 5, "default": False},
    "example-build": {"id": 6, "default": False},
    "example-disabled": {"id": 7, "default": False},
}


def test_labels_from_job_handles_both_shapes():
    assert labels_from_job({"labels": ["a", "b", "a"]}) == ["a", "b"]
    assert labels_from_job({"labels": [{"name": "x"}, {"name": "y"}]}) == ["x", "y"]
    assert labels_from_job({}) == []


# --- 10 Core Routing Contract Test Cases ---


def test_1_oci_configured_provisions_correct_profile_and_group(cfg):
    """1. `oci` configured -> queued job containing `oci` provisions correct profile/group."""
    prof = Profile(name="oci-runner", image="oci:latest", runner_group="team-grp", runner_tags=["oci"])
    test_cfg = PlatformConfig(
        dynamic_label="dynamic-runner", group_prefix="dynamic-group-", default_group="",
        max_runners_total=10, default_max_runners=3, default_min_runners=0, default_profile="base",
        profiles={"oci-runner": prof}, groups=cfg.groups, credentials=cfg.credentials,
    )
    outcome = resolve(["self-hosted", "oci"], test_cfg, KNOWN_GROUPS)
    assert isinstance(outcome, Resolution)
    assert outcome.group.name == "team-grp"
    assert outcome.github_group_id == 2
    assert outcome.profile.name == "oci-runner"


def test_2_sample_app_configured_provisions_correct_profile_and_group(cfg):
    """2. `sample-app` configured -> queued job containing `sample-app` provisions correct profile/group."""
    prof = Profile(name="sample-app-runner", image="test:latest", runner_group="team-grp", runner_tags=["sample-app"])
    test_cfg = PlatformConfig(
        dynamic_label="dynamic-runner", group_prefix="dynamic-group-", default_group="",
        max_runners_total=10, default_max_runners=3, default_min_runners=0, default_profile="base",
        profiles={"sample-app-runner": prof}, groups=cfg.groups, credentials=cfg.credentials,
    )
    outcome = resolve(["self-hosted", "sample-app"], test_cfg, KNOWN_GROUPS)
    assert isinstance(outcome, Resolution)
    assert outcome.group.name == "team-grp"
    assert outcome.github_group_id == 2
    assert outcome.profile.name == "sample-app-runner"


def test_3_k8s_configured_provisions_custom_k8s_group(cfg):
    """3. `k8s` configured -> queued job containing `k8s` provisions the configured k8s group."""
    prof = Profile(name="k8s-runner", image="k8s:latest", runner_group="k8s-rg", runner_tags=["k8s", "helm"])
    test_cfg = PlatformConfig(
        dynamic_label="dynamic-runner", group_prefix="dynamic-group-", default_group="",
        max_runners_total=10, default_max_runners=3, default_min_runners=0, default_profile="base",
        profiles={"k8s-runner": prof}, groups=cfg.groups, credentials=cfg.credentials,
    )
    outcome = resolve(["self-hosted", "k8s", "helm"], test_cfg, KNOWN_GROUPS)
    assert isinstance(outcome, Resolution)
    assert outcome.group.name == "k8s-rg"
    assert outcome.github_group_id == 3
    assert outcome.profile.name == "k8s-runner"


def test_4_self_hosted_alone_rejects_and_provisions_nothing(cfg):
    """4. `self-hosted` alone -> NO runner provisioned."""
    outcome = resolve(["self-hosted"], cfg, KNOWN_GROUPS)
    assert isinstance(outcome, Rejection)
    assert outcome.reason == "no_matching_capability_tag"


def test_5_unknown_tag_rejects_and_provisions_nothing(cfg):
    """5. unknown tag -> NO runner provisioned."""
    outcome = resolve(["self-hosted", "random-unknown-tag"], cfg, KNOWN_GROUPS)
    assert isinstance(outcome, Rejection)
    assert outcome.reason == "no_matching_capability_tag"


def test_6_custom_label_tag_not_treated_specially(cfg):
    """6. `custom-label` is NOT treated specially: provisioned ONLY when an active profile explicitly defines it."""
    # When no profile defines 'custom-label':
    prof = Profile(name="oci-only", image="img:latest", runner_group="team-grp", runner_tags=["oci"])
    cfg_without = PlatformConfig(
        dynamic_label="dynamic-runner", group_prefix="dynamic-group-", default_group="",
        max_runners_total=10, default_max_runners=3, default_min_runners=0, default_profile="base",
        profiles={"oci-only": prof}, groups=cfg.groups, credentials=cfg.credentials,
    )
    res_rejected = resolve(["self-hosted", "custom-label"], cfg_without, KNOWN_GROUPS)
    assert isinstance(res_rejected, Rejection)
    assert res_rejected.reason == "no_matching_capability_tag"

    # When an active profile explicitly defines 'custom-label':
    prof_with = Profile(name="custom-profile", image="img:latest", runner_group="team-grp", runner_tags=["custom-label"])
    cfg_with = PlatformConfig(
        dynamic_label="dynamic-runner", group_prefix="dynamic-group-", default_group="",
        max_runners_total=10, default_max_runners=3, default_min_runners=0, default_profile="base",
        profiles={"custom-profile": prof_with}, groups=cfg.groups, credentials=cfg.credentials,
    )
    res_accepted = resolve(["self-hosted", "custom-label"], cfg_with, KNOWN_GROUPS)
    assert isinstance(res_accepted, Resolution)
    assert res_accepted.profile.name == "custom-profile"


def test_7_disabled_profile_provisions_nothing(cfg):
    """7. disabled profile -> NO provisioning."""
    disabled_prof = Profile(
        name="disabled-oci", image="img:latest", runner_group="team-grp", runner_tags=["oci"], is_active=False,
    )
    test_cfg = PlatformConfig(
        dynamic_label="dynamic-runner", group_prefix="dynamic-group-", default_group="",
        max_runners_total=10, default_max_runners=3, default_min_runners=0, default_profile="base",
        profiles={"disabled-oci": disabled_prof}, groups=cfg.groups, credentials=cfg.credentials,
    )
    outcome = resolve(["self-hosted", "oci"], test_cfg, KNOWN_GROUPS)
    assert isinstance(outcome, Rejection)
    assert outcome.reason == "no_matching_capability_tag"


def test_8_conflicting_profiles_fail_closed(cfg):
    """8. conflicting profiles/tags -> fail closed with ambiguous_profile_match."""
    prof1 = Profile(name="p1", image="img1", runner_group="group-alpha", runner_tags=["tag-a"])
    prof2 = Profile(name="p2", image="img2", runner_group="group-beta", runner_tags=["tag-a"])
    ambiguous_cfg = PlatformConfig(
        dynamic_label="dynamic-runner", group_prefix="dynamic-group-", default_group="",
        max_runners_total=10, default_max_runners=3, default_min_runners=0, default_profile="base",
        profiles={"p1": prof1, "p2": prof2}, groups=cfg.groups, credentials=cfg.credentials,
    )
    outcome = resolve(["self-hosted", "tag-a"], ambiguous_cfg, KNOWN_GROUPS)
    assert isinstance(outcome, Rejection)
    assert outcome.reason == "ambiguous_profile_match"


def test_9_runner_group_comes_from_matched_profile_never_hardcoded(cfg):
    """9. runner group comes from the matched profile, never from hardcoded code."""
    prof_alpha = Profile(name="alpha-prof", image="img:latest", runner_group="group-alpha", runner_tags=["alpha-tag"])
    prof_beta = Profile(name="beta-prof", image="img:latest", runner_group="group-beta", runner_tags=["beta-tag"])
    test_cfg = PlatformConfig(
        dynamic_label="dynamic-runner", group_prefix="dynamic-group-", default_group="",
        max_runners_total=10, default_max_runners=3, default_min_runners=0, default_profile="base",
        profiles={"alpha-prof": prof_alpha, "beta-prof": prof_beta}, groups=cfg.groups, credentials=cfg.credentials,
    )
    res_a = resolve(["self-hosted", "alpha-tag"], test_cfg, KNOWN_GROUPS)
    assert isinstance(res_a, Resolution)
    assert res_a.group.name == "group-alpha"
    assert res_a.github_group_id == 4

    res_b = resolve(["self-hosted", "beta-tag"], test_cfg, KNOWN_GROUPS)
    assert isinstance(res_b, Resolution)
    assert res_b.group.name == "group-beta"
    assert res_b.github_group_id == 5


def test_10_queued_job_with_multiple_labels_matches_configured_capability_tag(cfg):
    """10. queued job with multiple labels correctly matches the configured capability tag."""
    prof = Profile(name="oci-runner", image="oci:latest", runner_group="team-grp", runner_tags=["oci"])
    test_cfg = PlatformConfig(
        dynamic_label="dynamic-runner", group_prefix="dynamic-group-", default_group="",
        max_runners_total=10, default_max_runners=3, default_min_runners=0, default_profile="base",
        profiles={"oci-runner": prof}, groups=cfg.groups, credentials=cfg.credentials,
    )
    outcome = resolve(["self-hosted", "linux", "x64", "oci"], test_cfg, KNOWN_GROUPS)
    assert isinstance(outcome, Resolution)
    assert outcome.group.name == "team-grp"
    assert outcome.profile.name == "oci-runner"
    unknown = resolve(["self-hosted", "gpu", "oci"], test_cfg, KNOWN_GROUPS)
    assert isinstance(unknown, Rejection) and unknown.reason == "no_matching_capability_tag"
    assert unknown.detail["unknown_tags"] == ["gpu"]


def test_capabilities_spanning_two_profiles_fail_closed():
    a = Profile(name="a", image="a:1", runner_group="team-grp", runner_tags=["alpha", "shared"])
    b = Profile(name="b", image="b:1", runner_group="team-grp", runner_tags=["beta"])
    c = PlatformConfig(
        dynamic_label="dynamic-runner", group_prefix="dynamic-group-", default_group="",
        max_runners_total=10, default_max_runners=3, default_min_runners=0, default_profile="base",
        profiles={"a": a, "b": b}, groups={}, credentials={},
    )
    assert resolve(["alpha", "shared"], c, KNOWN_GROUPS).profile.name == "a"
    spanning = resolve(["alpha", "beta"], c, KNOWN_GROUPS)
    assert isinstance(spanning, Rejection) and spanning.reason == "conflicting_capabilities"
    a2 = Profile(name="a2", image="a:1", runner_group="team-grp", runner_tags=["alpha"])
    c.profiles["a2"] = a2
    ambiguous = resolve(["alpha"], c, KNOWN_GROUPS)
    assert isinstance(ambiguous, Rejection) and ambiguous.reason == "ambiguous_profile_match"
    c.profiles["a"] = __import__("dataclasses").replace(a, is_active=False)
    c.profiles.pop("a2")
    assert resolve(["alpha", "shared"], c, KNOWN_GROUPS).reason == "no_matching_capability_tag"


def test_unknown_group_in_profile_is_rejected(cfg):
    """When a profile references a runner group not known to GitHub, fail closed."""
    prof = Profile(name="bad-group-prof", image="img:latest", runner_group="nonexistent-rg", runner_tags=["bad-tag"])
    test_cfg = PlatformConfig(
        dynamic_label="dynamic-runner", group_prefix="dynamic-group-", default_group="",
        max_runners_total=10, default_max_runners=3, default_min_runners=0, default_profile="base",
        profiles={"bad-group-prof": prof}, groups=cfg.groups, credentials=cfg.credentials,
    )
    outcome = resolve(["self-hosted", "bad-tag"], test_cfg, KNOWN_GROUPS)
    assert isinstance(outcome, Rejection)
    assert outcome.reason == "unknown_runner_group"


def test_group_with_zero_capacity_is_disabled(cfg):
    prof = Profile(name="disabled-grp-prof", image="img:latest", runner_group="example-disabled", runner_tags=["disabled-tag"])
    test_cfg = PlatformConfig(
        dynamic_label="dynamic-runner", group_prefix="dynamic-group-", default_group="",
        max_runners_total=10, default_max_runners=3, default_min_runners=0, default_profile="base",
        profiles={"disabled-grp-prof": prof}, groups=cfg.groups, credentials=cfg.credentials,
    )
    outcome = resolve(["self-hosted", "disabled-tag"], test_cfg, KNOWN_GROUPS)
    assert isinstance(outcome, Rejection)
    assert outcome.reason == "group_disabled"


def test_acceptance_22_absent_optional_credential_does_not_block(cfg):
    profile = cfg.profiles["needs-nothing"]
    mounts, env, missing = plan_credentials(profile, cfg)
    assert missing == []
    assert mounts == {}
    assert env == {}


def test_absent_required_credential_fails_only_that_profile(cfg):
    profile = cfg.profiles["needs-alpha"]
    _, _, missing = plan_credentials(profile, cfg)
    assert missing == ["alpha"]
    _, _, other_missing = plan_credentials(cfg.profiles["needs-nothing"], cfg)
    assert other_missing == []


def test_present_credential_is_mounted_with_env(cfg, tmp_path):
    (tmp_path / ".alpha").mkdir()
    live = load_platform_config(str(Path(__file__).parent / "fixtures" / "runners.test.yml"), str(tmp_path))
    mounts, env, missing = plan_credentials(live.profiles["needs-alpha"], live)
    assert missing == []
    assert "alpha" in mounts
    assert mounts["alpha"].target == "/home/runner/.alpha"
    assert mounts["alpha"].mode == "ro"
    assert env["ALPHA_CONFIG"] == "/home/runner/.alpha/config"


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



