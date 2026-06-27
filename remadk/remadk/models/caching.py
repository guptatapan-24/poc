"""Prompt caching — mark a stable system prefix as cacheable.

Anthropic supports ``cache_control`` blocks that cache a long, stable prefix
(system prompt, skill catalog, tool docs) so repeated runs only pay for the tail.
:func:`cacheable_system` returns a system message shaped to opt into that cache;
for non-Anthropic engines it degrades to a plain system string (no-op, no error).
"""

from __future__ import annotations

from typing import Any

from langchain_core.messages import SystemMessage


def cacheable_system(text: str, *, engine: str = "anthropic") -> SystemMessage:
    """A ``SystemMessage`` whose content opts into prompt caching when supported."""
    if engine == "anthropic":
        # Anthropic content-block form with an ephemeral cache breakpoint.
        return SystemMessage(
            content=[
                {
                    "type": "text",
                    "text": text,
                    "cache_control": {"type": "ephemeral"},
                }
            ]
        )
    return SystemMessage(content=text)


def is_cacheable(message: Any) -> bool:
    """True when a message carries a cache_control breakpoint (introspection)."""
    content = getattr(message, "content", None)
    if isinstance(content, list):
        return any(
            isinstance(b, dict) and "cache_control" in b for b in content
        )
    return False
