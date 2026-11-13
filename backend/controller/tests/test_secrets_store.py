import base64
import os

import pytest

from app import secrets_store as store


@pytest.fixture()
def key(monkeypatch):
    value = base64.b64encode(os.urandom(32)).decode()
    monkeypatch.setenv("APP_MASTER_KEY", value)
    return value


def test_round_trip_is_authenticated_and_bound_to_the_credential_name(key):
    sealed = store.encrypt(store.CREDENTIAL_CONTENT, "aws", "secret-material")
    assert sealed.startswith("enc:v1:") and "secret-material" not in sealed
    assert store.decrypt(store.CREDENTIAL_CONTENT, "aws", sealed) == "secret-material"
    with pytest.raises(store.SecretsError):
        store.decrypt(store.CREDENTIAL_CONTENT, "other", sealed)


def test_encryption_is_randomised_and_purposes_use_separate_keys(key):
    first = store.encrypt(store.CREDENTIAL_CONTENT, "aws", "same")
    assert first != store.encrypt(store.CREDENTIAL_CONTENT, "aws", "same")
    with pytest.raises(store.SecretsError):
        store.decrypt("another-purpose", "aws", first)


def test_a_tampered_or_wrong_key_value_is_refused(key, monkeypatch):
    sealed = store.encrypt(store.CREDENTIAL_CONTENT, "aws", "secret")
    blob = bytearray(base64.b64decode(sealed[len(store.PREFIX):]))
    blob[-1] ^= 1
    with pytest.raises(store.SecretsError):
        store.decrypt(store.CREDENTIAL_CONTENT, "aws", store.PREFIX + base64.b64encode(bytes(blob)).decode())
    monkeypatch.setenv("APP_MASTER_KEY", base64.b64encode(os.urandom(32)).decode())
    with pytest.raises(store.SecretsError):
        store.decrypt(store.CREDENTIAL_CONTENT, "aws", sealed)


def test_missing_or_weak_keys_fail_safely(monkeypatch):
    monkeypatch.delenv("APP_MASTER_KEY", raising=False)
    assert not store.configured()
    with pytest.raises(store.SecretsError):
        store.encrypt(store.CREDENTIAL_CONTENT, "aws", "x")
    monkeypatch.setenv("APP_MASTER_KEY", base64.b64encode(b"short").decode())
    assert not store.configured()
    monkeypatch.setenv("APP_MASTER_KEY", "not base64 !!")
    assert not store.configured()


def test_legacy_plaintext_is_returned_unchanged_without_a_key(monkeypatch):
    monkeypatch.delenv("APP_MASTER_KEY", raising=False)
    assert store.decrypt(store.CREDENTIAL_CONTENT, "aws", "plain legacy value") == "plain legacy value"
