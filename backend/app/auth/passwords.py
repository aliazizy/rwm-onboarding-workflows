"""Argon2id password hashing and verification utilities.

Uses argon2-cffi (Argon2id variant) with constant-time dummy verification
when an account or password hash is missing to prevent timing enumeration.
"""
from typing import Optional, Tuple
from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

# OWASP-aligned Argon2id parameters
_hasher = PasswordHasher(
    time_cost=2,
    memory_cost=19456,  # 19 MiB
    parallelism=2,
    hash_len=32,
    salt_len=16,
    type=Type.ID,
)

# Precomputed dummy Argon2id hash to equalize timing when user/hash does not exist
_DUMMY_ARGON2ID_HASH = _hasher.hash("brades-constant-time-dummy-password-placeholder")


def hash_password(password: str) -> str:
    """Hash a plaintext password using Argon2id."""
    if not isinstance(password, str) or len(password) < 8:
        raise ValueError("Password must be at least 8 characters long.")
    h = _hasher.hash(password)
    if not h.startswith("$argon2id$"):
        raise RuntimeError("Generated hash is not Argon2id.")
    return h


def verify_password(password_hash: Optional[str], password: str) -> Tuple[bool, bool]:
    """Verify a plaintext password against an Argon2id hash.

    Returns (is_valid, needs_rehash).
    If password_hash is None or not an Argon2id hash, runs a dummy Argon2id
    verification to prevent timing side-channels and returns (False, False).
    """
    if not isinstance(password, str) or not password:
        try:
            _hasher.verify(_DUMMY_ARGON2ID_HASH, "invalid-empty-candidate")
        except Exception:
            pass
        return False, False

    if not password_hash or not password_hash.startswith("$argon2id$"):
        try:
            _hasher.verify(_DUMMY_ARGON2ID_HASH, password)
        except Exception:
            pass
        return False, False

    try:
        _hasher.verify(password_hash, password)
        needs_rehash = _hasher.check_needs_rehash(password_hash)
        return True, needs_rehash
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False, False
