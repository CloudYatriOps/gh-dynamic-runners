"""Routing must work for group names the controller has never heard of, and
must never trust a group name that GitHub doesn't actually have.

These tests are the executable form of MVP acceptance criteria 20-22, and of
docs/adr/0002-runner-group-routing.md.
"""
import dataclasses
from pathlib import Path

from app.platform_config import ConfigError, load_platform_config
from app.routing import Rejection, Resolution, labels_from_job, plan_credentials, resolve

DYN = "dynamic-runner"

# Stand-in for GitHub's GET /orgs/{org}/actions/runner-groups response, shaped
# exactly as app.runners.known_runner_groups() caches it. Names here are
# deliberately generic and cover every case the controller must route.
KNOWN_GROUPS = {
    "Default": {"id": 1, "default": True},
    "example-build": {"id": 2, "default": False},
    "example-disabled": {"id": 3, "default": False},
    "another-test-group": {"id": 4, "default": False},
    "foo": {"id": 5, "default": False},
    "bar": {"id": 6, "default": False},
    "build-runners": {"id": 7, "default": False},
    "security-runners": {"id": 8, "default": False},
    "Weird.Name_1": {"id": 9, "default": False},
}


def test_labels_from_job_handles_both_shapes():
    assert labels_from_job({"labels": ["a", "b", "a"]}) == ["a", "b"]
    assert labels_from_job({"labels": [{"name": "x"}, {"name": "y"}]}) == ["x", "y"]
    assert labels_from_job({}) == []


def test_missing_dynamic_label_is_rejected(cfg):
    # This is what keeps the static bootstrap runner from being a target.
    outcome = resolve(["dynamic-group-example-build", "linux"], cfg, KNOWN_GROUPS)
    assert isinstance(outcome, Rejection)
    assert outcome.reason == "missing_dynamic_label"


def test_configured_group_resolves(cfg):
    outcome = resolve([DYN, "dynamic-group-example-build"], cfg, KNOWN_GROUPS)
    assert isinstance(outcome, Resolution)
    assert outcome.group.name == "example-build"
    assert outcome.group.max_runners == 3
    assert outcome.profile.name == "base"
    assert outcome.github_group_id == 2


# --- the actual fix: group must be real, never trusted from the label ------


def test_unknown_group_is_rejected_not_invented(cfg):
    """The core defect this exists to close: a label is not proof a GitHub
    runner group exists. Runner groups are a GitHub access-control boundary;
    the controller must never create one from workflow input."""
    outcome = resolve([DYN, "dynamic-group-totally-made-up"], cfg, KNOWN_GROUPS)
    assert isinstance(outcome, Rejection)
    assert outcome.reason == "unknown_runner_group"
    assert outcome.detail["group"] == "totally-made-up"


def test_acceptance_21_brand_new_group_works_with_no_config_change(cfg):
    """A group absent from *our* configuration must still route on defaults,
    provided it is a REAL GitHub group (present in known_groups) - that is
    the generic requirement: no Python edit and no config edit, only a
    GitHub-side group that already exists."""
    outcome = resolve([DYN, "dynamic-group-another-test-group", "another-label"], cfg, KNOWN_GROUPS)
    assert isinstance(outcome, Resolution)
    assert outcome.group.name == "another-test-group"
    assert outcome.group.max_runners == cfg.default_max_runners
    assert outcome.profile.name == cfg.default_profile


def test_arbitrary_group_names_all_route_when_known_to_github(cfg):
    for name in ("foo", "bar", "build-runners", "security-runners", "Weird.Name_1"):
        outcome = resolve([DYN, f"dynamic-group-{name}"], cfg, KNOWN_GROUPS)
        assert isinstance(outcome, Resolution), name
        assert outcome.group.name == name


def test_group_with_zero_capacity_is_disabled(cfg):
    outcome = resolve([DYN, "dynamic-group-example-disabled"], cfg, KNOWN_GROUPS)
    assert isinstance(outcome, Rejection)
    assert outcome.reason == "group_disabled"


# --- Case A: no group stated at all -----------------------------------------


def test_case_a_no_group_label_falls_back_to_github_default(cfg):
    """runs-on with no `group:` key at all still routes - to whichever group
    GitHub itself reports as default=True - with zero configuration."""
    outcome = resolve([DYN, "linux"], cfg, KNOWN_GROUPS)
    assert isinstance(outcome, Resolution)
    assert outcome.group.name == "Default"
    assert outcome.github_group_id == 1


def test_case_a_falls_back_to_configured_default_group_when_set(cfg):
    cfg2 = dataclasses.replace(cfg, default_group="example-build")
    outcome = resolve([DYN], cfg2, KNOWN_GROUPS)
    assert isinstance(outcome, Resolution)
    assert outcome.group.name == "example-build"


def test_case_a_rejected_when_no_default_group_exists_anywhere(cfg):
    outcome = resolve([DYN], cfg, {"example-build": {"id": 2, "default": False}})
    assert isinstance(outcome, Rejection)
    assert outcome.reason == "missing_group_label"


def test_case_a_follows_github_default_even_when_it_is_not_winfo_rg(cfg):
    """The whole point of discovery: whichever group GitHub flags default
    wins, even if that isn't the group this deployment's workflows usually
    target - no config edit, no redeploy, needed when GitHub's default
    changes."""
    known = {"winfo-rg": {"id": 4, "default": False}, "Default": {"id": 1, "default": True}}
    outcome = resolve([DYN], cfg, known)
    assert isinstance(outcome, Resolution)
    assert outcome.group.name == "Default"
    assert outcome.github_group_id == 1


def test_shipped_example_config_does_not_hardcode_a_default_group():
    """config/runners.example.yml must not pin default_group to any
    deployment's real group name - the whole point of discovery is that no
    file, Python or YAML, needs to name it."""
    example = Path(__file__).parent.parent.parent.parent / "config" / "runners.example.yml"
    cfg = load_platform_config(str(example), "/tmp/host")
    assert cfg.default_group == ""


# --- profile is resolved from group config, never from a label -------------


def test_profile_is_never_read_from_a_label(cfg):
    """A `dynamic-profile-x`-shaped label has no meaning; profile only ever
    comes from config/runners.yml's groups.<name>.profile."""
    outcome = resolve([DYN, "dynamic-group-example-build", "dynamic-profile-needs-nothing"], cfg, KNOWN_GROUPS)
    assert isinstance(outcome, Resolution)
    assert outcome.profile.name == "base"  # example-build's configured profile, unaffected by the label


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
    live = load_platform_config(str(Path(__file__).parent / "fixtures" / "runners.test.yml"), str(tmp_path))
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


# --- Tag-to-Profile and User-Facing Resolution Tests ---


def test_user_facing_tags_resolve_without_group_label(cfg):
    """User specifies only [self-hosted, winfo-runner] - resolves cleanly."""
    outcome = resolve(["self-hosted", "dynamic-runner"], cfg, KNOWN_GROUPS)
    assert isinstance(outcome, Resolution)
    assert outcome.group.name == "Default"
    assert outcome.profile.name == "base"


def test_missing_dynamic_tag_fails_safely(cfg):
    """When a job requests only unrelated tags, it fails closed with missing_dynamic_label."""
    outcome = resolve(["self-hosted", "unrelated-tag"], cfg, KNOWN_GROUPS)
    assert isinstance(outcome, Rejection)
    assert outcome.reason == "missing_dynamic_label"


def test_disabled_profile_is_skipped_and_fails_safely(cfg):
    """When a profile is disabled by the admin, requesting its tags fails closed."""
    from app.platform_config import Profile, PlatformConfig

    disabled_prof = Profile(
        name="disabled-profile",
        image="img:latest",
        runner_group="example-build",
        runner_tags=["disabled-tag"],
        is_active=False,
    )
    test_cfg = PlatformConfig(
        dynamic_label="dynamic-runner",
        group_prefix="dynamic-group-",
        default_group="",
        max_runners_total=10,
        default_max_runners=3,
        default_min_runners=0,
        default_profile="base",
        profiles={"base": cfg.profiles["base"], "disabled-profile": disabled_prof},
        groups=cfg.groups,
        credentials=cfg.credentials,
    )

    outcome = resolve(["self-hosted", "disabled-tag"], test_cfg, KNOWN_GROUPS)
    assert isinstance(outcome, Rejection)
    assert outcome.reason == "missing_dynamic_label"


def test_tag_to_profile_routes_to_custom_runner_group(cfg):
    """Admin-configured profile maps custom tags to a specific non-default runner group."""
    from app.platform_config import Profile, PlatformConfig

    custom_prof = Profile(
        name="k8s-profile",
        image="k8s-runner:latest",
        runner_group="example-build",
        runner_tags=["kubernetes", "helm"],
    )
    custom_cfg = PlatformConfig(
        dynamic_label="dynamic-runner",
        group_prefix="dynamic-group-",
        default_group="",
        max_runners_total=10,
        default_max_runners=3,
        default_min_runners=0,
        default_profile="base",
        profiles={"base": cfg.profiles["base"], "k8s-profile": custom_prof},
        groups=cfg.groups,
        credentials=cfg.credentials,
    )

    # Workflow requests only standard self-hosted tags: no group name, no dynamic-group-*
    outcome = resolve(["self-hosted", "kubernetes", "helm"], custom_cfg, KNOWN_GROUPS)
    assert isinstance(outcome, Resolution)
    assert outcome.group.name == "example-build"
    assert outcome.github_group_id == 2
    assert outcome.profile.name == "k8s-profile"


def test_ambiguous_tags_fail_closed(cfg):
    """When tags match multiple conflicting profiles with no single exact match, fail closed."""
    from app.platform_config import Profile, PlatformConfig

    prof1 = Profile(name="p1", image="img1", runner_group="example-build", runner_tags=["tag-a"])
    prof2 = Profile(name="p2", image="img2", runner_group="Default", runner_tags=["tag-a"])
    ambiguous_cfg = PlatformConfig(
        dynamic_label="dynamic-runner",
        group_prefix="dynamic-group-",
        default_group="",
        max_runners_total=10,
        default_max_runners=3,
        default_min_runners=0,
        default_profile="base",
        profiles={"p1": prof1, "p2": prof2},
        groups=cfg.groups,
        credentials=cfg.credentials,
    )

    outcome = resolve(["self-hosted", "tag-a"], ambiguous_cfg, KNOWN_GROUPS)
    assert isinstance(outcome, Rejection)
    assert outcome.reason == "ambiguous_profile_match"


