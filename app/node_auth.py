"""
Encryption helpers for Node credentials (outbound federation auth).
Uses Fernet for reversible storage so we can send Basic Auth to remote nodes.
"""
from django.conf import settings


def _get_fernet():
    """Lazy import to avoid loading cryptography at module level."""
    from cryptography.fernet import Fernet
    key = getattr(settings, 'FEDERATION_ENCRYPTION_KEY', None) or settings.SECRET_KEY
    # Fernet needs 32 url-safe base64-encoded bytes
    from hashlib import sha256
    key_bytes = sha256(key.encode()).digest()
    import base64
    fernet_key = base64.urlsafe_b64encode(key_bytes)
    return Fernet(fernet_key)


def encrypt_password(password: str) -> str:
    """Encrypt a password for storage. Returns base64 string."""
    if not password:
        return ""
    f = _get_fernet()
    return f.encrypt(password.encode()).decode()


def decrypt_password(encrypted: str) -> str | None:
    """Decrypt a stored password. Returns plain string or None on failure."""
    if not encrypted:
        return None
    try:
        f = _get_fernet()
        return f.decrypt(encrypted.encode()).decode()
    except Exception:
        return None
