"""History compaction — summarise old turns once the window crosses a threshold.

Keeps system messages + the most recent ``keep_recent`` turns verbatim, and
replaces everything older with one ``[SUMMARY OF EARLIER CONVERSATION]`` system
message. A model summariser is used when supplied; otherwise a deterministic
fallback condenses the older turns (no model/network needed — keeps tests and
offline runs working).

Exposes ``as_compactor()`` returning a ``messages -> messages`` callable that
plugs straight into :class:`~remadk.memory.short_term.ShortTermMemory`.
"""

from __future__ import annotations

from typing import Any, Callable, List, Optional

from langchain_core.messages import SystemMessage

from ..memory.short_term import estimate_tokens

SUMMARY_TAG = "[SUMMARY OF EARLIER CONVERSATION]"


def _is_system(m: Any) -> bool:
    return getattr(m, "type", None) == "system" or m.__class__.__name__ == "SystemMessage"


def _text(m: Any) -> str:
    c = getattr(m, "content", m if isinstance(m, str) else "")
    if isinstance(c, list):
        return " ".join(b.get("text", "") for b in c if isinstance(b, dict))
    return str(c)


class HistoryCompactor:
    def __init__(
        self,
        *,
        model: Any = None,
        keep_recent: int = 4,
        trigger_tokens: int = 24_000,
        max_summary_chars: int = 1_200,
    ) -> None:
        self._model = model
        self.keep_recent = keep_recent
        self.trigger_tokens = trigger_tokens
        self.max_summary_chars = max_summary_chars

    def _summarise(self, older: List[Any]) -> str:
        joined = "\n".join(f"{getattr(m, 'type', '?')}: {_text(m)}" for m in older)
        if self._model is not None:
            from langchain_core.messages import HumanMessage

            ai = self._model.invoke(
                [
                    SystemMessage(
                        content="Summarise the prior conversation into a compact set "
                        "of durable facts/decisions/state. Be terse and lossless on "
                        "anything an agent would need to continue."
                    ),
                    HumanMessage(content=joined),
                ]
            )
            return _text(ai).strip()[: self.max_summary_chars]
        # Deterministic fallback: keep the head of each older turn.
        bullets = [f"- {_text(m)[:160]}" for m in older if _text(m).strip()]
        return "\n".join(bullets)[: self.max_summary_chars]

    def compact(self, messages: List[Any]) -> List[Any]:
        """Return a compacted window. No-op until ``trigger_tokens`` is crossed."""
        if estimate_tokens(messages) <= self.trigger_tokens:
            return messages
        system = [m for m in messages if _is_system(m)]
        rest = [m for m in messages if not _is_system(m)]
        if len(rest) <= self.keep_recent:
            return messages  # nothing old enough to fold
        older, recent = rest[: -self.keep_recent], rest[-self.keep_recent :]
        summary = self._summarise(older)
        summary_msg = SystemMessage(content=f"{SUMMARY_TAG}\n{summary}")
        return system + [summary_msg] + recent

    def as_compactor(self) -> Callable[[List[Any]], List[Any]]:
        return self.compact
