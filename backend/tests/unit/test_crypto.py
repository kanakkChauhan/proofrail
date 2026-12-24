"""Unit tests for D-025 AES-256-GCM account encryption helpers."""

import base64
import os

import pytest

from app.security.crypto import (
    AccountEncryptionError,
    decrypt_account_number,
    encrypt_account_number,
    resolve_aes_key,
)


def test_aes_256_gcm_roundtrip_and_tamper_fails() -> None:
    raw_key = os.urandom(32)
    b64_key = base64.b64encode(raw_key).decode("ascii")
    key = resolve_aes_key(b64_key, app_env="prod", allow_dev_fallback=False)

    acct = "987654321098"
    ct = encrypt_account_number(acct, key)
    assert acct.encode("utf-8") not in ct
    assert decrypt_account_number(ct, key) == acct

    # Flip one bit in ciphertext/tag -> fails closed
    tampered = bytearray(ct)
    tampered[-1] ^= 0x01
    with pytest.raises(AccountEncryptionError):
        decrypt_account_number(bytes(tampered), key)

    # Wrong key fails closed
    with pytest.raises(AccountEncryptionError):
        decrypt_account_number(ct, os.urandom(32))


def test_account_enc_key_required_outside_dev() -> None:
    with pytest.raises(AccountEncryptionError):
        resolve_aes_key(None, app_env="prod", allow_dev_fallback=True)
    with pytest.raises(AccountEncryptionError):
        resolve_aes_key(base64.b64encode(b"short").decode("ascii"), app_env="dev")
