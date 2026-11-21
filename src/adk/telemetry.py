"""Events for everything a run does, to any number of sinks. Every event is redacted before it leaves."""

from __future__ import annotations

import json
import logging
import re
import time
from pathlib import Path
from typing import Any, Iterable, Protocol, runtime_checkable
from uuid import UUID

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.messages import BaseMessage, SystemMessage
from langchain_core.outputs import LLMResult
from opentelemetry import trace
from opentelemetry.trace import Status, StatusCode

from .redaction import redact, redact_text

log = logging.getLogger("adk")
CHARS_PER_TOKEN = 4
PREVIEW_CHARS = 300
_SKILLS = re.compile(r"## Skills System.*?(?=\n<agent_memory>|\Z)", re.S)
_MEMORY = re.compile(r"<agent_memory>.*?(</memory_guidelines>|</agent_memory>)", re.S)


@runtime_checkable
class TelemetrySink(Protocol):
    """`event` is `{seq, ts, run_id, agent, type, data}`, already redacted. A sink that raises is logged and ignored."""

    def emit(self, event: dict[str, Any]) -> None: ...


class JsonlSink:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def emit(self, event: dict[str, Any]) -> None:
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(event, default=str) + "\n")


class OtelSink:
    """Spans with gen_ai semantic-convention attributes. A no-op unless the host configures an OTel SDK."""

    def __init__(self) -> None:
        self.tracer = trace.get_tracer("adk")

    def emit(self, event: dict[str, Any]) -> None:
        kind, data = event["type"], event["data"]
        end = int(event["ts"] * 1e9)
        seconds = float(data.get("latency_ms") or data.get("duration_ms") or data.get("active_seconds", 0) * 1000) / 1000
        attrs: dict[str, Any] = {"gen_ai.agent.name": event["agent"], "gen_ai.conversation.id": event["run_id"]}
        if kind == "model.call":
            name = f"chat {data.get('model')}"
            attrs |= {"gen_ai.operation.name": "chat", "gen_ai.request.model": data.get("model"),
                      "gen_ai.response.model": data.get("model"), "gen_ai.usage.input_tokens": data.get("input_tokens"),
                      "gen_ai.usage.output_tokens": data.get("output_tokens"),
                      "gen_ai.usage.cache_read.input_tokens": data.get("cache_read_tokens"),
                      "gen_ai.usage.cache_creation.input_tokens": data.get("cache_write_tokens")}
        elif kind == "tool.call":
            name = f"execute_tool {data.get('tool')}"
            attrs |= {"gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": data.get("tool"),
                      "gen_ai.tool.call.id": data.get("call_id")}
        elif kind == "run.end":
            name = f"invoke_agent {event['agent']}"
            attrs["gen_ai.operation.name"] = "invoke_agent"
        else:
            name = f"adk.{kind}"
        for key, value in data.items():
            if isinstance(value, (str, int, float, bool)):
                attrs[f"adk.{key}"] = value
        span = self.tracer.start_span(name, start_time=end - int(seconds * 1e9),
                                      attributes={k: v for k, v in attrs.items() if v is not None})
        if data.get("status") in ("error", "denied", "failed"):
            span.set_status(Status(StatusCode.ERROR))
        span.end(end_time=end)


class Telemetry:
    """One per run."""

    def __init__(self, run_id: str, agent: str, sinks: Iterable[TelemetrySink] = ()) -> None:
        self.run_id, self.agent = run_id, agent
        self.sinks = list(sinks)
        self.seq = 0

    def emit(self, type: str, actor: str | None = None, /, **data: Any) -> dict[str, Any]:
        self.seq += 1
        event = {"seq": self.seq, "ts": time.time(), "run_id": self.run_id, "agent": actor or self.agent,
                 "type": type, "data": redact(data)}
        for sink in self.sinks:
            try:
                sink.emit(event)
            except Exception:  # noqa: BLE001 - telemetry must never break a run
                log.exception("telemetry sink failed")
        return event


def text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(b if isinstance(b, str) else str(b.get("text", "")) if isinstance(b, dict) else "" for b in content)
    return str(content)


def preview(value: Any) -> str:
    try:
        text = value if isinstance(value, str) else json.dumps(value, default=str, ensure_ascii=False)
    except (TypeError, ValueError):
        text = str(value)
    text = redact_text(text)
    return text if len(text) <= PREVIEW_CHARS else text[:PREVIEW_CHARS] + "..."


def context_breakdown(messages: list[BaseMessage], tools: Any) -> dict[str, Any]:
    """Where the prompt's size goes, from what is really sent. An estimate: the provider only reports totals."""
    system = "".join(text_of(m.content) for m in messages if isinstance(m, SystemMessage))
    skills = sum(len(m.group(0)) for m in _SKILLS.finditer(system))
    memory = sum(len(m.group(0)) for m in _MEMORY.finditer(system))
    rest = sum(len(text_of(m.content)) + len(str(getattr(m, "tool_calls", "") or "")) for m in messages
               if not isinstance(m, SystemMessage))
    sizes = {"system_prompt": max(0, len(system) - skills - memory), "skills": skills, "memory": memory,
             "tool_schemas": len(json.dumps(tools, default=str)) if tools else 0, "messages": rest}
    return {"estimated": True, "method": f"chars/{CHARS_PER_TOKEN}",
            "tokens": {k: v // CHARS_PER_TOKEN for k, v in sizes.items()}}


class ModelCallRecorder(BaseCallbackHandler):
    """Sees every chat model call, whoever makes it: the agent, a sub-agent, a retry, or the summarizer.

    A callback and not middleware for that reason, and because deepagents adds skills and memory to the prompt
    in middleware inside ours (`graph.py`, the tail of the stack), so only here is the final prompt visible.
    """

    run_inline = True  # keep event order, and no thread hop for counters

    def __init__(self, ctx: Any) -> None:
        self.ctx = ctx
        self.calls: dict[UUID, dict[str, Any]] = {}

    def on_chat_model_start(self, serialized: dict[str, Any], messages: list[list[BaseMessage]], *, run_id: UUID,
                            metadata: dict[str, Any] | None = None, invocation_params: dict[str, Any] | None = None,
                            **kwargs: Any) -> None:
        meta, params = metadata or {}, invocation_params or {}
        batch = messages[0] if messages else []
        summarizing = meta.get("lc_source") == "summarization"
        self.calls[run_id] = {
            "started": time.time(), "agent": meta.get("lc_agent_name") or self.ctx.spec.name, "summarizing": summarizing,
            "purpose": meta.get("adk_purpose") or ("summarization" if summarizing else "agent"),
            "context": context_breakdown(batch, params.get("tools")), "count": len(batch),
            "prompt": [{"role": m.type, "content": text_of(m.content)} for m in batch] if self.ctx.capture == "full" else None,
        }
        if summarizing:
            self.ctx.telemetry.emit("compaction", self.calls[run_id]["agent"], messages=len(batch))

    def on_llm_end(self, response: LLMResult, *, run_id: UUID, **kwargs: Any) -> None:
        call = self.calls.pop(run_id, None)
        if call is None:
            return
        generation = response.generations[0][0] if response.generations and response.generations[0] else None
        message = getattr(generation, "message", None)
        usage = (getattr(message, "usage_metadata", None) or {})
        details = usage.get("input_token_details") or {}
        meta = (getattr(message, "response_metadata", None) or {})
        model = meta.get("model_name") or meta.get("model") or "unknown"
        tokens = {"input_tokens": int(usage.get("input_tokens") or 0), "output_tokens": int(usage.get("output_tokens") or 0),
                  "cache_read_tokens": int(details.get("cache_read") or 0),
                  "cache_write_tokens": int(details.get("cache_creation") or 0)}
        cost = self.ctx.price(model, tokens, meta)
        self.ctx.add_usage(tokens, cost)
        data: dict[str, Any] = {"model": model, **tokens, "cost_usd": cost,
                                "latency_ms": int((time.time() - call["started"]) * 1000), "status": "ok",
                                "messages": call["count"], "context": call["context"],
                                "purpose": call["purpose"]}
        if call["prompt"] is not None:
            data["prompt"] = call["prompt"]
            data["completion"] = text_of(getattr(message, "content", ""))
        self.ctx.telemetry.emit("model.call", call["agent"], **data)

    def on_llm_error(self, error: BaseException, *, run_id: UUID, **kwargs: Any) -> None:
        call = self.calls.pop(run_id, None)
        if call is None:
            return
        self.ctx.telemetry.emit("model.call", call["agent"], status="error", error=f"{type(error).__name__}: {error}"[:300],
                                latency_ms=int((time.time() - call["started"]) * 1000), context=call["context"])
