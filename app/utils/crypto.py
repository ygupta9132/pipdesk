"""Encryption for broker passwords at rest.

The MT5 package needs the real password to log in, so it cannot be hashed like a
user password; it is encrypted with a key that lives outside the database.
"""

from __future__ import annotations

from cryptography.fernet import Fernet, InvalidToken
from flask import current_app


class SecretDecryptionError(Exception):
    """A stored secret cannot be decrypted with the current key."""


def _fernet() -> Fernet:
    return Fernet(current_app.config["FERNET_KEY"].encode())


def encrypt_secret(plain: str) -> str:
    return _fernet().encrypt(plain.encode()).decode()


def decrypt_secret(token: str) -> str:
    try:
        return _fernet().decrypt(token.encode()).decode()
    except InvalidToken as exc:
        raise SecretDecryptionError(
            "The stored broker password cannot be decrypted. Was FERNET_KEY changed? "
            "Re-add the account with its password."
        ) from exc
