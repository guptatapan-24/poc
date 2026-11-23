"""`Agent`: the one object a user touches. `Agent(name=..., prompt=...).run("...")` is all it takes."""

from __future__ import annotations

import asyncio
import fnmatch
import json
from pathlib import Path
from typing import Any, Callable, Iterable

from langchain.agents.middleware import AgentMiddleware

from .auth import Authenticator
from .authz import (BUILTIN_TOOLS, INTERNAL_TOOLS, Authorizer, Identity, PermissionMap, PolicyDecider, Principal, ToolInfo,
                    normalize)
from .compile import as_tool, tool_registry
from .context import RunRecord, RunStore
from .errors import ConfigError
from .mcp import Attached, attach_one
from .runner import Runner
from .sandbox import EXEC_PERMISSION, Sandbox, network_tool, supports_network
from .sandbox import from_spec as sandbox_from_spec
from .spec import AgentSpec
from .telemetry import JsonlSink, OtelSink, Telemetry, TelemetrySink
from .workspace import resolve_root


class Agent:
    """Declare it with keywords, an `AgentSpec`, or `Agent.from_file("agent.toml")`.

    Only `name` and `prompt` are required. In Python you may add `tools`, a `model` object, a `permission_map`, a
    `decider` (a host answering permission checks), `sinks` and `on_pause` (called when a run needs a person).

    A product built on ADK extends it here, without forking: `middleware` (instances, or `factory(ctx, main)` called
    every turn; see `adk.middleware.extension_middleware`) and `pitfalls_from` (`fn(run) -> list[str]`, lessons added
    to the prompt). A run's `meta` carries the product's own labels to its middleware.

    `workspace` (a spec field, so also `Agent(workspace="dir")`): a folder on disk the file tools work in. `sandbox`: an
    `adk.sandbox` backend (or anything with that protocol) the `execute` tool runs commands in; `[sandbox]` in the
    spec builds one. See docs/workspace.md and docs/sandbox.md. `close()` stops the sandbox.
    """

    def __init__(self, spec: AgentSpec | dict[str, Any] | None = None, *, tools: Iterable[Any] = (), model: Any = None,
                 models: dict[str, Any] | None = None, permission_map: PermissionMap | None = None,
                 decider: PolicyDecider | None = None, sinks: Iterable[TelemetrySink] = (),
                 on_pause: Callable[[RunRecord, str], None] | None = None, state_dir: str | Path | None = None,
                 base_dir: str | Path | None = None, http: Any = None, middleware: Iterable[Any] = (),
                 pitfalls_from: Callable[[RunRecord], Iterable[str]] | None = None, sandbox: Any = None,
                 **fields: Any) -> None:
        if isinstance(spec, AgentSpec):
            if fields:
                raise ConfigError(f"Pass either a spec or fields, not both: {', '.join(fields)}")
            self.spec = spec
        else:
            self.spec = AgentSpec.build({**(spec or {}), **fields})
        self.tools = [as_tool(t) for t in tools]
        taken = sorted({t.name for t in self.tools} & (set(BUILTIN_TOOLS) | INTERNAL_TOOLS))
        if taken:
            raise ConfigError(f"These tool names belong to ADK or deepagents, pick others: {', '.join(taken)}")
        self.model, self.models = model, models
        self.on_pause = on_pause
        self.middleware = list(middleware)
        if any(not (isinstance(m, AgentMiddleware) or callable(m)) for m in self.middleware):
            raise ConfigError("middleware entries are AgentMiddleware instances or factory(ctx, main) callables.")
        self.pitfalls_from = pitfalls_from
        self.base_dir = Path(base_dir) if base_dir else Path.cwd()
        self.workspace = resolve_root(self.spec.workspace.path, self.base_dir) if self.spec.workspace else None
        self.sandbox = sandbox if sandbox is not None else sandbox_from_spec(self.spec, self.base_dir)
        if self.sandbox is not None and not isinstance(self.sandbox, Sandbox):
            raise ConfigError("sandbox must have the adk.sandbox.Sandbox members (exec, ensure, read_file, ...).")
        self.spec._sandbox = self.sandbox
        self.sandbox_tools = [network_tool(self.sandbox)] if self.sandbox is not None and supports_network(self.sandbox) else []
        self.state_dir = Path(state_dir) if state_dir else Path.cwd() / ".adk" / self.spec.name
        self.extra_sinks = list(sinks)
        pmap = self.spec.permission_map
        if permission_map is None and pmap is not None:
            permission_map = PermissionMap(pmap.roles, tools=pmap.tools, allowances=pmap.allowances)
        self.permission_map = permission_map
        self.authenticator = Authenticator(self.spec, http=http)  # refuses auth "none" in production, right here
        self.store = RunStore(self.state_dir)
        self.revoked_file = self.state_dir / "revoked.json"
        revoked = set(json.loads(self.revoked_file.read_text(encoding="utf-8"))) if self.revoked_file.exists() else set()
        self.authorizer = Authorizer(permission_map=permission_map, decider=decider, tools=self._registry([]),
                                     revoked=revoked)
        self.runner = Runner(self)
        self._attached: dict[str, Attached] = {}
        self.mcp_report: list[dict[str, Any]] = []

    @classmethod
    def from_file(cls, path: str | Path, **kwargs: Any) -> Agent:
        path = Path(path).resolve()
        kwargs.setdefault("base_dir", path.parent)
        kwargs.setdefault("state_dir", path.parent / ".adk" / path.stem)
        return cls(AgentSpec.from_toml(path), **kwargs)

    # ---- running, from sync code ------------------------------------------------------------------------
    def run(self, text: str, *, user: Any = None, thread_id: str | None = None, continuous: bool | None = None,
            brief: str | None = None, plan: bool | None = None, meta: dict[str, Any] | None = None,
            **options: Any) -> RunRecord:
        """Runs until the run ends, or needs an approval or a person. `.output` holds the reply.

        `user`: a bearer token (the human on whose behalf this runs; none means autonomous). With auth "none", an
        `Identity` is accepted too, for development. `plan` overrides `plan.enabled` for this run, `brief` is background
        for the plan and the work, `meta` the host's own labels. In async code use `await agent.arun(...)`.
        `options` are those of `arun`: trace, trace_step, trace_role, sinks, secrets, deny, middleware.
        """
        return asyncio.run(self.arun(text, user=user, thread_id=thread_id, continuous=continuous, brief=brief, plan=plan,
                                     meta=meta, **options))

    def approve(self, run_id: str, approval_id: str, decision: str = "approve", *, by: str | None = None, note: str | None = None,
                plan: list[str] | None = None) -> RunRecord:
        """A tool call: approve, always or reject. The plan (`approval_id="plan"`): approve (`plan` = edited steps),
        revise (`note` = the change) or reject."""
        return asyncio.run(self.aapprove(run_id, approval_id, decision, by=by, note=note, plan=plan))

    def resume(self, run_id: str, *, user: Any = None) -> RunRecord:
        return asyncio.run(self.aresume(run_id, user=user))

    def cancel(self, run_id: str) -> RunRecord:
        return asyncio.run(self.runner.cancel(run_id))

    def serve(self, host: str = "127.0.0.1", port: int = 8000, **uvicorn_options: Any) -> None:
        import uvicorn

        from .server import create_app

        uvicorn.run(create_app(self), host=host, port=port, **uvicorn_options)

    # ---- running, from async code -----------------------------------------------------------------------
    async def acancel(self, run_id: str, reason: str = "cancelled") -> RunRecord:
        return await self.runner.cancel(run_id, reason)

    async def principal_for(self, user: Any) -> Principal:
        if isinstance(user, Identity):
            if self.spec.auth.mode != "none":
                raise ConfigError("With auth enabled, pass a token as `user`, not an Identity.")
            principal = await self.authenticator.principal(None)
            return principal.model_copy(update={"human": user, "delegation": "direct"})
        return await self.authenticator.principal(user)

    async def arun(self, text: str, *, user: Any = None, thread_id: str | None = None, continuous: bool | None = None,
                   run_id: str | None = None, brief: str | None = None, plan: bool | None = None,
                   meta: dict[str, Any] | None = None, trace: Any = None, trace_step: str | None = None,
                   trace_role: str | None = None, sinks: Iterable[TelemetrySink] = (),
                   secrets: Iterable[str] = (), deny: Iterable[str] = (), middleware: Iterable[Any] = ()) -> RunRecord:
        """See `run`. `trace` (an `adk.trace.Trace`): record into the host's trace, under `trace_step` (else a new
        `assign` step) as `trace_role`; without one the run keeps its own (`agent.trace(run_id)`). `sinks`: telemetry
        sinks for this run only. `secrets`: values masked everywhere from now on (redaction, process-wide). `deny`:
        tool names or permissions refused for this run only (narrows, never widens). `middleware`: extension middleware
        for this run only."""
        run = await self.runner.start(text, await self.principal_for(user), thread_id=thread_id, continuous=continuous,
                                      run_id=run_id, brief=brief, plan=plan, meta=meta, trace=trace,
                                      trace_step=trace_step, trace_role=trace_role, sinks=sinks, secrets=secrets,
                                      deny=deny, middleware=middleware)
        return await self.runner.wait(run.id)

    async def aapprove(self, run_id: str, approval_id: str, decision: str = "approve", *, by: str | None = None, note: str | None = None,
                       plan: list[str] | None = None) -> RunRecord:
        await self.runner.approve(run_id, approval_id, decision, by=by, note=note, plan=plan)
        return await self.runner.wait(run_id)

    async def aresume(self, run_id: str, *, user: Any = None) -> RunRecord:
        principal = await self.principal_for(user) if user is not None else None
        await self.runner.resume(run_id, principal=principal)
        return await self.runner.wait(run_id)

    def get(self, run_id: str) -> RunRecord | None:
        return self.store.get(run_id)

    def events(self, run_id: str) -> list[dict[str, Any]]:
        return self.store.event_log(run_id)

    def trace(self, run_id: str) -> Any:
        """The run's own trace (`adk.trace.Trace`), live or from `<state_dir>/runs/<id>.trace.json`; None for a run that
        recorded into a host's trace, or an unknown run."""
        return self.runner.trace_of(run_id)

    # ---- control ----------------------------------------------------------------------------------------
    def revoke(self, identity_id: str) -> None:
        """This identity is gone: every run that involves it pauses at its next step, and on_pause is called."""
        self.authorizer.revoked.add(identity_id)
        self.revoked_file.write_text(json.dumps(sorted(self.authorizer.revoked)), encoding="utf-8")

    def restore(self, identity_id: str) -> None:
        self.authorizer.revoked.discard(identity_id)
        self.revoked_file.write_text(json.dumps(sorted(self.authorizer.revoked)), encoding="utf-8")

    def kill(self, reason: str = "kill switch") -> None:
        """Stops every run and refuses new ones, across restarts too, until `revive`."""
        asyncio.run(self.runner.kill(reason))

    def revive(self) -> None:
        self.runner.revive()

    # ---- wiring -----------------------------------------------------------------------------------------
    def sinks_for(self, *, for_run: bool = True) -> list[TelemetrySink]:
        sinks: list[TelemetrySink] = [*([_StoreSink(self.store)] if for_run else []), *self.extra_sinks]
        if self.spec.telemetry.otel:
            sinks.append(OtelSink())
        if self.spec.telemetry.jsonl:
            path = Path(self.spec.telemetry.jsonl)
            sinks.append(JsonlSink(path if path.is_absolute() else self.base_dir / path))
        return sinks

    async def attach(self, telemetry: Telemetry | None = None) -> list[Any]:
        """Custom tools plus MCP tools. Servers that are up stay attached; failed ones are tried again next turn."""
        reports = []
        for entry in self.spec.mcp:
            name = entry if isinstance(entry, str) else entry.name
            known = self._attached.get(name)
            if not (known and known.ok):
                known = self._attached[name] = await attach_one(entry, self.authenticator)
                if telemetry:
                    telemetry.emit("mcp.attach", **known.report())
                if not known.ok and known.server.required:
                    raise ConfigError(f"Required MCP server {name} did not attach: {known.error}")
            reports.append(known.report())
        self.mcp_report = reports
        self.authorizer.tools = self._registry(list(self._attached.values()))
        return [*self.tools, *self.sandbox_tools, *(t for a in self._attached.values() for t in a.tools)]

    def _registry(self, attached: list[Attached]) -> dict[str, ToolInfo]:
        """The tools and what they require. With a sandbox, deepagents' `execute` runs in it and needs sandbox:exec."""
        out = tool_registry([*self.tools, *self.sandbox_tools], attached)
        if self.sandbox is not None:
            out["execute"] = ToolInfo("execute", "sandbox", [EXEC_PERMISSION])
        return out

    def close(self) -> None:
        """Stop the agent's sandbox, if it has one. Runs started later start it again."""
        if self.sandbox is not None:
            self.sandbox.close()

    async def capabilities(self, principal: Principal | None = None) -> dict[str, Any]:
        """What this agent is made of, and what it may do for this principal. Local answers; a decider may narrow further."""
        await self.attach()
        principal = principal or await self.authenticator.principal(None)
        authz = self.authorizer
        tools = []
        names = {**{n: None for n in BUILTIN_TOOLS}, **authz.tools}
        required: set[str] = set()
        for name in names:
            info = authz.tools.get(name)
            needed, why = authz.required(name)
            required |= set(needed or [])
            tools.append({"name": name, "source": info.source if info else ("subagent" if name == "task" else "builtin"),
                          "requires": needed, "undeclared": why == "undeclared_tool",
                          "needs_approval": bool(info and info.approval) or any(
                              fnmatch.fnmatchcase(p, normalize(a)) or fnmatch.fnmatchcase(p, a)
                              for a in self.spec.approvals for p in [name, *(needed or [])])})
        declared = {normalize(p) for p in self.spec.permissions}
        granted = {p: d.allow for p, d in authz.effective(principal, required | declared).items()}
        return {"agent": self.spec.name, "version": self.spec.version, "tools": tools,
                "skills": self.spec.skills, "knowledge": self.spec.knowledge, "mcp": self.mcp_report,
                "subagents": [s.name for s in self.spec.subagents],
                "permissions": {"required": sorted(required), "declared": sorted(declared), "granted": sorted(p for p, ok in granted.items() if ok),
                                "denied": sorted(p for p, ok in granted.items() if not ok)},
                "holder": principal.holder.id if principal.holder else None, "human": principal.human.id if principal.human else None}


class _StoreSink:
    def __init__(self, store: RunStore) -> None:
        self.store = store

    def emit(self, event: dict[str, Any]) -> None:
        self.store.append_event(event)
