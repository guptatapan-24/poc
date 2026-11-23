"""The enforcement and safety stack around every model and tool call, main agent and sub-agents alike.

Only the async hooks exist: a run always goes through `graph.ainvoke`, because MCP tools are async-only.
Order in `stack()`: the first entry is the outermost.
"""

from __future__ import annotations

import asyncio
import fnmatch
import logging
import posixpath
import re
import time
from typing import Any, Iterable

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langgraph.errors import GraphBubbleUp
from langgraph.types import Command, interrupt

from .authz import INTERNAL_TOOLS, Decision, declared_approval, normalize
from .context import RunContext
from .errors import LimitExceeded, RunPaused, RunStopped
from .redaction import redact_text
from .telemetry import CHARS_PER_TOKEN, preview, text_of
from .trace import EDIT_TOOLS, clean, files_of

log = logging.getLogger("adk")
APPROVAL_ARG_CHARS = 20_000  # one string of an approval's full arguments

NEVER_CATCH = (RunStopped, LimitExceeded, RunPaused, GraphBubbleUp)
RETRYABLE_NAMES = re.compile(
    r"(RateLimit|APIConnection|APITimeout|InternalServer|Overloaded|ServiceUnavailable|Timeout|"
    r"ConnectionError|ConnectError|ReadError|RemoteProtocol|BadGateway|GatewayTimeout)", re.I)
RETRYABLE_TEXT = re.compile(r"(\b(429|500|502|503|504|529)\b|overloaded|rate limit|timed out|temporarily|"
                            r"connection (reset|aborted|refused)|try again)", re.I)
KEEP_RECENT = 6  # tool outputs the model is working with now are never stubbed
STUB_MIN = 400
SOFT_MARKS = (0.5, 0.8, 1.0, 1.5)  # of limits.soft_seconds: the agent hears the time once at each
FULL_OUTPUT_CHARS = 40_000  # a tool's output kept on its event with full capture
STEER = ("[New message from the person, sent while you were working]\n{text}\n\n"
         "Acknowledge it in one short line first, then adapt: change course, add it to your plan, or answer it. "
         "Keep everything else that is still valid.")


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
        if not self.main:
            return None
        notes = []
        used = ctx.usage()
        if not ctx.warned and max(used.values()) >= 0.8:
            ctx.warned = True
            which = max(used, key=lambda k: used[k])
            ctx.telemetry.emit("limit.warning", limit=which, used=round(used[which], 3))
            notes.append(f"Note from the system: this run has used {int(used[which] * 100)}% of its {which} budget. Wrap up.")
        soft = soft_note(ctx)
        if soft:
            notes.append(soft)
        return {"messages": [HumanMessage(content="\n".join(notes), name="limits")]} if notes else None


def soft_note(ctx: RunContext) -> str | None:
    """The time used and left against `limits.soft_seconds`, once at each of SOFT_MARKS. Never a stop."""
    budget = ctx.spec.limits.soft_seconds
    if not budget:
        return None
    used = ctx.seconds_used() - ctx.base_seconds
    crossed = [m for m in SOFT_MARKS if used >= m * budget and m not in ctx.soft_marks]
    if not crossed:
        return None
    ctx.soft_marks.update(crossed)
    ctx.telemetry.emit("limit.soft", used_seconds=round(used, 1), budget_seconds=budget, mark=max(crossed))
    if used < budget:
        return (f"Note from the system: {int(used)} s of the {int(budget)} s time budget used, {int(budget - used)} s "
                "left. Stay on what was asked.")
    return (f"Note from the system: {int(used)} s used, over the {int(budget)} s time budget. Add nothing new: finish "
            "what you have and wrap up.")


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
        items = [t for t in items if t and t.strip()]
        if not items:
            return None
        self.ctx.telemetry.emit("inbox.read", count=len(items))
        return {"messages": [HumanMessage(content=STEER.format(text=t), name="inbox") for t in items]}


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
        stubbed, saved = [], 0
        for m in tools[:-KEEP_RECENT] if len(tools) > KEEP_RECENT else []:
            text = text_of(m.content)
            if len(text) < STUB_MIN or text.startswith("[old output of"):
                continue
            first = text.strip().splitlines()[0][:120] if text.strip() else ""
            stub = f"[old output of {m.name or 'a tool'} removed to save context ({len(text)} chars); first line: {first}]"
            saved += len(text) - len(stub)
            stubbed.append(ToolMessage(content=stub, tool_call_id=m.tool_call_id, name=m.name, id=m.id, status=m.status))
        if not stubbed:
            return None
        self.ctx.telemetry.emit("context.trim", tokens_before=total, tokens_saved=saved // CHARS_PER_TOKEN,
                                stubbed=len(stubbed))
        return {"messages": stubbed}


def trace_refusal(ctx: RunContext, tool: str, args: dict[str, Any], reason: str, call_id: Any = None) -> None:
    """A tool call that never ran (refused by permissions or `[surface]`, a person said no): a `tool.denied` event, a
    `denied` step of the run's trace, and `on_tool_denied(ctx, tool, args, reason)` on every extension middleware that
    has it (refusals happen outside the extensions, so they would never see the call otherwise)."""
    ctx.telemetry.emit("tool.denied", tool=tool, call_id=call_id, reason=reason,
                       **({"args_preview": preview(args)} if ctx.capture != "metadata" else {}))
    for hook in ctx.denied_hooks:
        try:
            hook(ctx, tool, args, reason)
        except Exception:  # noqa: BLE001 - a product's hook must not break a run
            log.exception("on_tool_denied hook failed")
    if ctx.trace is None:
        return
    try:
        ctx.trace.add("tool", ctx.trace_role or ctx.spec.name, f"{tool} denied", status="denied", parent=ctx.trace_step,
                      agent=ctx.spec.name, data={"tool": tool, "args": args, "reason": reason})
    except Exception:  # noqa: BLE001 - the trace must never break a run
        log.exception("trace: refusal step failed")


def writes_file(ctx: RunContext, name: str, tool_object: Any = None) -> bool:
    """Does this tool write the file named by its `file_path` / `path` argument? Built-in file writers, tools listed in
    `surface.write_tools`, and tools whose metadata says `adk_writes`."""
    meta = getattr(tool_object, "metadata", None) or {}
    return name in EDIT_TOOLS or name in ctx.spec.surface.write_tools or bool(meta.get("adk_writes"))


def sandbox_read_only(ctx: RunContext) -> bool:
    """Is the agent's sandbox read-only right now? Its own `readonly` flag decides (`[sandbox] read_only` sets it), read
    at call time; False without a sandbox."""
    sandbox = ctx.spec.bound_sandbox()
    return sandbox is not None and bool(getattr(sandbox, "readonly", False))


def _norm_path(path: str) -> str:
    path = posixpath.normpath("/" + path.replace("\\", "/").lstrip("/"))
    return "/" if path == "//" else path


def path_writable(path: str, patterns: list[str]) -> bool:
    """`path` (as the tool got it) matches one of `patterns` ('/tests/**', '**/test_*.py'); `..` cannot escape."""
    norm = _norm_path(path)
    return any(fnmatch.fnmatchcase(norm, p if p.startswith(("/", "*")) else "/" + p) for p in patterns)


def _tool_name(t: Any) -> str:
    if isinstance(t, dict):
        return str(t.get("function", {}).get("name") or t.get("name") or "")
    return str(getattr(t, "name", ""))


def _described(t: Any, text: str) -> Any:
    if isinstance(t, dict):
        if "function" in t:
            return {**t, "function": {**t["function"], "description": text}}
        return {**t, "description": text}
    try:
        return t.model_copy(update={"description": text})
    except Exception:  # noqa: BLE001 - a tool that cannot be copied keeps its own description
        return t


class ToolSurface(AgentMiddleware):
    """`[surface]`: only the allowed tools are offered and run, writes only where `writable` says, and (main agent,
    `builtin_prompt = false`) the agent's own prompt instead of deepagents' base prompt and sections.

    It rewrites the request sent to the model, never the run's state. The tool list keeps the allow-list's order, and
    the prompt does not change within a run, so the provider's prompt cache keeps hitting."""

    def __init__(self, ctx: RunContext, *, prompt: str | None = None) -> None:
        super().__init__()
        self.ctx = ctx
        self.prompt = prompt

    def offered(self, name: str) -> bool:
        allowed = self.ctx.spec.surface.offered
        return allowed is None or name in allowed or name in INTERNAL_TOOLS

    async def awrap_model_call(self, request: Any, handler: Any) -> Any:
        surface = self.ctx.spec.surface
        updates: dict[str, Any] = {}
        if surface.offered is not None or surface.descriptions:
            by_name = {_tool_name(t): t for t in request.tools or []}
            order = [*surface.offered, *(n for n in by_name if n in INTERNAL_TOOLS)] if surface.offered is not None \
                else list(by_name)
            updates["tools"] = [_described(by_name[n], surface.descriptions[n]) if n in surface.descriptions
                                else by_name[n] for n in dict.fromkeys(order) if n in by_name]
        if self.prompt is not None:
            updates["system_message"] = SystemMessage(content=self.prompt)
        return await handler(request.override(**updates) if updates else request)

    def refuse(self, call: dict[str, Any], name: str, why: str, message: str) -> ToolMessage:
        args = dict(call.get("args") or {})
        self.ctx.telemetry.emit("tool.call", tool=name, call_id=call.get("id"), status="denied", reason=why)
        trace_refusal(self.ctx, name, args, why, call.get("id"))
        return ToolMessage(content=message, tool_call_id=str(call.get("id") or ""), name=name, status="error")

    async def awrap_tool_call(self, request: Any, handler: Any) -> Any:
        call = request.tool_call
        name = str(call.get("name") or "?")
        surface = self.ctx.spec.surface
        if not self.offered(name):
            return self.refuse(call, name, "not_offered", f"`{name}` is not one of your tools. Use the tools you have.")
        if surface.writable is not None:
            if name == "execute":
                # a shell on a writable sandbox writes anywhere: not with a write allow-list. On a read-only sandbox it
                # writes nothing in the workspace, so the allow-list has nothing to guard: `sandbox:exec` decides
                if not sandbox_read_only(self.ctx):
                    return self.refuse(call, name, "not_writable",
                                       "You may not run shell commands that can write files.")
            elif writes_file(self.ctx, name, getattr(request, "tool", None)):
                paths = files_of(dict(call.get("args") or {}))
                bad = [p for p in paths if not path_writable(p, surface.writable)]
                if not paths or bad:
                    where = ", ".join(surface.writable) or "nowhere"
                    return self.refuse(call, name, "not_writable",
                                       f"You may not write {', '.join(bad) or 'that file'}. You may write only: {where}.")
        return await handler(request)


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
        narrowed = run_denied(ctx, name, permissions) if decision.allow else None
        if narrowed:
            decision = Decision(allow=False, reason=f"run_denied:{narrowed}", subject="run")
        ctx.telemetry.emit("authz", allow=decision.allow, reason=decision.reason, subject=decision.subject,
                           permission=permissions, tool=name, human=_id(ctx, "human"), holder=_id(ctx, "holder"))
        if decision.pause:
            raise RunPaused(decision.reason)
        if decision.allow:
            return await handler(request)
        ctx.telemetry.emit("tool.call", tool=name, call_id=call.get("id"), status="denied", reason=decision.reason)
        trace_refusal(ctx, name, dict(call.get("args") or {}), decision.reason, call.get("id"))
        return ToolMessage(content=f"Permission denied for `{name}` ({decision.reason}). Do not try to work around it; "
                                   "tell the person what you could not do.",
                           tool_call_id=str(call.get("id") or ""), name=name, status="error")


def run_denied(ctx: RunContext, tool: str, permissions: list[str]) -> str | None:
    """The run's own `deny` entry (`run(..., deny=[...])`) that matches this tool's name or one of the permissions it
    needs. It only narrows: it can refuse what the agent may do, never allow what it may not."""
    for pattern in ctx.run.deny:
        if fnmatch.fnmatchcase(tool, pattern) or any(fnmatch.fnmatchcase(p, normalize(pattern)) for p in permissions):
            return pattern
    return None


def _id(ctx: RunContext, party: str) -> str | None:
    identity = getattr(ctx.run.principal, party)
    return identity.id if identity else None


class Approvals(AgentMiddleware):
    """A LangGraph `interrupt()` before a gated tool. It sits inside Authz, so nobody is asked about a call that
    would be refused, and permissions are checked again when the answer comes back. Only this thread waits."""

    def __init__(self, ctx: RunContext) -> None:
        super().__init__()
        self.ctx = ctx

    def gated(self, tool: str, tool_object: Any = None) -> list[str] | None:
        """The approvals entries that match, or None. A tool marked `@needs_approval` always matches."""
        info = self.ctx.authorizer.tools.get(tool)
        marked = (info is not None and info.approval) or (tool_object is not None and declared_approval(tool_object))
        flagged = ["needs_approval"] if marked else []
        patterns = self.ctx.spec.approvals
        if not patterns:
            return flagged or None
        needed = self.ctx.authorizer.required(tool)[0] or []
        hits = [p for p in patterns if fnmatch.fnmatchcase(tool, p) or any(fnmatch.fnmatchcase(n, normalize(p)) for n in needed)]
        return [*flagged, *hits] or None

    def remembered(self, tool: str) -> bool:
        store = self.ctx.allowances
        return store is not None and tool in store.allowed(self.ctx.run.thread_id, self.ctx.owner_key())

    async def awrap_tool_call(self, request: Any, handler: Any) -> Any:
        call = request.tool_call
        name = str(call.get("name") or "?")
        hits = self.gated(name, getattr(request, "tool", None))
        if not hits:
            return await handler(request)
        if self.remembered(name):  # this principal answered "always" for this tool on this thread
            self.ctx.telemetry.emit("approval.remembered", tool=name, call_id=call.get("id"))
            return await handler(request)
        answer = interrupt({"kind": "approval", "id": str(call.get("id") or ""), "tool": name,
                            "args_preview": preview(call.get("args") or {}),
                            "args": clean(dict(call.get("args") or {}), APPROVAL_ARG_CHARS), "permissions": hits})
        decision = (answer or {}).get("decision") if isinstance(answer, dict) else answer
        self.ctx.telemetry.emit("approval.answered", tool=name, call_id=call.get("id"), decision=decision,
                                by=(answer or {}).get("by") if isinstance(answer, dict) else None)
        if decision == "always" and self.ctx.allowances is not None:
            self.ctx.allowances.allow(self.ctx.run.thread_id, self.ctx.owner_key(), name)
        if decision in ("approve", "always"):
            return await handler(request)
        note = (answer or {}).get("note") if isinstance(answer, dict) else None
        trace_refusal(self.ctx, name, dict(call.get("args") or {}), f"rejected by a person{': ' + note if note else ''}",
                      call.get("id"))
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

    def _trace_open(self, name: str, args: dict[str, Any], tool_object: Any) -> str | None:
        ctx = self.ctx
        if ctx.trace is None:
            return None
        writes = writes_file(ctx, name, tool_object)
        data: dict[str, Any] = {"tool": name, "args": args, "source": self.source(name, args)}
        if writes and files_of(args):
            data["files"] = files_of(args)
        try:
            return ctx.trace.open("edit" if writes else "tool", ctx.trace_role or ctx.spec.name, name,
                                  parent=ctx.trace_step, agent=ctx.spec.name, data=data)
        except Exception:  # noqa: BLE001 - the trace must never break a run
            log.exception("trace: tool step failed")
            return None

    def _trace_close(self, sid: str | None, status: str, result: str) -> None:
        if sid is None or self.ctx.trace is None:
            return
        try:
            self.ctx.trace.close(sid, status="error" if status != "ok" else "ok", data={"result": result})
        except Exception:  # noqa: BLE001
            log.exception("trace: tool step failed")

    async def awrap_tool_call(self, request: Any, handler: Any) -> Any:
        ctx, call = self.ctx, request.tool_call
        name, args = str(call.get("name") or "?"), dict(call.get("args") or {})
        show = ctx.capture != "metadata"
        if name == "task":
            ctx.telemetry.emit("subagent.start", subagent=args.get("subagent_type"), call_id=call.get("id"))
        if name == "write_todos":
            todos = [t for t in args.get("todos") or [] if isinstance(t, dict)]
            items = [{"text": preview(str(t.get("content", ""))), "status": t.get("status", "pending")} for t in todos]
            ctx.telemetry.emit("todo", count=len(todos), **({"items": items} if show else {}))
        ctx.telemetry.emit("tool.start", tool=name, call_id=call.get("id"), **({"args_preview": preview(args)} if show else {}))
        started = time.time()
        sid = self._trace_open(name, args, getattr(request, "tool", None))
        try:
            result = await handler(request)
        except NEVER_CATCH:
            self._trace_close(sid, "error", "stopped")
            raise
        except Exception as e:
            ctx.telemetry.emit("tool.call", tool=name, call_id=call.get("id"), source=self.source(name, args), status="error",
                               duration_ms=int((time.time() - started) * 1000), error=f"{type(e).__name__}: {e}"[:300])
            self._trace_close(sid, "error", f"{type(e).__name__}: {e}")
            raise
        messages = tool_messages(result)
        text = "".join(text_of(m.content) for m in messages)
        failed = any(m.status == "error" for m in messages)
        data = {"tool": name, "call_id": call.get("id"), "source": self.source(name, args),
                "status": "error" if failed else "ok", "duration_ms": int((time.time() - started) * 1000), "size_chars": len(text)}
        if show:
            data |= {"args_preview": preview(args), "output_preview": preview(text)}
        if ctx.capture == "full":
            data["output"] = text[:FULL_OUTPUT_CHARS]
        ctx.telemetry.emit("tool.call", **data)
        self._trace_close(sid, data["status"], text)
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
                delay = min(limits.retry_backoff_seconds * 2 ** attempt, limits.retry_backoff_max_seconds)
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
            return ToolMessage(content=hint_for(name, e), tool_call_id=str(call.get("id") or ""), name=name, status="error")


def hint_for(tool: str, e: BaseException) -> str:
    """A tool's exception as a message the model can act on: what failed, and what to do next by the kind of error."""
    text = f"{type(e).__name__}: {e}"[:600]
    low = text.lower()
    if isinstance(e, TimeoutError) or "timed out" in low:
        tip = "It took too long. Split the work into smaller steps, or ask for less at once."
    elif isinstance(e, PermissionError):
        tip = "It is not allowed. Do not work around it; say what you could not do."
    elif isinstance(e, (FileNotFoundError, LookupError)):
        tip = "Something it names does not exist. List or search first, then use the exact name or path."
    elif isinstance(e, (TypeError, ValueError)) or "validation" in low:
        tip = "Check the arguments against the tool's description and call it again with valid ones."
    else:
        tip = "Read the error, fix the cause and try once more; if it fails again, take another approach."
    return f"Tool `{tool}` failed: {text}\n{tip}"


class ParallelCap(AgentMiddleware):
    """At most `limits.max_parallel_tasks` sub-agent `task` calls run from one model reply. The others get a refusal
    saying to start them after these finish. The reply itself is never rewritten: every call gets its answer, so the
    conversation stays valid for every provider."""

    def __init__(self, ctx: RunContext, cap: int) -> None:
        super().__init__()
        self.ctx = ctx
        self.cap = cap

    @staticmethod
    def position(request: Any) -> int:
        """This call's place among the `task` calls of the reply it came from, or -1."""
        call_id = request.tool_call.get("id")
        for message in reversed(list((getattr(request, "state", None) or {}).get("messages") or [])):
            if isinstance(message, AIMessage) and any(c.get("id") == call_id for c in message.tool_calls):
                return [c.get("id") for c in message.tool_calls if c.get("name") == "task"].index(call_id)
        return -1

    async def awrap_tool_call(self, request: Any, handler: Any) -> Any:
        call = request.tool_call
        if call.get("name") != "task" or self.position(request) < self.cap:
            return await handler(request)
        self.ctx.telemetry.emit("task.capped", call_id=call.get("id"), cap=self.cap)
        return ToolMessage(content=f"Not started: at most {self.cap} sub-agent tasks run at once. Start this one again "
                                   "after the others have finished.",
                           tool_call_id=str(call.get("id") or ""), name="task", status="error")


def stack(ctx: RunContext, *, main: bool, extensions: Iterable[Any] = (), prompt: str | None = None) -> list[AgentMiddleware]:
    """ADK's own stack, then what a host adds (see `extension_middleware`), innermost. `prompt`: the main agent's
    whole system prompt when `surface.builtin_prompt` is false."""
    cap = ctx.spec.limits.max_parallel_tasks
    surface = ctx.spec.surface
    lean = surface.offered is not None or surface.writable is not None or bool(surface.descriptions) or (
        main and prompt is not None)
    # the surface sits outside Authz: a tool the agent was never offered is refused before anything else
    # the cap sits before approvals and telemetry: a task that is not started asks nobody and is no sub-agent run
    return [Limits(ctx, main=main), *([Inbox(ctx)] if main else []), ContextGuard(ctx), Redaction(),
            *([ToolSurface(ctx, prompt=prompt if main else None)] if lean else []), Authz(ctx),
            *([ParallelCap(ctx, cap)] if cap else []), Approvals(ctx), ToolTelemetry(ctx), SelfHeal(ctx),
            *extension_middleware(ctx, extensions, main=main)]


def extension_middleware(ctx: RunContext, extensions: Iterable[Any], *, main: bool) -> list[AgentMiddleware]:
    """A host's middleware, from `Agent(middleware=[...])`.

    An `AgentMiddleware` instance goes on the main agent only. A callable `factory(ctx, main)` is called every turn for
    the main agent (`main=True`) and once for the sub-agents' shared stack (`main=False`), and returns middleware, a
    list of them, or None. It runs inside ADK's own: limits, permissions, approvals and redaction have already applied
    to every call it sees. Tools it brings (`AgentMiddleware.tools`) go through the same enforcement as any other."""
    out: list[AgentMiddleware] = []
    for item in extensions:
        if isinstance(item, AgentMiddleware):
            made: Any = item if main else None
        elif callable(item):
            made = item(ctx, main)
        else:
            raise TypeError(f"middleware entries are AgentMiddleware or factory(ctx, main), not {type(item).__name__}")
        out += [m for m in (made if isinstance(made, (list, tuple)) else [made]) if m is not None]
    for m in out:
        hook = getattr(m, "on_tool_denied", None)
        if callable(hook) and hook not in ctx.denied_hooks:
            ctx.denied_hooks.append(hook)
    return out
