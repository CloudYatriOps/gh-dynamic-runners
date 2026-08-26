"""Webhook signature verification and secret redaction.

Both are security controls, so they get real negative cases, not smoke tests.
"""
import hashlib
import hmac

from app.redact import PLACEHOLDER, redact, redact_text
from app.webhook import verify_signature

SECRET = "test-webhook-secret"


def sign(body: bytes, secret: str = SECRET) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def test_valid_signature_accepted():
    body = b'{"action":"queued"}'
    assert verify_signature(body, sign(body), SECRET)


def test_tampered_body_rejected():
    body = b'{"action":"queued"}'
    signature = sign(body)
    assert not verify_signature(b'{"action":"completed"}', signature, SECRET)


def test_wrong_secret_rejected():
    body = b"{}"
    assert not verify_signature(body, sign(body, "other-secret"), SECRET)


def test_missing_and_malformed_signature_rejected():
    body = b"{}"
    assert not verify_signature(body, "", SECRET)
    assert not verify_signature(body, "garbage", SECRET)
    assert not verify_signature(body, "sha256=", SECRET)


# --- redaction -------------------------------------------------------------


def test_secret_keys_are_redacted_by_name():
    payload = {
        "runner_token": "abc123",
        "webhook_secret": "s3cret",
        "db_password": "hunter2",
        "GITHUB_APP_PRIVATE_KEY": "-----BEGIN RSA PRIVATE KEY-----x",
        "group": "example-build",
    }
    out = redact(payload)
    assert out["runner_token"] == PLACEHOLDER
    assert out["webhook_secret"] == PLACEHOLDER
    assert out["db_password"] == PLACEHOLDER
    assert out["GITHUB_APP_PRIVATE_KEY"] == PLACEHOLDER
    # Non-secret fields survive, otherwise logs become useless.
    assert out["group"] == "example-build"


def test_token_shapes_redacted_even_under_innocent_keys():
    assert PLACEHOLDER in redact_text("found ghp_" + "a" * 36 + " in output")
    assert PLACEHOLDER in redact_text("AKIAIOSFODNN7EXAMPLE")
    assert PLACEHOLDER in redact_text("eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJhYmMifQ.c2lnbmF0dXJl")
    assert PLACEHOLDER in redact_text("sha256=" + "a" * 64)


def test_pem_block_redacted_including_body():
    pem = (
        "-----BEGIN RSA PRIVATE KEY-----\n"
        "MIIEowIBAAKCAQEAsecretkeymaterialhere\n"
        "-----END RSA PRIVATE KEY-----"
    )
    out = redact_text(f"leaked: {pem} end")
    assert "secretkeymaterial" not in out
    assert PLACEHOLDER in out


def test_redaction_recurses_and_is_depth_capped():
    nested = {"a": {"b": {"c": {"token": "x"}}}, "list": [{"password": "y"}]}
    out = redact(nested)
    assert out["a"]["b"]["c"]["token"] == PLACEHOLDER
    assert out["list"][0]["password"] == PLACEHOLDER

    # Deeply nested input must terminate rather than blow the stack.
    deep = current = {}
    for _ in range(50):
        current["next"] = {}
        current = current["next"]
    redact(deep)
