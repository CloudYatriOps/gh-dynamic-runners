import hashlib
import hmac
import os

os.environ.setdefault("GITHUB_ORG", "test-org")
os.environ.setdefault("GITHUB_ORG_URL", "https://github.com/test-org")
os.environ.setdefault("WEBHOOK_SECRET", "secret")
os.environ.setdefault("AUTH_MODE", "pat")
os.environ.setdefault("GITHUB_PAT", "test")
# Keep import side-effect free: no metrics port bound, no reaper thread, no Docker.
os.environ.setdefault("CONTROLLER_START_BACKGROUND", "0")

from app.config import csv_map
from app.webhook import verify_signature


def test_csv_map():
    assert csv_map("a=x,b=y") == {"a": "x", "b": "y"}


def test_signature():
    body = b"{}"
    sig = "sha256=" + hmac.new(b"secret", body, hashlib.sha256).hexdigest()
    assert verify_signature(body, sig)
    assert not verify_signature(body, "sha256=bad")
