"""Secret redaction for anything that might reach a log or an API response.

Applied server-side. The frontend is never trusted to hide a secret.
"""
import re
from typing import Any

PLACEHOLDER = "***REDACTED***"

# Key names whose value is always replaced, matched case-insensitively as a
# substring so runner_token, GITHUB_APP_PRIVATE_KEY, db_password all hit.
_SECRET_KEY_HINTS = (
    "token", "secret", "password", "passwd", "private_key", "privatekey",
    "credential", "authorization", "api_key", "apikey", "access_key",
    "session", "cookie", "signature",
)

# Value shapes worth catching even under an innocent-looking key.
_VALUE_PATTERNS = (
    # PEM blocks (private keys of any flavour), including the body.
    re.compile(r"-----BEGIN[^-]*PRIVATE KEY-----.*?-----END[^-]*PRIVATE KEY-----", re.DOTALL),
    # GitHub tokens: ghp_/gho_/ghu_/ghs_/ghr_ + 36+, and App JWTs.
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
    # AWS access key IDs and long secret-shaped values.
    re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    # JWTs (App tokens, OIDC).
    re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"),
    # x-hub-signature style hex digests.
    re.compile(r"\bsha256=[a-f0-9]{64}\b"),
)


def redact_text(value: str) -> str:
    if not value:
        return value
    for pattern in _VALUE_PATTERNS:
        value = pattern.sub(PLACEHOLDER, value)
    return value


def _is_secret_key(key: str) -> bool:
    lowered = key.lower()
    return any(hint in lowered for hint in _SECRET_KEY_HINTS)


def redact(value: Any, _depth: int = 0) -> Any:
    """Recursively redact secrets from dicts/lists/strings.

    Depth-capped so a pathological payload cannot cause unbounded recursion.
    """
    if _depth > 12:
        return value
    if isinstance(value, dict):
        return {
            k: (PLACEHOLDER if _is_secret_key(str(k)) else redact(v, _depth + 1))
            for k, v in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [redact(v, _depth + 1) for v in value]
    if isinstance(value, str):
        return redact_text(value)
    return value
