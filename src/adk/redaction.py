"""Strip secrets from everything that leaves a tool or the process: model context, events, previews.

Two layers: known token shapes (regex), and the exact values of secret-looking environment variables of
this process, so a key that leaks into tool output is replaced even when its shape is unknown.

A host adds its own: `add_patterns` for its token shapes, `add_values` for secrets that never were in the environment
(keys held in a database, for example). Both are process-wide and only ever widen what is masked.
"""

from __future__ import annotations

import os
import re
import threading
from typing import Any, Iterable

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
_EXTRA_PATTERNS: list[tuple[re.Pattern[str], str]] = []
_EXTRA_VALUES: set[str] = set()
_LOCK = threading.Lock()
SECRET_ENV = re.compile(r"(?i)(KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|PRIVATE|DSN)")
MIN_ENV_SECRET = 8


def add_patterns(patterns: Iterable[str | re.Pattern[str] | tuple[str | re.Pattern[str], str]]) -> None:
    """More token shapes to mask: a regex (the whole match is masked) or `(regex, replacement)`."""
    with _LOCK:
        for item in patterns:
            regex, replacement = item if isinstance(item, tuple) else (item, MASK)
            _EXTRA_PATTERNS.append((re.compile(regex) if isinstance(regex, str) else regex, replacement))


def add_values(values: Iterable[str]) -> None:
    """Exact secret values to mask wherever they appear. Values shorter than 8 characters are ignored: masking them
    would hide ordinary words and say which word was the secret."""
    with _LOCK:
        _EXTRA_VALUES.update(v for v in values if isinstance(v, str) and len(v) >= MIN_ENV_SECRET)


def clear_extras() -> None:
    """Forget what `add_patterns` and `add_values` added (for tests)."""
    with _LOCK:
        _EXTRA_PATTERNS.clear()
        _EXTRA_VALUES.clear()


def _env_secrets() -> list[str]:
    values = {v for k, v in os.environ.items() if SECRET_ENV.search(k) and v and len(v) >= MIN_ENV_SECRET}
    return sorted(values | _EXTRA_VALUES, key=len, reverse=True)


def redact_text(text: str) -> str:
    if not text:
        return text
    for value in _env_secrets():
        if value in text:
            text = text.replace(value, MASK)
    for pattern, replacement in [*PATTERNS, *_EXTRA_PATTERNS]:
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
