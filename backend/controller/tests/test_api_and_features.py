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
