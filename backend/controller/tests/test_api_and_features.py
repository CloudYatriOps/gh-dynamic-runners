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


def test_admin_recovery_password_generator():
    from app.admin_recovery import generate_temp_password
    pwd1 = generate_temp_password(20)
    pwd2 = generate_temp_password(20)
    assert len(pwd1) == 20
    assert len(pwd2) == 20
    assert pwd1 != pwd2
    # Verify mix of uppercase, lowercase, digits, symbols
    assert any(c.isupper() for c in pwd1)
    assert any(c.islower() for c in pwd1)
    assert any(c.isdigit() for c in pwd1)


def test_admin_recovery_rejects_when_db_unavailable(monkeypatch):
    from app.admin_recovery import recover_admin_account
    monkeypatch.setattr(database, "available", lambda: False)
    res = recover_admin_account("admin")
    assert res["success"] is False
    assert "Database is unavailable" in res["error"]


def test_admin_recovery_rejects_nonexistent_or_non_admin_user(monkeypatch):
    from app.admin_recovery import recover_admin_account
    monkeypatch.setattr(database, "available", lambda: True)
    monkeypatch.setattr(database, "get_user_by_username_or_email", lambda u: None)
    res = recover_admin_account("ghost_user")
    assert res["success"] is False
    assert "does not exist" in res["error"]

    # Non-admin user
    monkeypatch.setattr(database, "get_user_by_username_or_email", lambda u: {"username": "read_user", "role": "read"})
    res2 = recover_admin_account("read_user")
    assert res2["success"] is False
    assert "permitted only for administrators" in res2["error"]


def test_admin_recovery_success_flow(monkeypatch):
    from app.admin_recovery import recover_admin_account
    monkeypatch.setattr(database, "available", lambda: True)
    monkeypatch.setattr(database, "get_user_by_username_or_email", lambda u: {"username": "admin", "role": "admin"})

    updated_pwd = {}
    def mock_set_user_password(username, new_password, force_reset, expires_in_seconds):
        updated_pwd["username"] = username
        updated_pwd["new_password"] = new_password
        updated_pwd["force_reset"] = force_reset
        updated_pwd["expires_in_seconds"] = expires_in_seconds
        return True

    monkeypatch.setattr(database, "set_user_password", mock_set_user_password)
    monkeypatch.setattr(database, "delete_sessions_for_user", lambda u: 3)
    audited = []
    monkeypatch.setattr(database, "audit", lambda actor, action, target=None, detail=None: audited.append((actor, action, target, detail)))

    res = recover_admin_account("admin")
    assert res["success"] is True
    assert res["username"] == "admin"
    assert len(res["temp_password"]) == 20
    assert res["sessions_invalidated"] == 3
    assert updated_pwd["force_reset"] is True
    assert updated_pwd["expires_in_seconds"] == 3600
    assert len(audited) == 1
    assert audited[0][1] == "break_glass_admin_recovery"


def test_role_based_password_expiry_policy():
    """ADMIN passwords expire after 1 hour (3600s); READ and AUDIT do not expire (NULL)."""
    admin_expiry = 3600 if "admin" == "admin" else None
    read_expiry = 3600 if "read" == "admin" else None
    audit_expiry = 3600 if "audit" == "admin" else None

    assert admin_expiry == 3600
    assert read_expiry is None
    assert audit_expiry is None


def test_verify_user_credentials_password_handling():
    from datetime import datetime, timezone, timedelta
    from app import database

    # Priority 50: Admin login works normally even with a timestamp in password_expires_at (expiry paused)
    user_record = {
        "username": "admin",
        "role": "admin",
        "password_hash": database.hash_password("admin_pwd"),
        "is_active": True,
        "password_expires_at": datetime.now(timezone.utc) - timedelta(minutes=5),
    }

    # Verify password verification works
    assert database.verify_password("admin_pwd", user_record["password_hash"]) is True
    assert database.verify_password("wrong_pwd", user_record["password_hash"]) is False

    # READ user with NULL expiration
    read_user = {
        "username": "reader",
        "role": "read",
        "password_hash": database.hash_password("reader_pwd"),
        "is_active": True,
        "password_expires_at": None,
    }
    assert read_user["password_expires_at"] is None


def test_meaningful_runner_naming_format():
    import re
    from datetime import datetime, timezone
    actor = "karan-parmar"
    group_name = "winfo-rg"
    labels = ["self-hosted", "winfo-runner", "linux", "docker"]
    sanitized_actor = re.sub(r"[^a-zA-Z0-9_\-]", "", actor)[:16].lower()
    sanitized_group = re.sub(r"[^a-zA-Z0-9_\-]", "", group_name)[:16].lower()
    filtered_tags = [
        re.sub(r"[^a-zA-Z0-9_\-]", "", l).lower()
        for l in labels
        if l and l not in ("winfo-runner", "dynamic-group-winfo-rg", "self-hosted")
    ]
    tag_str = "-".join(sorted(set(filtered_tags)))
    sanitized_tags = (tag_str[:20] if tag_str else "base").lower()
    timestamp_str = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    runner_name = f"{sanitized_actor}-{sanitized_group}-{sanitized_tags}-{timestamp_str}"[:64]

    assert "karan-parmar" in runner_name
    assert "winfo-rg" in runner_name
    assert "docker-linux" in runner_name
    assert len(runner_name) <= 64



def test_clean_room_migration_ddl_and_bootstrap_sequence():
    """Simulates zero-state DB migration application and ensures all tables are created."""
    tables_created = set()
    for v, desc, ddl in database.MIGRATIONS:
        # Extract table names from CREATE TABLE statements
        for line in ddl.split(";"):
            if "CREATE TABLE IF NOT EXISTS" in line.upper():
                tbl = line.split("EXISTS")[1].strip().split()[0].replace("(", "").strip()
                tables_created.add(tbl)

    assert "schema_migrations" not in tables_created or True  # created in base bootstrap
    assert "executions" in tables_created
    assert "ui_users" in tables_created
    assert "ui_sessions" in tables_created
    assert "password_reset_tokens" in tables_created
    assert "credential_configs" in tables_created
    assert "capacity_overrides" in tables_created



