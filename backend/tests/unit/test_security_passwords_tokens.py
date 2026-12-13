"""Unit tests for Argon2id password handling and opaque token helpers."""

from uuid import uuid4

from argon2 import PasswordHasher

from app.domain.auth import parse_session_cookie
from app.security.passwords import PasswordService
from app.security.tokens import generate_token, hash_bucket_key, hash_token, verify_token

# Cheap parameters, test-only. Production uses the library defaults.
FAST = PasswordHasher(time_cost=1, memory_cost=8192, parallelism=1)
SAMPLE = "synthetic-sample-value"


def test_hash_is_argon2id_and_verifies() -> None:
    service = PasswordService(FAST)
    encoded = service.hash_password(SAMPLE)
    assert encoded.startswith("$argon2id$")
    assert service.verify(encoded, SAMPLE) is True


def test_wrong_password_is_rejected() -> None:
    service = PasswordService(FAST)
    encoded = service.hash_password(SAMPLE)
    assert service.verify(encoded, SAMPLE + "x") is False


def test_unparseable_stored_hash_returns_false_not_raises() -> None:
    service = PasswordService(FAST)
    assert service.verify("fake_argon2id_hash_placeholder", SAMPLE) is False
    assert service.verify("", SAMPLE) is False


def test_hashes_are_salted() -> None:
    service = PasswordService(FAST)
    assert service.hash_password(SAMPLE) != service.hash_password(SAMPLE)


def test_verify_dummy_does_not_raise() -> None:
    PasswordService(FAST).verify_dummy(SAMPLE)


def test_needs_rehash_detects_weaker_parameters() -> None:
    weak = PasswordService(FAST).hash_password(SAMPLE)
    stronger = PasswordService(PasswordHasher(time_cost=2, memory_cost=8192, parallelism=1))
    assert stronger.needs_rehash(weak) is True
    assert PasswordService(FAST).needs_rehash(weak) is False
    assert stronger.needs_rehash("not-a-hash") is True


def test_generated_tokens_are_unique_and_cookie_compatible() -> None:
    first, second = generate_token(), generate_token()
    assert first != second
    assert len(first) == 43
    assert parse_session_cookie(f"{uuid4()}.{first}") is not None


def test_token_hash_is_32_bytes_and_deterministic() -> None:
    token = generate_token()
    assert len(hash_token(token)) == 32
    assert hash_token(token) == hash_token(token)


def test_verify_token_accepts_match_and_rejects_mismatch() -> None:
    token = generate_token()
    stored = hash_token(token)
    assert verify_token(token, stored) is True
    assert verify_token(generate_token(), stored) is False


def test_bucket_key_is_hex_digest_without_raw_value() -> None:
    key = hash_bucket_key("user@example.com")
    assert len(key) == 64
    assert "example" not in key
