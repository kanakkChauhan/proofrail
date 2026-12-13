"""Opaque session and CSRF tokens: generation, hashing, constant-time comparison."""

import hashlib
import hmac
import secrets


def generate_token() -> str:
    """Return a new URL-safe random token (256 bits of entropy, 43 characters)."""
    return secrets.token_urlsafe(32)


def hash_token(token: str) -> bytes:
    """Return the SHA-256 digest (32 bytes) that is stored instead of the token."""
    return hashlib.sha256(token.encode("utf-8")).digest()


def verify_token(token: str, expected_hash: bytes) -> bool:
    """Compare a presented token with a stored digest in constant time."""
    return hmac.compare_digest(hash_token(token), bytes(expected_hash))


def hash_bucket_key(value: str) -> str:
    """Return the SHA-256 hex digest used as a rate-limit bucket key."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()
