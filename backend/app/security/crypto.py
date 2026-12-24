"""AES-256-GCM envelope helpers for vendor bank account ciphertext (D-025)."""

import base64
import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

NONCE_BYTES = 12
KEY_BYTES = 32
_DEV_FALLBACK_KEY = b"proofrail-dev-aes-256-gcm-key!!!"


class AccountEncryptionError(ValueError):
    """Raised when account encryption key material or ciphertext is invalid."""


def resolve_aes_key(
    encoded_key: str | None,
    *,
    app_env: str = "dev",
    allow_dev_fallback: bool = True,
) -> bytes:
    """Decode a 32-byte base64 AES-256-GCM key; required outside dev/test."""
    if encoded_key:
        try:
            raw = base64.b64decode(encoded_key.strip(), validate=True)
        except Exception as exc:
            raise AccountEncryptionError("account_enc_key must be valid base64.") from exc
        if len(raw) != KEY_BYTES:
            raise AccountEncryptionError("account_enc_key must decode to exactly 32 bytes.")
        return raw
    if allow_dev_fallback and app_env in ("dev", "test"):
        return _DEV_FALLBACK_KEY
    raise AccountEncryptionError("account_enc_key is required outside dev.")


def encrypt_account_number(account_number: str, key: bytes) -> bytes:
    """Encrypt plaintext account number with AES-256-GCM (nonce || ciphertext+tag)."""
    if len(key) != KEY_BYTES:
        raise AccountEncryptionError("AES-256-GCM key must be 32 bytes.")
    nonce = os.urandom(NONCE_BYTES)
    cipher = AESGCM(key)
    ct = cipher.encrypt(nonce, account_number.strip().encode("utf-8"), None)
    return nonce + ct


def decrypt_account_number(payload: bytes, key: bytes) -> str:
    """Decrypt AES-256-GCM payload; fails closed on tamper, truncation, or bad key."""
    if len(key) != KEY_BYTES:
        raise AccountEncryptionError("AES-256-GCM key must be 32 bytes.")
    if len(payload) <= NONCE_BYTES:
        raise AccountEncryptionError("Encrypted account payload is truncated.")
    nonce = payload[:NONCE_BYTES]
    ct = payload[NONCE_BYTES:]
    cipher = AESGCM(key)
    try:
        pt = cipher.decrypt(nonce, ct, None)
    except InvalidTag as exc:
        raise AccountEncryptionError("Account ciphertext authentication failed.") from exc
    return pt.decode("utf-8")
