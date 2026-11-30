"""Offline mode: a deterministic, rule-based chat model for running MarketOps without an LLM API key, and for tests.

It is NOT an LLM and does not pretend to be one: its output is labelled `offline-policy` everywhere. It subclasses the
ADK's own `adk.testing.ScriptedModel`, so it drives the *real* ADK/deepagents graph: every tool call it makes still goes
through ADK permission enforcement, human-approval interrupts, limits, checkpoints and telemetry exactly as an LLM's
would. Only the text and the choice of tool calls are rule-based.

A policy is a function `(Conversation) -> AIMessage | str`. `Conversation` gives it the run's facts (the JSON block in
the input) and the tool results so far.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from adk.testing import ScriptedModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from pydantic import Field

FACTS_RE = re.compile(r"<facts>\s*(\{.*?\})\s*</facts>", re.S)


@dataclass
class Conversation:
    facts: dict[str, Any]
    results: dict[str, list[Any]] = field(default_factory=dict)
    errors: dict[str, list[str]] = field(default_factory=dict)
    turn: int = 0

    def called(self, tool: str) -> bool:
        return tool in self.results or tool in self.errors

    def last(self, tool: str) -> Any:
        return self.results.get(tool, [None])[-1]


def parse(messages: list[BaseMessage]) -> Conversation:
    facts: dict[str, Any] = {}
    for m in messages:
        if isinstance(m, HumanMessage) and isinstance(m.content, str):
            found = FACTS_RE.search(m.content)
            if found:
                facts = json.loads(found.group(1))
                break
    conv = Conversation(facts=facts, turn=sum(isinstance(m, AIMessage) for m in messages))
    for m in messages:
        if isinstance(m, ToolMessage):
            text = m.content if isinstance(m.content, str) else json.dumps(m.content)
            if m.status == "error" or text.startswith(("Permission denied", "A person said no", "Error")):
                conv.errors.setdefault(m.name or "?", []).append(text)
                continue
            try:
                value: Any = json.loads(text)
            except ValueError:
                value = text
            conv.results.setdefault(m.name or "?", []).append(value)
    return conv


_counter = 0


def call(tool: str, **args: Any) -> AIMessage:
    global _counter
    _counter += 1
    return AIMessage(content="", tool_calls=[{"name": tool, "args": args, "id": f"call_{tool}_{_counter}",
                                              "type": "tool_call"}])


class PolicyModel(ScriptedModel):
    """ScriptedModel whose every step is decided by `policy(Conversation)`."""

    policy: Callable[[Conversation], Any] = Field(exclude=True)
    model_name: str = "offline-policy"

    def _step(self, messages: list[BaseMessage]) -> Any:  # no transcript kept: long-lived workers must not grow
        return self.policy(parse(messages))


def facts_block(facts: dict[str, Any]) -> str:
    """How every MarketOps run hands its deterministic facts to the model (LLM or offline policy)."""
    return f"<facts>\n{json.dumps(facts, default=str, indent=1)}\n</facts>"
