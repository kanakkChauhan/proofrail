"""Argon2id password hashing via argon2-cffi (library defaults in production)."""

import secrets

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError


class PasswordService:
    """Hash and verify passwords with Argon2id.

    Invariant: verify() never raises for a bad password or an unparseable stored
    hash; it returns False. verify_dummy() burns the same work as a real verify so
    unknown users and unknown orgs are not distinguishable by response time.
    """

    def __init__(self, hasher: PasswordHasher | None = None) -> None:
        self._hasher = hasher if hasher is not None else PasswordHasher()
        self._dummy_hash = self._hasher.hash(secrets.token_urlsafe(16))

    def hash_password(self, password: str) -> str:
        """Return an encoded Argon2id hash for the password."""
        return self._hasher.hash(password)

    def verify(self, stored_hash: str, password: str) -> bool:
        """Return True only if the password matches the stored hash."""
        try:
            return self._hasher.verify(stored_hash, password)
        except (VerificationError, InvalidHashError):
            return False

    def verify_dummy(self, password: str) -> None:
        """Run a verification against a throwaway hash and discard the result."""
        self.verify(self._dummy_hash, password)

    def needs_rehash(self, stored_hash: str) -> bool:
        """True if the stored hash uses weaker parameters than the current hasher."""
        try:
            return self._hasher.check_needs_rehash(stored_hash)
        except InvalidHashError:
            return True
