"""Derive the human-facing answer text from a finished graph state.

Source of truth: the ``finish`` summary (state ``final_summary``); else the last
assistant message's text content.
"""

from __future__ import annotations

from typing import Any


def result_text(state: dict) -> str:
    summary = state.get("final_summary")
    if summary:
        return summary
    for msg in reversed(state.get("messages", [])):
        if getattr(msg, "type", None) == "ai" or msg.__class__.__name__ == "AIMessage":
            content = getattr(msg, "content", "")
            if isinstance(content, str) and content.strip():
                return content
            if isinstance(content, list):  # provider block form
                texts = [b.get("text", "") for b in content if isinstance(b, dict)]
                joined = " ".join(t for t in texts if t).strip()
                if joined:
                    return joined
    return ""
