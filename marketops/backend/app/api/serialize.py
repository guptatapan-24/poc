from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any


def val(v: Any) -> Any:
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, datetime):
        return v.isoformat()
    return v


def row(obj: Any, exclude: set[str] | None = None) -> dict[str, Any]:
    return {c.key: val(getattr(obj, c.key)) for c in obj.__table__.columns if not exclude or c.key not in exclude}


def rows(objs: Any, exclude: set[str] | None = None) -> list[dict[str, Any]]:
    return [row(o, exclude) for o in objs]
