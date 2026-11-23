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


#: Tags a product wraps around context it puts into a message (found files, a repository map...), so that part is
#: counted as `context` and not as the task. Extend the tuple with the product's own tag names.
CONTEXT_TAGS: tuple[str, ...] = ("context", "context-pack")
MODEL_TEXT_CHARS = 4000  # model.text with capture "preview"
DELTA_FLUSH_CHARS = 80   # a streamed model.text delta is sent at a newline or this many characters


def _context_chars(text: str) -> int:
    """Characters inside context tags, each character counted once: a tag nested in another (`<context>` around a
    `<context-pack>`), or two overlapping ones, count as their union, never twice. Never more than `len(text)`."""
    spans: list[tuple[int, int]] = []
    for tag in CONTEXT_TAGS:
        spans += [m.span() for m in re.finditer(rf"<{re.escape(tag)}(?:\s[^>]*)?>.*?</{re.escape(tag)}>", text, re.S)]
    total, end = 0, 0
    for start, stop in sorted(spans):
        start = max(start, end)
        if stop > start:
            total += stop - start
            end = stop
    return total


def prompt_parts(messages: list[BaseMessage], tools: Any) -> dict[str, int]:
    """Characters of one prompt by part: system, skills, memory, tools (schemas), task (the first person message),
    context (tagged, see CONTEXT_TAGS), history (later messages and the model's own) and tool_outputs."""
    out = dict.fromkeys(("system", "skills", "memory", "tools", "task", "context", "history", "tool_outputs"), 0)
    first_human = True
    for m in messages:
        text = text_of(m.content)
        if isinstance(m, SystemMessage):
            skills = sum(len(x.group(0)) for x in _SKILLS.finditer(text))
            memory = sum(len(x.group(0)) for x in _MEMORY.finditer(text))
            out["skills"] += skills
            out["memory"] += memory
            out["system"] += max(0, len(text) - skills - memory)
        elif m.type == "tool":
            out["tool_outputs"] += len(text)
        else:
            context = _context_chars(text)
            out["context"] += context
            calls = getattr(m, "tool_calls", None) or []
            rest = len(text) - context + (len(json.dumps(calls, default=str)) if calls else 0)
            if m.type == "human" and first_human:
                first_human = False
                out["task"] += rest
            else:
                out["history"] += rest
    if tools:
        out["tools"] = len(json.dumps(tools, default=str))
    return out


def scale_parts(chars: dict[str, int], real_input: int) -> dict[str, int]:
    """The chars/4 estimate scaled to the provider's real input total, so the parts add up to what was billed (exactly,
    and none negative). Without a billed total the estimate is returned as it is."""
    est = {k: max(0, v) / CHARS_PER_TOKEN for k, v in chars.items()}
    total = sum(est.values())
    if real_input > 0 and not total:
        return {"history": real_input}  # nothing to share it by: billed input is never dropped
    if real_input <= 0 or not total:
        return {k: int(round(v)) for k, v in est.items() if v}
    out = {k: int(v * real_input / total) for k, v in est.items()}
    out[max(out, key=lambda k: out[k])] += real_input - sum(out.values())  # the rounding remainder on the largest
    return {k: v for k, v in out.items() if v}


def usage_of(message: Any, llm_output: dict[str, Any] | None = None) -> dict[str, int]:
    """input / output / cache-read / cache-write tokens of one reply, wherever the provider put them. A cache hit comes
    from the standard usage details, else from the raw usage of OpenAI-compatible providers (`prompt_tokens_details.
    cached_tokens`, or `prompt_cache_hit_tokens`)."""
    usage = (getattr(message, "usage_metadata", None) or {})
    details = usage.get("input_token_details") or {}
    raw: dict[str, Any] = {}
    for source in ((getattr(message, "response_metadata", None) or {}).get("token_usage"),
                   (llm_output or {}).get("token_usage")):
        if isinstance(source, dict):
            raw = source
            break
    cached = (int(details.get("cache_read") or 0) or int(raw.get("prompt_cache_hit_tokens") or 0)
              or int((raw.get("prompt_tokens_details") or {}).get("cached_tokens") or 0))
    return {"input_tokens": int(usage.get("input_tokens") or raw.get("prompt_tokens") or 0),
            "output_tokens": int(usage.get("output_tokens") or raw.get("completion_tokens") or 0),
            "cache_read_tokens": cached, "cache_write_tokens": int(details.get("cache_creation") or 0)}


def context_breakdown(messages: list[BaseMessage], tools: Any, parts: dict[str, int] | None = None) -> dict[str, Any]:
    """Where the prompt's size goes, from what is really sent. An estimate: the provider only reports totals.
    `parts`: `prompt_parts` of the same prompt, when already counted (one pass instead of two)."""
    p = parts if parts is not None else prompt_parts(messages, tools)
    sizes = {"system_prompt": p["system"], "skills": p["skills"], "memory": p["memory"], "tool_schemas": p["tools"],
             "messages": p["task"] + p["context"] + p["history"] + p["tool_outputs"]}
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
            "count": len(batch), "parts": prompt_parts(batch, params.get("tools")),
            "offered": [t.get("function", {}).get("name") or t.get("name") for t in params.get("tools") or []
                        if isinstance(t, dict)],
            "prompt": [{"role": m.type, "content": text_of(m.content)} for m in batch] if self.ctx.capture == "full" else None,
            "delta": "",
        }
        self.calls[run_id]["context"] = context_breakdown(batch, None, self.calls[run_id]["parts"])
        if summarizing:
            self.ctx.telemetry.emit("compaction", self.calls[run_id]["agent"], messages=len(batch))

    def on_llm_new_token(self, token: str, *, run_id: UUID, **kwargs: Any) -> None:
        """A provider that streams (the host built its model with streaming on): the text as it comes, as `model.text`
        events with `delta: true`, sent at a newline or every DELTA_FLUSH_CHARS characters."""
        call = self.calls.get(run_id)
        if call is None or not token or not self._text_allowed():
            return
        call["delta"] += token if isinstance(token, str) else ""
        if "\n" in token or len(call["delta"]) >= DELTA_FLUSH_CHARS:
            self._flush(call)

    def _text_allowed(self) -> bool:
        """What the model says goes into events with capture "full", or when the spec asks for it (`model_text`)."""
        telemetry = getattr(self.ctx.spec, "telemetry", None)
        return self.ctx.capture == "full" or bool(getattr(telemetry, "model_text", False) and self.ctx.capture != "metadata")

    def _flush(self, call: dict[str, Any]) -> None:
        if call["delta"]:
            self.ctx.telemetry.emit("model.text", call["agent"], delta=True, text=call["delta"])
            call["delta"] = ""

    def on_llm_end(self, response: LLMResult, *, run_id: UUID, **kwargs: Any) -> None:
        call = self.calls.pop(run_id, None)
        if call is None:
            return
        self._flush(call)
        generation = response.generations[0][0] if response.generations and response.generations[0] else None
        message = getattr(generation, "message", None)
        meta = (getattr(message, "response_metadata", None) or {})
        model = meta.get("model_name") or meta.get("model") or "unknown"
        tokens = usage_of(message, response.llm_output)
        parts = scale_parts(call["parts"], tokens["input_tokens"])
        cost = self.ctx.price(model, tokens, meta)
        self.ctx.add_usage(tokens, cost)
        data: dict[str, Any] = {"model": model, **tokens, "cost_usd": cost,
                                "latency_ms": int((time.time() - call["started"]) * 1000), "status": "ok",
                                "messages": call["count"], "context": call["context"], "parts": parts,
                                "purpose": call["purpose"]}
        reply = text_of(getattr(message, "content", ""))
        if call["prompt"] is not None:
            data["prompt"] = call["prompt"]
            data["completion"] = reply
        self.ctx.telemetry.emit("model.call", call["agent"], **data)
        if reply.strip():  # what the model said between tool calls, for a live view
            self.ctx.telemetry.emit("model.text", call["agent"], delta=False, chars=len(reply), purpose=call["purpose"],
                                    **({"text": reply if self.ctx.capture == "full" else reply[:MODEL_TEXT_CHARS]}
                                       if self._text_allowed() else {}))
        trace = getattr(self.ctx, "trace", None)
        if trace is not None:
            requested = [{"tool": c.get("name"), "args": c.get("args")} for c in getattr(message, "tool_calls", None) or []]
            try:
                trace.add("model", self.ctx.trace_role or call["agent"],
                          f"model call ({tokens['input_tokens']}->{tokens['output_tokens']} tok)",
                          parent=self.ctx.trace_step, agent=call["agent"], start=call["started"], end=time.time(),
                          tokens={"in": tokens["input_tokens"], "out": tokens["output_tokens"],
                                  "cached": tokens["cache_read_tokens"]}, parts=parts,
                          data={"model": model, "purpose": call["purpose"], "messages": call["count"],
                                "tools_offered": call["offered"], "reply": reply, "tool_calls": requested,
                                "cost_usd": cost})
            except Exception:  # noqa: BLE001 - the trace must never break a run
                log.exception("trace: model step failed")

    def on_llm_error(self, error: BaseException, *, run_id: UUID, **kwargs: Any) -> None:
        call = self.calls.pop(run_id, None)
        if call is None:
            return
        error_text = f"{type(error).__name__}: {error}"[:300]
        self.ctx.telemetry.emit("model.call", call["agent"], status="error", error=error_text,
                                latency_ms=int((time.time() - call["started"]) * 1000), context=call["context"])
        trace = getattr(self.ctx, "trace", None)
        if trace is not None:
            try:
                trace.add("model", self.ctx.trace_role or call["agent"], "model call failed", status="error",
                          parent=self.ctx.trace_step, agent=call["agent"], start=call["started"], end=time.time(),
                          data={"error": error_text, "purpose": call["purpose"]})
            except Exception:  # noqa: BLE001
                log.exception("trace: model step failed")
