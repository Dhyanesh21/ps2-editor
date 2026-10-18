"""Write-once, content-addressed originals.

All original writes MUST go through `put_source`. The key is derived from the bytes themselves,
so a caller cannot name a key that does not match its content, and uploading the same bytes
again is a no-op. A check-then-put race is harmless: both writers would store identical bytes.
"""

import hashlib

from app.storage.base import ObjectStore


def source_key(sha256_hex: str) -> str:
    return f"sources/{sha256_hex}"


def put_source(store: ObjectStore, data: bytes) -> str:
    """Store `data` unchanged under `sources/<sha256>` unless already there; return the key."""
    key = source_key(hashlib.sha256(data).hexdigest())
    if not store.exists(key):
        store.put_bytes(key, data)
    return key
