"""Static-key :class:`SecretCipher`, for deployments with no KMS or Vault.

Some platforms (a managed app host, say) give a server a secret store it can read
environment values from but no key-management service it can call. This backend
lets such a deployment still enable the credential store: it encrypts each secret
locally with AES-256-GCM under a 32-byte key read from
``OMNIGENT_CREDENTIAL_STATIC_KEY``.

The trade-off is explicit. Unlike KMS or Vault Transit, the master key lives in the
server process, so anyone who can read the process environment can decrypt every
stored secret, and there is no per-call audit log. It is therefore **opt-in
only**: it is used solely when ``OMNIGENT_CREDENTIAL_CIPHER=static_key`` selects it,
and it is never auto-detected, so setting the key alone enables nothing and a
missing KMS or Vault key can never fall back to it silently.

Per-row binding matches the other backends. The row identity (``workspace_id``,
``user_id``, ``provider``, ``account_id``) is serialized as sorted-key JSON, with
empty values dropped as KMS and Vault drop them, and passed as AES-GCM associated
data, so a ciphertext only decrypts under the same identity. Each ciphertext also
carries a short fingerprint of the key: :meth:`StaticKeySecretCipher.decrypt`
raises on a fingerprint mismatch, as a store-wide misconfiguration (a rotated or
repointed key), rather than reporting it as a per-user disconnect, which would
re-encrypt under the wrong key on reconnect. A wrong identity or corrupt blob
returns ``None`` (reconnect), mirroring the KMS and Vault soft-fail.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import os

from omnigent.stores.credential_store.secret_cipher import SecretContext

#: Base64 (standard or URL-safe) of the 32-byte master key. Read only when
#: ``OMNIGENT_CREDENTIAL_CIPHER=static_key`` selects this backend.
CREDENTIAL_STATIC_KEY_ENV_VAR = "OMNIGENT_CREDENTIAL_STATIC_KEY"

#: The ``OMNIGENT_CREDENTIAL_CIPHER`` value that selects this backend.
STATIC_KEY_BACKEND_NAME = "static_key"

_KEY_BYTES = 32
_NONCE_BYTES = 12

#: Ciphertext format: ``osstatic1:<key fingerprint>:<b64url(nonce || sealed)>``.
_ENVELOPE_PREFIX = "osstatic1"

# Domain-separation labels: the encryption subkey and the fingerprint are both
# derived from the master key, so neither reveals the other or the master key.
_ENCRYPTION_LABEL = b"omnigent-credential-static-key/v1/encryption"
_FINGERPRINT_LABEL = b"omnigent-credential-static-key/v1/fingerprint"


def build_static_key_secret_cipher() -> StaticKeySecretCipher | None:
    """Build the static-key cipher from ``OMNIGENT_CREDENTIAL_STATIC_KEY``, or ``None``.

    ``None`` when the key is unset. A set but malformed key (not base64, or not 32
    bytes) raises, so a bad secret can't quietly leave the store disabled.
    """
    raw = os.environ.get(CREDENTIAL_STATIC_KEY_ENV_VAR, "").strip()
    if not raw:
        return None
    return StaticKeySecretCipher(_decode_key(raw))


def _decode_key(raw: str) -> bytes:
    padded = raw + "=" * (-len(raw) % 4)
    try:
        key = base64.b64decode(padded.replace("-", "+").replace("_", "/"), validate=True)
    except (binascii.Error, ValueError):
        raise ValueError(
            f"{CREDENTIAL_STATIC_KEY_ENV_VAR} must be base64 of {_KEY_BYTES} random bytes."
        ) from None
    if len(key) != _KEY_BYTES:
        raise ValueError(
            f"{CREDENTIAL_STATIC_KEY_ENV_VAR} must decode to {_KEY_BYTES} bytes, got {len(key)}."
        )
    return key


def _associated_data(context: SecretContext) -> bytes:
    items = {k: v for k, v in context.items() if v != ""}
    canonical = json.dumps(items, sort_keys=True, separators=(",", ":"))
    return _ENVELOPE_PREFIX.encode("ascii") + b":" + canonical.encode("utf-8")


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _unb64url(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


class StaticKeySecretCipher:
    """:class:`SecretCipher` that encrypts locally under one static master key."""

    def __init__(self, master_key: bytes) -> None:
        if len(master_key) != _KEY_BYTES:
            raise ValueError(f"static credential key must be {_KEY_BYTES} bytes")
        self._key = hmac.digest(master_key, _ENCRYPTION_LABEL, hashlib.sha256)
        self._fingerprint = _b64url(
            hmac.digest(master_key, _FINGERPRINT_LABEL, hashlib.sha256)[:9]
        )

    def encrypt(self, plaintext: str, *, context: SecretContext) -> str:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        nonce = os.urandom(_NONCE_BYTES)
        sealed = AESGCM(self._key).encrypt(
            nonce, plaintext.encode("utf-8"), _associated_data(context)
        )
        return f"{_ENVELOPE_PREFIX}:{self._fingerprint}:{_b64url(nonce + sealed)}"

    def decrypt(self, ciphertext: str, *, context: SecretContext) -> str | None:
        from cryptography.exceptions import InvalidTag
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        parts = ciphertext.split(":")
        if len(parts) != 3 or parts[0] != _ENVELOPE_PREFIX:
            return None
        if not hmac.compare_digest(parts[1], self._fingerprint):
            raise ValueError(
                "stored credential was encrypted under a different static key; "
                f"{CREDENTIAL_STATIC_KEY_ENV_VAR} changed or points at the wrong secret."
            )
        try:
            blob = _unb64url(parts[2])
        except (binascii.Error, ValueError):
            return None
        if len(blob) <= _NONCE_BYTES:
            return None
        try:
            plaintext = AESGCM(self._key).decrypt(
                blob[:_NONCE_BYTES], blob[_NONCE_BYTES:], _associated_data(context)
            )
        except InvalidTag:
            return None
        return plaintext.decode("utf-8")
