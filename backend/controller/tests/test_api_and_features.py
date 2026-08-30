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


def test_effective_capacity():
    # Test effective_total_max defaults to config when no override
    assert runners.effective_total_max(10) == 10
    assert runners.effective_max("winfo-rg", 5) == 5


def test_effective_credentials_merging():
    base = {
        "git": Credential(name="git", source="/tmp/git", target="/home/runner/.gitconfig")
    }
    effective = runners.effective_credentials(base)
    assert "git" in effective
    assert effective["git"].target == "/home/runner/.gitconfig"
