"""An offline chat model for tests and examples. It goes through the real deepagents graph."""

from __future__ import annotations

import asyncio
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.utils.function_calling import convert_to_openai_tool
from pydantic import Field


def call(tool: str, id: str | None = None, /, **args: Any) -> AIMessage:
    """A scripted reply that calls one tool."""
    return AIMessage(content="", tool_calls=[{"name": tool, "args": args, "id": id or f"call_{tool}", "type": "tool_call"}])


def calls(*replies: AIMessage) -> AIMessage:
    """A scripted reply with parallel tool calls."""
    return AIMessage(content="", tool_calls=[c for r in replies for c in r.tool_calls])


class Hang:
    """A scripted step that never answers in time: for the watchdog."""

    def __init__(self, seconds: float = 3600) -> None:
        self.seconds = seconds


class ScriptedModel(BaseChatModel):
    """Replies from a script, chosen by the number of AI messages already in the conversation.

    Depending on the conversation and not on a call counter means a run resumed from a checkpoint, in
    another process too, continues the script where the checkpoint is. A step is a string, an AIMessage,
    an exception to raise, a `Hang`, or a callable taking the messages and returning any of these.
    """

    script: list[Any] = Field(default_factory=list)
    model_name: str = "scripted"
    usage: dict[str, Any] | None = None
    prompts: list[list[BaseMessage]] = Field(default_factory=list, exclude=True)
    bound_tools: list[list[str]] = Field(default_factory=list, exclude=True)

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools: Any, *, tool_choice: Any = None, **kwargs: Any) -> Any:
        return self.bind(tools=[convert_to_openai_tool(t) for t in tools], **kwargs)

    def _step(self, messages: list[BaseMessage]) -> Any:
        self.prompts.append(list(messages))
        index = sum(isinstance(m, AIMessage) for m in messages)
        step: Any = self.script[index] if index < len(self.script) else "done"
        return step(messages) if callable(step) and not isinstance(step, (type, BaseException)) else step

    def _result(self, step: Any, messages: list[BaseMessage]) -> ChatResult:
        if isinstance(step, BaseException):
            raise step
        message = step.model_copy(deep=True) if isinstance(step, AIMessage) else AIMessage(content=str(step))
        chars = sum(len(str(m.content)) for m in messages)
        out = len(str(message.content))
        message.usage_metadata = self.usage or {
            "input_tokens": chars // 4 + 1, "output_tokens": out // 4 + 1, "total_tokens": chars // 4 + out // 4 + 2}
        message.response_metadata = {"model_name": self.model_name}
        return ChatResult(generations=[ChatGeneration(message=message)])

    def _record_tools(self, kwargs: dict[str, Any]) -> None:
        self.bound_tools.append([t["function"]["name"] for t in kwargs.get("tools") or []])

    def _generate(self, messages: list[BaseMessage], stop: Any = None, run_manager: Any = None, **kwargs: Any) -> ChatResult:
        self._record_tools(kwargs)
        step = self._step(messages)
        if isinstance(step, Hang):
            raise TimeoutError("Hang works on the async path only")
        return self._result(step, messages)

    async def _agenerate(self, messages: list[BaseMessage], stop: Any = None, run_manager: Any = None, **kwargs: Any) -> ChatResult:
        self._record_tools(kwargs)
        step = self._step(messages)
        if isinstance(step, Hang):
            await asyncio.sleep(step.seconds)
            step = "woke up"
        return self._result(step, messages)
