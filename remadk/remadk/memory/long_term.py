"""Long-term memory — persistent facts/preferences across sessions (KV)."""

from __future__ import annotations

from typing import Any, Dict, Optional

from .base import KVProvider
from .providers import InMemoryKV


class LongTermMemory:
    def __init__(self, provider: Optional[KVProvider] = None) -> None:
        self._kv: KVProvider = provider if provider is not None else InMemoryKV()

    def remember(self, key: str, value: Any) -> None:
        self._kv.set(key, value)

    def recall(self, key: str) -> Optional[Any]:
        return self._kv.get(key)

    def facts(self) -> Dict[str, Any]:
        return self._kv.items()

    def as_prompt_block(self) -> str:
        """Render known facts as a short context block (empty when none)."""
        facts = self._kv.items()
        if not facts:
            return ""
        lines = "\n".join(f"- {k}: {v}" for k, v in facts.items())
        return f"[KNOWN FACTS]\n{lines}"
