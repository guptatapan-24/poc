"""Short-term memory — active context-window management.

Tracks the running message window and keeps it under a token budget. When the
window overflows it delegates to a ``compactor`` (the dedicated compaction
module, plan step 8); until that lands it falls back to dropping the oldest
non-system turns. A rough 4-chars/token estimate avoids a tokenizer dependency.
"""

from __future__ import annotations

from typing import Any, Callable, List, Optional

Compactor = Callable[[List[Any]], List[Any]]


def estimate_tokens(messages: List[Any]) -> int:
    total = 0
    for m in messages:
        content = getattr(m, "content", m if isinstance(m, str) else "")
        if isinstance(content, list):
            content = " ".join(
                b.get("text", "") for b in content if isinstance(b, dict)
            )
        total += max(1, len(str(content)) // 4)
    return total


def _is_system(m: Any) -> bool:
    return getattr(m, "type", None) == "system" or m.__class__.__name__ == "SystemMessage"


class ShortTermMemory:
    def __init__(
        self,
        *,
        max_tokens: int = 24_000,
        compactor: Optional[Compactor] = None,
    ) -> None:
        self.max_tokens = max_tokens
        self._compactor = compactor

    def fits(self, messages: List[Any]) -> bool:
        return estimate_tokens(messages) <= self.max_tokens

    def manage(self, messages: List[Any]) -> List[Any]:
        """Return a window within budget — compact if possible, else trim oldest."""
        if self.fits(messages):
            return messages
        if self._compactor is not None:
            compacted = self._compactor(messages)
            if self.fits(compacted):
                return compacted
            messages = compacted
        # Fallback: keep system messages + drop oldest turns until within budget.
        system = [m for m in messages if _is_system(m)]
        rest = [m for m in messages if not _is_system(m)]
        while rest and estimate_tokens(system + rest) > self.max_tokens:
            rest.pop(0)
        return system + rest
