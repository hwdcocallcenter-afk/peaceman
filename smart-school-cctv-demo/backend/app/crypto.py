"""Encryption at rest for biometric templates, reference photos, evidence frames and camera URLs.

The Fernet key is NOT stored in the SQLite database: it comes from TEMPLATE_ENCRYPTION_KEY or from a
separate key file (default backend/secrets/template.key), created on first use.
"""
import hashlib
import hmac
import os
from functools import lru_cache
from pathlib import Path

from cryptography.fernet import Fernet

from .config import settings


@lru_cache(maxsize=8)
def _fernet(env_key: str, key_file: str) -> Fernet:
    if env_key:
        return Fernet(env_key.encode())
    path = Path(key_file)
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(Fernet.generate_key())
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    return Fernet(path.read_bytes().strip())


def _f() -> Fernet:
    return _fernet(settings.encryption_key, str(settings.key_file))


@lru_cache(maxsize=8)
def _lookup_key(env_key: str, key_file: str) -> bytes:
    _fernet(env_key, key_file)  # makes sure the key file exists
    raw = env_key.encode() if env_key else Path(key_file).read_bytes().strip()
    return hmac.new(raw, b"smart-school-cctv blind index v1", hashlib.sha256).digest()


def blind_index(purpose: str, value: str) -> str:
    """A keyed hash (HMAC-SHA256) for finding equal secret values without decrypting them, e.g. the same officer number twice. Without the key it
    cannot be reversed or brute-forced the way a plain hash of a phone number could. Changing the encryption key changes every index."""
    key = _lookup_key(settings.encryption_key, str(settings.key_file))
    return hmac.new(key, f"{purpose}:{value}".encode(), hashlib.sha256).hexdigest()


def encrypt(data: bytes) -> bytes:
    return _f().encrypt(data)


def decrypt(token: bytes) -> bytes:
    return _f().decrypt(token)


def encrypt_text(s: str) -> str:
    return encrypt(s.encode()).decode()


def decrypt_text(s: str) -> str:
    return decrypt(s.encode()).decode()
