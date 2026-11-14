"""Strip secrets from everything that leaves a tool or the process: model context, events, previews.

Two layers: known token shapes (regex), and the exact values of secret-looking environment variables of
this process, so a key that leaks into tool output is replaced even when its shape is unknown.
"""

from __future__ import annotations

import os
import re
from typing import Any

MASK = "[REDACTED]"

PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"), MASK),
    (re.compile(r"\bsk-ant-[A-Za-z0-9_\-]{10,}"), MASK),
    (re.compile(r"\bsk-(?:proj-|live-|test-)?[A-Za-z0-9_\-]{20,}"), MASK),
    (re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}"), MASK),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"), MASK),
    (re.compile(r"\bglpat-[A-Za-z0-9_\-]{20,}"), MASK),
    (re.compile(r"\bxox[abposr]-[A-Za-z0-9\-]{10,}"), MASK),
    (re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"), MASK),
    (re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b"), MASK),
    (re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}"), MASK),  # JWT
    (re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/\-]{16,}=*"), r"\1 " + MASK),
    (re.compile(r"(://[^\s:/@]+:)[^\s@/]+@"), r"\1" + MASK + "@"),  # user:password@host
    (re.compile(r"(?i)\b((?:api[_-]?key|secret|token|password|passwd|pwd|access[_-]?key|client[_-]?secret)"
                r"[\"']?\s*[:=]\s*[\"']?)[^\s\"',;]{6,}"), r"\1" + MASK),
]
SECRET_ENV = re.compile(r"(?i)(KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|PRIVATE|DSN)")
MIN_ENV_SECRET = 8


def _env_secrets() -> list[str]:
    values = {v for k, v in os.environ.items() if SECRET_ENV.search(k) and v and len(v) >= MIN_ENV_SECRET}
    return sorted(values, key=len, reverse=True)


def redact_text(text: str) -> str:
    if not text:
        return text
    for value in _env_secrets():
        if value in text:
            text = text.replace(value, MASK)
    for pattern, replacement in PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def redact(value: Any) -> Any:
    """Redact strings anywhere inside dicts, lists and tuples (returns a copy)."""
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, dict):
        return {k: redact(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return type(value)(redact(v) for v in value)
    return value
