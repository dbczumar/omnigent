"""Tests for the opt-in static-key credential cipher and its selection."""

from __future__ import annotations

import base64
import logging

import pytest
import sqlalchemy as sa

from omnigent.db.utils import get_or_create_engine
from omnigent.stores.credential_store import CredentialStore
from omnigent.stores.credential_store.secret_cipher import (
    CREDENTIAL_CIPHER_ENV_VAR,
    CREDENTIAL_KMS_KEY_ENV_VAR,
    build_secret_cipher,
)
from omnigent.stores.credential_store.static_key_cipher import (
    CREDENTIAL_STATIC_KEY_ENV_VAR,
    StaticKeySecretCipher,
    build_static_key_secret_cipher,
)
from omnigent.stores.credential_store.vault_cipher import CREDENTIAL_VAULT_KEY_ENV_VAR

CTX_ALICE = {"workspace_id": "0", "user_id": "alice", "provider": "databricks", "account_id": ""}
CTX_BOB = {"workspace_id": "0", "user_id": "bob", "provider": "databricks", "account_id": ""}

KEY = bytes(range(32))
OTHER_KEY = bytes(range(1, 33))


@pytest.fixture
def cipher() -> StaticKeySecretCipher:
    return StaticKeySecretCipher(KEY)


def _clear_backend_env(mp: pytest.MonkeyPatch) -> None:
    for var in (
        CREDENTIAL_CIPHER_ENV_VAR,
        CREDENTIAL_KMS_KEY_ENV_VAR,
        CREDENTIAL_VAULT_KEY_ENV_VAR,
        CREDENTIAL_STATIC_KEY_ENV_VAR,
    ):
        mp.delenv(var, raising=False)


def test_round_trip_and_fresh_nonce(cipher: StaticKeySecretCipher) -> None:
    secret = '{"access_token": "tok-\u00e9", "refresh_token": "r"}'
    first = cipher.encrypt(secret, context=CTX_ALICE)
    second = cipher.encrypt(secret, context=CTX_ALICE)
    assert first != second
    assert secret not in first
    assert cipher.decrypt(first, context=CTX_ALICE) == secret
    assert cipher.decrypt(second, context=CTX_ALICE) == secret


def test_large_secret_round_trips(cipher: StaticKeySecretCipher) -> None:
    secret = "x" * 100_000
    assert cipher.decrypt(cipher.encrypt(secret, context=CTX_ALICE), context=CTX_ALICE) == secret


def test_other_identity_cannot_decrypt(cipher: StaticKeySecretCipher) -> None:
    ct = cipher.encrypt("alice-secret", context=CTX_ALICE)
    assert cipher.decrypt(ct, context=CTX_BOB) is None
    named = dict(CTX_ALICE, account_id="work")
    assert cipher.decrypt(ct, context=named) is None


def test_empty_account_binds_like_an_absent_one(cipher: StaticKeySecretCipher) -> None:
    ct = cipher.encrypt("s", context=CTX_ALICE)
    without_account = {k: v for k, v in CTX_ALICE.items() if k != "account_id"}
    assert cipher.decrypt(ct, context=without_account) == "s"


def test_tampered_or_malformed_ciphertext_reads_as_reconnect(
    cipher: StaticKeySecretCipher,
) -> None:
    ct = cipher.encrypt("s", context=CTX_ALICE)
    prefix, fingerprint, body = ct.split(":")
    flipped = body[:-2] + ("A" if body[-2] != "A" else "B") + body[-1]
    assert cipher.decrypt(f"{prefix}:{fingerprint}:{flipped}", context=CTX_ALICE) is None
    assert cipher.decrypt(f"{prefix}:{fingerprint}:", context=CTX_ALICE) is None
    assert cipher.decrypt(f"{prefix}:{fingerprint}:!!!", context=CTX_ALICE) is None
    assert cipher.decrypt("not-ours", context=CTX_ALICE) is None
    assert cipher.decrypt("osvault:a:b", context=CTX_ALICE) is None


def test_changed_key_raises_instead_of_reading_as_reconnect(
    cipher: StaticKeySecretCipher,
) -> None:
    ct = cipher.encrypt("s", context=CTX_ALICE)
    with pytest.raises(ValueError, match="different static key"):
        StaticKeySecretCipher(OTHER_KEY).decrypt(ct, context=CTX_ALICE)


def test_ciphertext_does_not_reveal_the_key(cipher: StaticKeySecretCipher) -> None:
    ct = cipher.encrypt("s", context=CTX_ALICE)
    for encoded in (base64.b64encode(KEY), base64.urlsafe_b64encode(KEY).rstrip(b"=")):
        assert encoded.decode() not in ct


def test_builder_reads_standard_and_url_safe_base64(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_backend_env(monkeypatch)
    assert build_static_key_secret_cipher() is None
    ct = StaticKeySecretCipher(KEY).encrypt("s", context=CTX_ALICE)
    for encoded in (
        base64.b64encode(KEY).decode(),
        base64.urlsafe_b64encode(KEY).decode().rstrip("="),
    ):
        monkeypatch.setenv(CREDENTIAL_STATIC_KEY_ENV_VAR, f"  {encoded}\n")
        built = build_static_key_secret_cipher()
        assert built is not None
        assert built.decrypt(ct, context=CTX_ALICE) == "s"


@pytest.mark.parametrize(
    "value",
    [
        "not base64 at all!",
        base64.b64encode(b"\x01" * 16).decode(),
        base64.b64encode(b"").decode() + "A",
    ],
    ids=["not-base64", "too-short", "invalid-length"],
)
def test_builder_rejects_a_malformed_key(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    _clear_backend_env(monkeypatch)
    monkeypatch.setenv(CREDENTIAL_STATIC_KEY_ENV_VAR, value)
    with pytest.raises(ValueError, match=CREDENTIAL_STATIC_KEY_ENV_VAR):
        build_static_key_secret_cipher()


def test_constructor_rejects_a_short_key() -> None:
    with pytest.raises(ValueError):
        StaticKeySecretCipher(b"short")


def test_selected_explicitly(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_backend_env(monkeypatch)
    monkeypatch.setenv(CREDENTIAL_CIPHER_ENV_VAR, "static_key")
    monkeypatch.setenv(CREDENTIAL_STATIC_KEY_ENV_VAR, base64.b64encode(KEY).decode())
    assert isinstance(build_secret_cipher(), StaticKeySecretCipher)


def test_selected_without_its_key_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_backend_env(monkeypatch)
    monkeypatch.setenv(CREDENTIAL_CIPHER_ENV_VAR, "static_key")
    with pytest.raises(ValueError):
        build_secret_cipher()


def test_key_alone_is_never_auto_detected(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_backend_env(monkeypatch)
    monkeypatch.setenv(CREDENTIAL_STATIC_KEY_ENV_VAR, base64.b64encode(KEY).decode())
    assert build_secret_cipher() is None
    monkeypatch.setenv(CREDENTIAL_VAULT_KEY_ENV_VAR, "omnigent-cred")
    assert not isinstance(build_secret_cipher(), StaticKeySecretCipher)


def test_selector_wins_over_other_configured_backends(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_backend_env(monkeypatch)
    monkeypatch.setenv(CREDENTIAL_CIPHER_ENV_VAR, " Static_Key ")
    monkeypatch.setenv(CREDENTIAL_STATIC_KEY_ENV_VAR, base64.b64encode(KEY).decode())
    monkeypatch.setenv(CREDENTIAL_VAULT_KEY_ENV_VAR, "omnigent-cred")
    assert isinstance(build_secret_cipher(), StaticKeySecretCipher)


def test_key_without_selector_warns_with_the_fix(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _clear_backend_env(monkeypatch)
    monkeypatch.setenv(CREDENTIAL_STATIC_KEY_ENV_VAR, base64.b64encode(KEY).decode())
    with caplog.at_level(logging.WARNING):
        assert build_secret_cipher() is None
    assert f"{CREDENTIAL_CIPHER_ENV_VAR}=static_key" in caplog.text


def test_corrupted_fingerprint_raises(cipher: StaticKeySecretCipher) -> None:
    prefix, _fingerprint, body = cipher.encrypt("s3cret", context=CTX_ALICE).split(":")
    with pytest.raises(ValueError):
        cipher.decrypt(f"{prefix}:AAAAAAAAAAAA:{body}", context=CTX_ALICE)


def test_unknown_selector_lists_static_key(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_backend_env(monkeypatch)
    monkeypatch.setenv(CREDENTIAL_CIPHER_ENV_VAR, "bogus")
    with pytest.raises(ValueError, match="static_key"):
        build_secret_cipher()


def test_credential_store_round_trip_keeps_plaintext_out_of_the_row(db_uri: str) -> None:
    store = CredentialStore(db_uri, StaticKeySecretCipher(KEY))
    store.upsert("alice", "databricks", secret={"access_token": "dapi-leak-check"}, metadata={})
    with get_or_create_engine(db_uri).connect() as conn:
        stored = conn.execute(sa.text("SELECT secret_enc FROM connections")).scalar_one()
    assert "dapi-leak-check" not in stored
    full = store.get("alice", "databricks", with_secret=True)
    assert full is not None and full.secret == {"access_token": "dapi-leak-check"}
    with pytest.raises(ValueError, match="different static key"):
        CredentialStore(db_uri, StaticKeySecretCipher(OTHER_KEY)).get(
            "alice", "databricks", with_secret=True
        )
