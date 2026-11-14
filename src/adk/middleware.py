"""The enforcement and safety stack around every model and tool call, main agent and sub-agents alike.

Only the async hooks exist: a run always goes through `graph.ainvoke`, because MCP tools are async-only.
Order in `stack()`: the first entry is the outermost.
"""

from __future__ import annotations

import asyncio
import fnmatch
import re
import time
from typing import Any

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.errors import GraphBubbleUp
from langgraph.types import Command, interrupt

from .authz import normalize
from .context import RunContext
from .errors import LimitExceeded, RunPaused, RunStopped
from .redaction import redact_text
from .telemetry import CHARS_PER_TOKEN, preview, text_of

NEVER_CATCH = (RunStopped, LimitExceeded, RunPaused, GraphBubbleUp)
RETRYABLE_NAMES = re.compile(
    r"(RateLimit|APIConnection|APITimeout|InternalServer|Overloaded|ServiceUnavailable|Timeout|"
    r"ConnectionError|ConnectError|ReadError|RemoteProtocol|BadGateway|GatewayTimeout)", re.I)
RETRYABLE_TEXT = re.compile(r"(\b(429|500|502|503|504|529)\b|overloaded|rate limit|timed out|temporarily|"
                            r"connection (reset|aborted|refused)|try again)", re.I)
KEEP_RECENT = 6  # tool outputs the model is working with now are never stubbed
STUB_MIN = 400


def tool_messages(result: Any) -> list[ToolMessage]:
    """The ToolMessages inside a tool result, which is a message or a Command (the `task` tool returns one)."""
    if isinstance(result, ToolMessage):
        return [result]
    update = getattr(result, "update", None)
    if isinstance(result, Command) and isinstance(update, dict):
        return [m for m in update.get("messages", []) if isinstance(m, ToolMessage)]
    return []


def _map_text(result: Any, fn: Any) -> None:
    for message in tool_messages(result):
        if isinstance(message.content, str):
            message.content = fn(message.content)
        elif isinstance(message.content, list):
            for block in message.content:
                if isinstance(block, dict) and isinstance(block.get("text"), str):
                    block["text"] = fn(block["text"])


def cap_text(text: str, limit: int) -> str:
    if limit <= 0 or len(text) <= limit:
        return text
    head = int(limit * 0.7)
    return (f"{text[:head]}\n[... {len(text) - limit} characters cut to save context; read a narrower range if you "
            f"need that part ...]\n{text[-(limit - head):]}")


class Limits(AgentMiddleware):
    """Steps, time, spend, end date and the stop flag: checked before every model call anywhere in the run."""

    def __init__(self, ctx: RunContext, *, main: bool = False) -> None:
        super().__init__()
        self.ctx = ctx
        self.main = main

    async def abefore_model(self, state: Any, runtime: Any) -> dict[str, Any] | None:
        ctx = self.ctx
        ctx.check_stop()
        decision = ctx.authorizer.standing(ctx.run.principal)
        if decision.pause:
            ctx.telemetry.emit("authz", allow=False, reason=decision.reason, subject=decision.subject, permission=None, tool=None)
            raise RunPaused(decision.reason)
        ctx.run.steps += 1
        ctx.check_limits()
        used = ctx.usage()
        if self.main and not ctx.warned and max(used.values()) >= 0.8:
            ctx.warned = True
            which = max(used, key=lambda k: used[k])
            ctx.telemetry.emit("limit.warning", limit=which, used=round(used[which], 3))
            note = f"Note from the system: this run has used {int(used[which] * 100)}% of its {which} budget. Wrap up."
            return {"messages": [HumanMessage(content=note, name="limits")]}
        return None


class Inbox(AgentMiddleware):
    """Messages sent to a running agent, read before its next step. Never blocks it."""

    def __init__(self, ctx: RunContext) -> None:
        super().__init__()
        self.ctx = ctx

    async def abefore_model(self, state: Any, runtime: Any) -> dict[str, Any] | None:
        run = self.ctx.run
        if not run.inbox:
            return None
        items, run.inbox = run.inbox, []
        self.ctx.save(run)
        self.ctx.telemetry.emit("inbox.read", count=len(items))
        return {"messages": [HumanMessage(content=f"[New message, sent while you were working]\n{t}", name="inbox") for t in items]}


class ContextGuard(AgentMiddleware):
    """Tool outputs are capped once, when they enter the context; over the limit, old ones become one-line stubs."""

    def __init__(self, ctx: RunContext) -> None:
        super().__init__()
        self.ctx = ctx

    async def awrap_tool_call(self, request: Any, handler: Any) -> Any:
        result = await handler(request)
        _map_text(result, lambda text: cap_text(text, self.ctx.spec.limits.tool_output_chars))
        return result

    async def abefore_model(self, state: Any, runtime: Any) -> dict[str, Any] | None:
        trim_at = self.ctx.spec.limits.trim_at_tokens
        messages = list((state or {}).get("messages") or [])
        total = sum(len(text_of(m.content)) + len(str(getattr(m, "tool_calls", "") or "")) for m in messages) // CHARS_PER_TOKEN
        if trim_at <= 0 or total <= trim_at:
            return None
        tools = [m for m in messages if isinstance(m, ToolMessage)]
        stubbed = []
        for m in tools[:-KEEP_RECENT] if len(tools) > KEEP_RECENT else []:
            text = text_of(m.content)
            if len(text) < STUB_MIN or text.startswith("[old output of"):
                continue
            first = text.strip().splitlines()[0][:120] if text.strip() else ""
            stub = f"[old output of {m.name or 'a tool'} removed to save context ({len(text)} chars); first line: {first}]"
            stubbed.append(ToolMessage(content=stub, tool_call_id=m.tool_call_id, name=m.name, id=m.id, status=m.status))
        if not stubbed:
            return None
        self.ctx.telemetry.emit("context.trim", tokens_before=total, stubbed=len(stubbed))
        return {"messages": stubbed}


class Redaction(AgentMiddleware):
    """Secret shapes in a tool's output never reach the model."""

    async def awrap_tool_call(self, request: Any, handler: Any) -> Any:
        result = await handler(request)
        _map_text(result, redact_text)
        return result


class Authz(AgentMiddleware):
    """Every tool call, whatever its source. Every decision is an event with its reason."""

    def __init__(self, ctx: RunContext) -> None:
        super().__init__()
        self.ctx = ctx

    async def awrap_tool_call(self, request: Any, handler: Any) -> Any:
        ctx = self.ctx
        ctx.check_stop()
        call = request.tool_call
        name = str(call.get("name") or "?")
        decision, permissions = await ctx.authorizer.check_tool(ctx.run.principal, name)
        ctx.telemetry.emit("authz", allow=decision.allow, reason=decision.reason, subject=decision.subject,
                           permission=permissions, tool=name, human=_id(ctx, "human"), holder=_id(ctx, "holder"))
        if decision.pause:
            raise RunPaused(decision.reason)
        if decision.allow:
            return await handler(request)
        ctx.telemetry.emit("tool.call", tool=name, call_id=call.get("id"), status="denied", reason=decision.reason)
        return ToolMessage(content=f"Permission denied for `{name}` ({decision.reason}). Do not try to work around it; "
                                   "tell the person what you could not do.",
                           tool_call_id=str(call.get("id") or ""), name=name, status="error")


def _id(ctx: RunContext, party: str) -> str | None:
    identity = getattr(ctx.run.principal, party)
    return identity.id if identity else None


class Approvals(AgentMiddleware):
    """A LangGraph `interrupt()` before a gated tool. It sits inside Authz, so nobody is asked about a call that
    would be refused, and permissions are checked again when the answer comes back. Only this thread waits."""

    def __init__(self, ctx: RunContext) -> None:
        super().__init__()
        self.ctx = ctx

    def gated(self, tool: str) -> list[str] | None:
        """The approvals entries that match, or None."""
        patterns = self.ctx.spec.approvals
        if not patterns:
            return None
        needed = self.ctx.authorizer.required(tool)[0] or []
        hits = [p for p in patterns if fnmatch.fnmatchcase(tool, p) or any(fnmatch.fnmatchcase(n, normalize(p)) for n in needed)]
        return hits or None

    async def awrap_tool_call(self, request: Any, handler: Any) -> Any:
        call = request.tool_call
        name = str(call.get("name") or "?")
        hits = self.gated(name)
        if not hits:
            return await handler(request)
        answer = interrupt({"kind": "approval", "id": str(call.get("id") or ""), "tool": name,
                            "args_preview": preview(call.get("args") or {}), "permissions": hits})
        decision = (answer or {}).get("decision") if isinstance(answer, dict) else answer
        self.ctx.telemetry.emit("approval.answered", tool=name, call_id=call.get("id"), decision=decision,
                                by=(answer or {}).get("by") if isinstance(answer, dict) else None)
        if decision == "approve":
            return await handler(request)
        note = (answer or {}).get("note") if isinstance(answer, dict) else None
        return ToolMessage(content=f"A person said no: `{name}` was not run." + (f" They said: {note}" if note else "")
                           + " Carry on without it.", tool_call_id=str(call.get("id") or ""), name=name, status="error")


class ToolTelemetry(AgentMiddleware):
    """Every tool call: source, redacted preview, size. `task` calls also mark the sub-agent's start and end."""

    def __init__(self, ctx: RunContext) -> None:
        super().__init__()
        self.ctx = ctx

    def source(self, name: str, args: dict[str, Any]) -> str:
        if name == "task":
            return "subagent"
        for key in ("file_path", "path"):
            if str(args.get(key, "")).startswith("/skills/"):
                return "skill"
        info = self.ctx.authorizer.tools.get(name)
        return info.source if info else "builtin"

    async def awrap_tool_call(self, request: Any, handler: Any) -> Any:
        ctx, call = self.ctx, request.tool_call
        name, args = str(call.get("name") or "?"), dict(call.get("args") or {})
        show = ctx.capture != "metadata"
        if name == "task":
            ctx.telemetry.emit("subagent.start", subagent=args.get("subagent_type"), call_id=call.get("id"))
        started = time.time()
        try:
            result = await handler(request)
        except NEVER_CATCH:
            raise
        except Exception as e:
            ctx.telemetry.emit("tool.call", tool=name, call_id=call.get("id"), source=self.source(name, args), status="error",
                               duration_ms=int((time.time() - started) * 1000), error=f"{type(e).__name__}: {e}"[:300])
            raise
        messages = tool_messages(result)
        text = "".join(text_of(m.content) for m in messages)
        failed = any(m.status == "error" for m in messages)
        data = {"tool": name, "call_id": call.get("id"), "source": self.source(name, args),
                "status": "error" if failed else "ok", "duration_ms": int((time.time() - started) * 1000), "size_chars": len(text)}
        if show:
            data |= {"args_preview": preview(args), "output_preview": preview(text)}
        ctx.telemetry.emit("tool.call", **data)
        if name == "task":
            ctx.telemetry.emit("subagent.end", subagent=args.get("subagent_type"), call_id=call.get("id"),
                               status=data["status"], size_chars=len(text))
        ctx.note_progress(("tool", name, args, text))
        return result


class SelfHeal(AgentMiddleware):
    """Transient model errors are retried with backoff; a tool's exception becomes a hint the model can act on."""

    def __init__(self, ctx: RunContext) -> None:
        super().__init__()
        self.ctx = ctx

    @staticmethod
    def retryable(e: BaseException) -> bool:
        status = getattr(e, "status_code", None) or getattr(getattr(e, "response", None), "status_code", None)
        if isinstance(status, int):
            return status == 429 or status >= 500
        names = " ".join(c.__name__ for c in type(e).__mro__)
        return bool(RETRYABLE_NAMES.search(names) or RETRYABLE_TEXT.search(str(e)[:500]))

    async def awrap_model_call(self, request: Any, handler: Any) -> Any:
        limits, attempt = self.ctx.spec.limits, 0
        while True:
            try:
                response = await handler(request)
            except NEVER_CATCH:
                raise
            except Exception as e:
                if attempt >= limits.model_retries or not self.retryable(e):
                    raise
                delay = min(limits.retry_backoff_seconds * 2 ** attempt, 60)
                attempt += 1
                self.ctx.telemetry.emit("model.retry", attempt=attempt, delay_s=delay, error=f"{type(e).__name__}: {e}"[:300])
                self.ctx.check_stop()
                self.ctx.touch()
                await asyncio.sleep(delay)
                continue
            self._note(response)
            return response

    def _note(self, response: Any) -> None:
        """New words or new tool calls from the model are progress; the same reply again is not."""
        for message in getattr(response, "result", None) or []:
            if isinstance(message, AIMessage):
                self.ctx.note_progress(("model", text_of(message.content), [(c["name"], c["args"]) for c in message.tool_calls]))

    async def awrap_tool_call(self, request: Any, handler: Any) -> Any:
        try:
            return await handler(request)
        except NEVER_CATCH:
            raise
        except Exception as e:
            call = request.tool_call
            name = str(call.get("name") or "?")
            text = f"{type(e).__name__}: {e}"[:600]
            return ToolMessage(content=f"Tool `{name}` failed: {text}\nRead the error, fix the cause and try once more; "
                                       "if it fails again, take another approach.",
                               tool_call_id=str(call.get("id") or ""), name=name, status="error")


def stack(ctx: RunContext, *, main: bool) -> list[AgentMiddleware]:
    return [Limits(ctx, main=main), *([Inbox(ctx)] if main else []), ContextGuard(ctx), Redaction(), Authz(ctx),
            Approvals(ctx), ToolTelemetry(ctx), SelfHeal(ctx)]
