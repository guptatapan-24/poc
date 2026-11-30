from __future__ import annotations

import hashlib
import uuid
from datetime import UTC, datetime


def new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:12].upper()}"


def stable_id(prefix: str, *parts: object) -> str:
    """Deterministic id from business keys: the same facts always give the same id (idempotent inserts)."""
    digest = hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()[:12].upper()
    return f"{prefix}-{digest}"


def utcnow() -> datetime:
    return datetime.now(UTC)
