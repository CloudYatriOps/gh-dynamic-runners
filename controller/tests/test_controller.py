import hashlib
import hmac
import os

os.environ.setdefault("GITHUB_ORG", "test-org")
os.environ.setdefault("GITHUB_ORG_URL", "https://github.com/test-org")
os.environ.setdefault("WEBHOOK_SECRET", "secret")
os.environ.setdefault("AUTH_MODE", "pat")
os.environ.setdefault("GITHUB_PAT", "test")

from app.main import csv_map, verify_signature


def test_csv_map():
    assert csv_map("a=x,b=y") == {"a": "x", "b": "y"}


def test_signature():
    body = b"{}"
    sig = "sha256=" + hmac.new(b"secret", body, hashlib.sha256).hexdigest()
    assert verify_signature(body, sig)
    assert not verify_signature(body, "sha256=bad")
