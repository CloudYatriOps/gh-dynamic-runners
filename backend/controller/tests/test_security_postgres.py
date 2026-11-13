import base64
import os
import uuid

import psycopg
import pytest

from app import database as db
from app import platform_config

ADMIN_URL = os.getenv("TEST_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(not ADMIN_URL, reason="TEST_DATABASE_URL is not set")


@pytest.fixture()
def migrated(monkeypatch):
    name = f"sec_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(ADMIN_URL, autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{name}"')
    monkeypatch.setenv("DATABASE_URL", ADMIN_URL.rsplit("/", 1)[0] + "/" + name)
    monkeypatch.setenv("APP_MASTER_KEY", base64.b64encode(os.urandom(32)).decode())
    platform_config.reset_for_tests()
    monkeypatch.setattr(db, "_pool", None)
    db.migrate()
    yield
    if db._pool is not None:
        db._pool.close()
    platform_config.reset_for_tests()
    with psycopg.connect(ADMIN_URL, autocommit=True) as conn:
        conn.execute(f'DROP DATABASE "{name}" WITH (FORCE)')


def scalar(sql, args=()):
    with db.cursor() as cur:
        cur.execute(sql, args)
        return list(cur.fetchone().values())[0]


def test_sessions_are_stored_only_as_a_hash_and_still_authenticate(migrated):
    session = db.create_session("alice", ttl_seconds=60)
    raw = session["session_token"]
    assert scalar("SELECT COUNT(*) FROM ui_sessions WHERE session_token = %s", (raw,)) == 0
    assert scalar("SELECT session_token FROM ui_sessions") == db.hash_token(raw)
    assert db.get_session(raw)["username"] == "alice"
    assert db.get_session(db.hash_token(raw)) is None
    db.delete_session(raw)
    assert db.get_session(raw) is None


def test_expired_sessions_are_rejected_and_other_sessions_survive_revocation(migrated):
    keep = db.create_session("bob", ttl_seconds=60)["session_token"]
    drop = db.create_session("bob", ttl_seconds=60)["session_token"]
    assert db.delete_sessions_for_user("bob", except_token=keep) == 1
    assert db.get_session(keep) and db.get_session(drop) is None
    old = db.create_session("carol", ttl_seconds=-5)["session_token"]
    assert db.get_session(old) is None


def test_migration_hashes_sessions_that_existed_before_it(migrated):
    legacy = "a" * 64
    with db.cursor(commit=True) as cur:
        cur.execute("INSERT INTO ui_sessions (session_token, username, created_at, expires_at) VALUES (%s, 'dave', now(), now() + interval '1 hour')", (legacy,))
        cur.execute("DELETE FROM schema_migrations WHERE version = 23")
        cur.execute("UPDATE ui_sessions SET session_token = %s WHERE username = 'dave'", (legacy,))
    db.migrate()
    assert db.get_session(legacy)["username"] == "dave"


def test_login_throttle_is_per_account_and_address_and_expires(migrated):
    assert db.login_retry_after("eve", "10.0.0.1") == 0
    for _ in range(db.LOGIN_PAIR_LIMIT):
        db.record_login_failure("Eve", "10.0.0.1")
    assert db.login_retry_after("eve", "10.0.0.1") > 0
    assert db.login_retry_after("eve", "10.0.0.2") == 0
    assert db.login_retry_after("frank", "10.0.0.1") == 0
    db.clear_login_failures("eve", "10.0.0.1")
    assert db.login_retry_after("eve", "10.0.0.1") == 0
    for _ in range(db.LOGIN_PAIR_LIMIT):
        db.record_login_failure("eve", "10.0.0.1")
    with db.cursor(commit=True) as cur:
        cur.execute("UPDATE login_attempts SET attempted_at = now() - interval '20 minutes'")
    assert db.login_retry_after("eve", "10.0.0.1") == 0


def test_one_address_spraying_many_accounts_is_throttled(migrated):
    for index in range(db.LOGIN_IP_LIMIT):
        db.record_login_failure(f"user{index}", "10.9.9.9")
    assert db.login_retry_after("someone-new", "10.9.9.9") > 0
    assert db.login_retry_after("someone-new", "10.9.9.8") == 0


def test_credential_content_is_encrypted_at_rest_and_never_returned_by_the_list(migrated):
    db.upsert_credential_config("aws", "/home/runner/.credentials/aws", "/home/runner/.aws/credentials", content="aws_secret_access_key=abc123")
    stored = scalar("SELECT content FROM credential_configs WHERE name = 'aws'")
    assert stored.startswith("enc:v1:") and "abc123" not in stored
    assert db.get_credential_config("aws", include_secret=True)["content"] == "aws_secret_access_key=abc123"
    assert "content" not in db.get_credential_config("aws") and "content" not in db.list_credential_configs()[0]
    db.upsert_credential_config("aws", "/home/runner/.credentials/aws", "/home/runner/.aws/credentials", keep_content=True, mode="ro")
    assert db.get_credential_config("aws", include_secret=True)["content"] == "aws_secret_access_key=abc123"


def test_existing_plaintext_credentials_are_converted_not_lost(migrated):
    with db.cursor(commit=True) as cur:
        cur.execute("INSERT INTO credential_configs (name, source, target, mode, env, is_active, content, updated_at) VALUES ('legacy', '/x', '/y', 'ro', '{}'::jsonb, TRUE, 'old plaintext', now())")
    assert db.encrypt_stored_credentials() == {"encrypted": 1, "plaintext_remaining": 0}
    assert scalar("SELECT content FROM credential_configs WHERE name = 'legacy'").startswith("enc:v1:")
    assert db.get_credential_config("legacy", include_secret=True)["content"] == "old plaintext"
    assert db.encrypt_stored_credentials() == {"encrypted": 0, "plaintext_remaining": 0}


def test_without_a_key_plaintext_is_kept_and_new_content_is_refused(migrated, monkeypatch):
    with db.cursor(commit=True) as cur:
        cur.execute("INSERT INTO credential_configs (name, source, target, mode, env, is_active, content, updated_at) VALUES ('legacy', '/x', '/y', 'ro', '{}'::jsonb, TRUE, 'old plaintext', now())")
    monkeypatch.delenv("APP_MASTER_KEY")
    assert db.encrypt_stored_credentials() == {"encrypted": 0, "plaintext_remaining": 1}
    assert scalar("SELECT content FROM credential_configs WHERE name = 'legacy'") == "old plaintext"
    with pytest.raises(db.secrets_store.SecretsError):
        db.upsert_credential_config("new", "/x", "/y", content="secret")
    assert scalar("SELECT COUNT(*) FROM credential_configs WHERE name = 'new'") == 0


def test_initial_admin_is_seeded_once_with_a_forced_password_change(migrated, monkeypatch):
    monkeypatch.setenv("INITIAL_ADMIN_PASSWORD", "a-long-initial-password")
    monkeypatch.setenv("INITIAL_ADMIN_EMAIL", "owner@example.com")
    assert db.seed_initial_admin() is True
    assert db.seed_initial_admin() is False
    ok, user, _ = db.verify_user_credentials("admin", "a-long-initial-password")
    assert ok and user["role"] == "admin" and user["force_reset"] is True
    assert scalar("SELECT COUNT(*) FROM ui_users") == 1


def test_a_short_initial_admin_password_is_refused(migrated, monkeypatch):
    monkeypatch.setenv("INITIAL_ADMIN_PASSWORD", "short")
    assert db.seed_initial_admin() is False
    assert not db.has_admin_users()
