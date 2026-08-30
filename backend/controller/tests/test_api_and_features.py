import json
import time
from datetime import datetime, timezone
import pytest
from app import database, runners
from app.platform_config import Credential, PlatformConfig, Profile, Group


def test_password_hashing_and_verification():
    pwd = "SuperSecretPassword123!"
    hashed = database.hash_password(pwd)
    assert hashed.startswith("pbkdf2:sha256:100000$")
    assert database.verify_password(pwd, hashed) is True
    assert database.verify_password("wrong", hashed) is False
    assert database.verify_password("", hashed) is False


def test_token_hashing():
    raw_token = "secure-random-reset-token-xyz"
    hashed = database.hash_token(raw_token)
    assert len(hashed) == 64  # SHA-256 hex
    assert hashed == database.hash_token(raw_token)
    assert hashed != database.hash_token("different-token")


def test_effective_capacity():
    assert runners.effective_total_max(10) == 10
    assert runners.effective_max("winfo-rg", 5) == 5


def test_effective_credentials_merging():
    base = {
        "git": Credential(name="git", source="/tmp/git", target="/home/runner/.gitconfig")
    }
    effective = runners.effective_credentials(base)
    assert "git" in effective
    assert effective["git"].target == "/home/runner/.gitconfig"


def test_mailer_unconfigured_error():
    from app import mailer
    # When SMTP_HOST is unset, send_email fails safely without throwing exceptions or logging credentials
    success, err = mailer.send_email("test@example.com", "Test", "Content")
    assert success is False
    assert "SMTP is not configured" in (err or "")


def test_redact_utility():
    from app.redact import redact
    raw_data = {
        "user": "karan",
        "secret": "my-secret-key",
        "token": "ghp_1234567890abcdef",
        "password": "plaintext_password",
    }
    redacted = redact(raw_data)
    assert redacted["user"] == "karan"
    assert redacted["token"] == "***REDACTED***"
    assert redacted["password"] == "***REDACTED***"


def test_has_admin_users_logic():
    # When database is not available/configured in mock test env, defaults safely
    res = database.has_admin_users()
    assert isinstance(res, bool)


def test_migrations_list_structure():
    # Verify all migration tuples are ordered, non-empty, and unique
    versions = [m[0] for m in database.MIGRATIONS]
    assert versions == sorted(versions)
    assert len(versions) == len(set(versions))
    for v, desc, ddl in database.MIGRATIONS:
        assert isinstance(v, int) and v > 0
        assert isinstance(desc, str) and len(desc) > 0
        assert isinstance(ddl, str) and len(ddl.strip()) > 0


def test_multi_group_isolation_and_routing():
    from app.routing import resolve, Resolution, Rejection
    cfg = PlatformConfig(
        dynamic_label="dynamic-runner",
        group_prefix="dynamic-group-",
        default_group="",
        max_runners_total=20,
        default_max_runners=5,
        default_min_runners=0,
        default_profile="base",
        profiles={"base": Profile(name="base", image="test-image:latest")},
        groups={
            "group-a": Group(name="group-a", max_runners=5, min_runners=0, profile="base"),
            "group-b": Group(name="group-b", max_runners=2, min_runners=0, profile="base"),
        },
        credentials={},
    )
    known = {
        "Default": {"id": 1, "default": True},
        "group-a": {"id": 10, "default": False},
        "group-b": {"id": 20, "default": False},
    }

    # Job A targeting group-a
    res_a = resolve(["dynamic-runner", "dynamic-group-group-a"], cfg, known)
    assert isinstance(res_a, Resolution)
    assert res_a.group.name == "group-a"
    assert res_a.github_group_id == 10

    # Job B targeting group-b
    res_b = resolve(["dynamic-runner", "dynamic-group-group-b"], cfg, known)
    assert isinstance(res_b, Resolution)
    assert res_b.group.name == "group-b"
    assert res_b.github_group_id == 20

    # Unknown group rejected
    res_unknown = resolve(["dynamic-runner", "dynamic-group-nonexistent"], cfg, known)
    assert isinstance(res_unknown, Rejection)
    assert res_unknown.reason == "unknown_runner_group"
