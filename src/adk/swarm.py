"""A swarm: a small team of agents run by code, not by a model, with an honest verdict loop.

    edit:      [context] -> coordinator plan -> worker(s) -> checks (the product's, e.g. tests)
               -> tester || reviewer (in parallel, fresh contexts) -> verdicts
               -> any FAIL / CHANGES / missing verdict / failed check: ONLY the findings and the current diff go back
                  to the worker, at most `max_rounds` rounds -> done, or not done (never "done" when a verdict failed)
    research:  [context] -> coordinator plan (may split the question) -> researchers in parallel -> merged answer
    review:    [context] -> coordinator plan -> reviewer (APPROVE / CHANGES) -> the report

Every role is an ADK `Agent` of its own: its own prompt, model tier, tools, `deny` list and lean tool surface
(`[surface]`: only its tools are offered; it writes only where `writable` says, nowhere by default except the worker).
Every assignment is a fresh run on a new thread, so a verifier never sees the worker's reasoning, only the change.
Roles, prompts, tools, tiers and the callbacks (context, checks, diff, files) come from the product. Every step goes
into one `adk.trace.Trace`.
"""

from __future__ import annotations

import asyncio
import inspect
import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Literal, Sequence

from .agent import Agent
from .compile import as_tool
from .sandbox.view import views
from .trace import Trace

SLOTS = ("coordinator", "worker", "tester", "reviewer", "researcher")
VERIFIERS = ("tester", "reviewer")
#: Default verdict words by slot: (accept, reject). The reply must end with a line `VERDICT: <word>`.
VERDICT_WORDS = {"tester": ("PASS", "FAIL"), "reviewer": ("APPROVE", "CHANGES")}
VERDICT = re.compile(r"VERDICT\s*:\s*\**\s*([A-Za-z_]+)\b", re.I)
DIFF_CHARS = 8000
CHECK_CHARS = 4000
_KEEP = object()  # role_sandbox: leave the agent's sandbox to agent_options


def verdict_of(text: str | None) -> str:
    """The last `VERDICT: X` line of a reply, lower case; `unknown` when there is none (a missing verdict fails)."""
    found = VERDICT.findall(text or "")
    return found[-1].lower() if found else "unknown"


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit // 2] + f"\n[... {len(text) - limit} characters cut ...]\n" + \
        text[-limit // 2:]


async def _maybe(fn: Callable[..., Any] | None, *args: Any) -> Any:
    if fn is None:
        return None
    result = fn(*args)
    return await result if inspect.isawaitable(result) else result


@dataclass
class Role:
    """One member of the team. Only `prompt` is required.

    `model`: a tier or id (resolved by ADK, or picked from the swarm's `models`), or a chat model object.
    `tools`: the role's own tools. `offered`: the tool names its model sees, built-ins included (default: the names of
    `tools`, so no built-in is offered unless listed). `writable`: path patterns it may write; default: anywhere for the
    worker, nowhere for every other role. `deny`, `permissions`: its ADK permissions. `verdict`: (accept, reject) words
    for a verifier. `spec`: any other `AgentSpec` field (limits, skills, exec_output...). `middleware`: the product's
    own.

    `sandbox`: this role's view of the team's sandbox (`Swarm(sandbox=...)`): "writable", "readonly", "none" (no
    sandbox: no `execute`), or a sandbox object of its own. Default with a team sandbox: writable for the worker,
    read-only for every other role. `agent_options`: more `Agent(...)` keywords for this role only (over the swarm's)."""

    prompt: str
    name: str | None = None
    model: Any = "mid"
    tools: Sequence[Any] = ()
    offered: list[str] | None = None
    builtin_prompt: bool = False
    writable: list[str] | None = None
    write_tools: list[str] = field(default_factory=list)
    deny: list[str] = field(default_factory=list)
    permissions: list[str] = field(default_factory=list)
    verdict: tuple[str, str] | None = None
    limits: dict[str, Any] = field(default_factory=dict)
    spec: dict[str, Any] = field(default_factory=dict)
    middleware: Sequence[Any] = ()
    sandbox: Any = None
    agent_options: dict[str, Any] = field(default_factory=dict)


SANDBOX_MODES = ("writable", "readonly", "none")


@dataclass
class CheckResult:
    """What the product's checks found (tests, a build, a linter). `passed=None`: nothing could be checked."""

    passed: bool | None
    output: str = ""
    command: str = ""


@dataclass
class SwarmResult:
    status: Literal["done", "not_done", "error"]
    output: str
    mode: str
    trace: Trace
    verdicts: dict[str, str] = field(default_factory=dict)
    rounds: int = 0
    findings: str = ""
    checks: CheckResult | None = None


class Swarm:
    """`Swarm(roles={"coordinator": Role(...), "worker": Role(...), "tester": Role(...), "reviewer": Role(...)},
    checks=run_tests, diff=current_diff)`, then `await swarm.arun("the task")`.

    Callbacks (sync or async): `context(request) -> str` (put into the first message of the roles in `context_roles`;
    default: the worker, the researchers, and the reviewer in review mode, not the coordinator), `plan_context(request,
    context) -> str` (what the coordinator gets instead, e.g. a short summary; default: only the `brief`), `checks(
    round, files) -> CheckResult | None`, `diff() -> str`, `files() -> list[str]`. Missing roles are skipped: without a
    coordinator there is no plan step; without verifiers only the checks decide; with neither, an edit is never
    reported done.
    """

    def __init__(self, roles: dict[str, Role], *, state_dir: str | Path, base_dir: str | Path | None = None,
                 models: dict[str, Any] | None = None, checks: Callable[..., Any] | None = None,
                 context: Callable[..., Any] | None = None, diff: Callable[..., Any] | None = None,
                 files: Callable[..., Any] | None = None, max_rounds: int = 3, max_parallel: int = 2,
                 parallel_edits: bool = False, sinks: Iterable[Any] = (), permission_map: Any = None,
                 decider: Any = None, name: str = "swarm", labels: dict[str, Any] | None = None,
                 agent_options: dict[str, Any] | None = None, sandbox: Any = None,
                 context_roles: Iterable[str] | None = None, plan_context: Callable[..., Any] | None = None) -> None:
        unknown = sorted(set(roles) - set(SLOTS))
        if unknown:
            raise ValueError(f"unknown role slots {unknown}: use {', '.join(SLOTS)}")
        for slot, role in roles.items():
            if isinstance(role.sandbox, str):
                if role.sandbox not in SANDBOX_MODES:
                    raise ValueError(f"role {slot}: sandbox is {', '.join(SANDBOX_MODES)} or a sandbox object, "
                                     f"not {role.sandbox!r}")
                if role.sandbox != "none" and sandbox is None:
                    raise ValueError(f"role {slot}: sandbox {role.sandbox!r} is a view of the team's sandbox: pass "
                                     "Swarm(sandbox=...)")
        if context_roles is not None:
            context_roles = list(context_roles)
            bad = sorted(set(context_roles) - set(SLOTS))
            if bad:
                raise ValueError(f"context_roles {bad}: use {', '.join(SLOTS)}")
        self.context_roles = context_roles  # None: the default (not the coordinator, not the edit verifiers)
        self.plan_context = plan_context
        self._brief = ""
        self.sandbox = sandbox  # the team's one sandbox; each role gets its own view of it (Role.sandbox)
        self._views = views(sandbox) if sandbox is not None else None
        if max_rounds < 1 or max_parallel < 1:
            raise ValueError("max_rounds and max_parallel must be at least 1")
        self.roles = dict(roles)
        self.state_dir = Path(state_dir)
        self.base_dir = Path(base_dir) if base_dir else None
        self.models = models
        self.checks, self.context, self.diff_fn, self.files_fn = checks, context, diff, files
        self.max_rounds, self.max_parallel, self.parallel_edits = max_rounds, max_parallel, parallel_edits
        self.sinks = list(sinks)
        self.permission_map, self.decider = permission_map, decider
        self.agent_options = dict(agent_options or {})  # more `Agent(...)` keywords for every role, e.g. a backend
        self.name = name
        self.labels = dict(labels or {})
        self._agents: dict[str, Agent] = {}
        self.trace: Trace | None = None

    def gets_context(self, slot: str, mode: str) -> bool:
        """Does this slot get the product's context in this mode? `context_roles`, or by default the worker, the
        researchers and (review mode) the reviewer: not the coordinator, and not the edit verifiers, who get the diff."""
        if self.context_roles is not None:
            return slot in self.context_roles
        return slot in ("worker", "researcher") or (slot == "reviewer" and mode == "review")

    # ---- the team -------------------------------------------------------------------------------------------
    def role_name(self, slot: str) -> str:
        return self.roles[slot].name or slot

    def agent(self, slot: str, index: int = 0) -> Agent:
        """The role's agent; parallel members of one slot get agents of their own."""
        key = f"{slot}{index or ''}"
        if key in self._agents:
            return self._agents[key]
        role = self.roles[slot]
        tools = [as_tool(t) for t in role.tools]
        offered = role.offered if role.offered is not None else [t.name for t in tools]
        writable = role.writable if role.writable is not None else (None if slot == "worker" else [])
        model_obj = None if isinstance(role.model, str) else role.model
        spec: dict[str, Any] = {
            "name": f"{self.name}-{key}"[:64], "prompt": role.prompt, "description": f"{self.name} {slot}",
            "model": role.model if isinstance(role.model, str) else "mid",
            "permissions": list(role.permissions), "deny": list(role.deny),
            "surface": {"offered": offered, "builtin_prompt": role.builtin_prompt, "writable": writable,
                        "write_tools": list(role.write_tools)},
            "limits": {"max_steps": 30, "per": "turn", "retry_backoff_seconds": 2, **role.limits},
            "telemetry": {"capture": "preview", "otel": False}, **role.spec}
        options = {**self.agent_options, **role.agent_options}
        view = self.role_sandbox(slot)
        if view is not _KEEP:
            options["sandbox"] = view
        built = Agent(spec, tools=tools, model=model_obj, models=None if model_obj is not None else self.models,
                      permission_map=self.permission_map, decider=self.decider, sinks=self.sinks,
                      state_dir=self.state_dir / key, base_dir=self.base_dir, middleware=list(role.middleware),
                      **options)
        self._agents[key] = built
        return built

    def role_sandbox(self, slot: str) -> Any:
        """The sandbox a role's agent gets: its own object, a view of the team's sandbox (writable for the worker,
        read-only for the others unless `Role.sandbox` says), None for "none". Without a team sandbox and without a
        `Role.sandbox`, nothing is decided here (`agent_options` may still pass one, as in 0.3.0)."""
        role = self.roles[slot]
        mode = role.sandbox
        if mode is not None and not isinstance(mode, str):
            return mode
        if mode == "none":
            return None
        if self._views is None:
            return _KEEP
        mode = mode or ("writable" if slot == "worker" else "readonly")
        return self._views[0] if mode == "readonly" else self._views[1]

    def close(self) -> None:
        """Stop the team's sandbox (the roles' views own nothing). Runs started later start it again."""
        if self.sandbox is not None:
            self.sandbox.close()

    async def assign(self, slot: str, message: str, *, title: str, index: int = 0, group: str | None = None,
                     round_no: int | None = None, user: Any = None, secrets: Iterable[str] = ()) -> tuple[str, str, str]:
        """One assignment = one fresh run on a new thread. Returns (step id, output, run status)."""
        trace = self.trace
        assert trace is not None
        name = self.role_name(slot)
        data: dict[str, Any] = {"assigned": message, "slot": slot}
        if round_no:
            data["round"] = round_no
        sid = trace.open("assign", name, title, group=group, data=data)
        try:
            agent = self.agent(slot, index)
            trace.get(sid).agent = agent.spec.name
            run = await agent.arun(message, thread_id=f"{slot}-{uuid.uuid4().hex[:12]}", user=user, trace=trace,
                                   trace_step=sid, trace_role=name, secrets=secrets)
            output, status = run.output or "", run.status
            if status != "done":
                output = (output + "\n" if output else "") + f"(run {status}: {run.stop_reason})"
        except Exception as e:  # noqa: BLE001 - one role failing is a failed step, never a crash of the swarm
            output, status = f"{type(e).__name__}: {e}"[:800], "error"
        trace.close(sid, status="ok" if status == "done" else "error", data={"output": output, "run_status": status})
        return sid, output, status

    # ---- the run --------------------------------------------------------------------------------------------
    def run(self, request: str, mode: str = "edit", **kwargs: Any) -> SwarmResult:
        return asyncio.run(self.arun(request, mode, **kwargs))

    async def arun(self, request: str, mode: Literal["edit", "research", "review"] = "edit", *,
                   brief: str | None = None, user: Any = None, secrets: Iterable[str] = (),
                   trace: Trace | None = None) -> SwarmResult:
        if mode not in ("edit", "research", "review"):
            raise ValueError("mode is edit, research or review")
        need = {"edit": "worker", "research": "researcher", "review": "reviewer"}[mode]
        if need not in self.roles:
            raise ValueError(f"mode {mode} needs a {need} role")
        secrets = list(secrets)
        self.trace = trace or Trace(request, labels={"mode": mode, "engine": "swarm", **self.labels})
        tr = self.trace
        try:
            context = await self._context(request, brief)
            steps, parallel = await self._plan(request, mode, context, user, secrets)
            if mode == "edit":
                result = await self._edit(request, context, steps, parallel, user, secrets)
            elif mode == "research":
                result = await self._research(request, context, steps, parallel, user, secrets)
            else:
                result = await self._review(request, context, steps, user, secrets)
        except Exception as e:  # noqa: BLE001 - the trace is still finished, and says why
            tr.add("error", "coordinator", f"stopped: {type(e).__name__}", status="error",
                   data={"error": f"{type(e).__name__}: {e}"[:1000]})
            result = SwarmResult("error", f"The run stopped: {type(e).__name__}: {e}", mode, tr)
        tr.finish(result.status, {"mode": mode, "rounds": result.rounds, "verdicts": result.verdicts})
        return result

    async def _context(self, request: str, brief: str | None) -> str:
        self._brief = brief or ""
        if self.context is None:
            return brief or ""
        tr = self.trace
        assert tr is not None
        sid = tr.open("context", "coordinator", "Context (product)")
        try:
            text = str(await _maybe(self.context, request) or "")
        except Exception as e:  # noqa: BLE001 - no context is not fatal
            tr.close(sid, status="error", data={"error": f"{type(e).__name__}: {e}"[:500]})
            return brief or ""
        tr.close(sid, data={"context": text})
        return "\n\n".join(t for t in (brief or "", text) if t)

    async def _plan(self, request: str, mode: str, context: str, user: Any,
                    secrets: list[str]) -> tuple[list[str], list[str]]:
        if "coordinator" not in self.roles:
            return [], []
        given = await self._plan_context(request, mode, context)
        msg = (f"Request ({mode}): {request}\n" + (f"Context:\n{given}\n" if given else "")
               + "Write the plan for the team: 2-5 numbered lines.")
        _, out, _ = await self.assign("coordinator", msg, title="Plan", user=user, secrets=secrets)
        steps = [re.sub(r"^\s*\d+[.)]\s*", "", ln).strip() for ln in out.splitlines() if re.match(r"^\s*\d+[.)]", ln)]
        parallel: list[str] = []
        if "PARALLEL:" in out:
            tail = out.split("PARALLEL:", 1)[1]
            parallel = [ln.strip()[1:].strip() for ln in tail.splitlines() if ln.strip().startswith("-")]
        parallel = [p for p in parallel if p][: self.max_parallel]
        assert self.trace is not None
        self.trace.add("plan", self.role_name("coordinator"), "Plan", data={"steps": steps[:8], "parallel": parallel})
        return steps[:8], parallel

    async def _plan_context(self, request: str, mode: str, context: str) -> str:
        """What the coordinator is told: the whole context only when it is in `context_roles`; else `plan_context`'s
        answer (a failing callback falls back to the brief), else the brief alone."""
        if self.gets_context("coordinator", mode):
            return context
        if self.plan_context is not None:
            try:
                return str(await _maybe(self.plan_context, request, context) or "")
            except Exception as e:  # noqa: BLE001 - a missing summary is not fatal
                assert self.trace is not None
                self.trace.add("context", "coordinator", "plan_context failed", status="error",
                               data={"error": f"{type(e).__name__}: {e}"[:500]})
        return self._brief

    def _accept(self, slot: str) -> str:
        role = self.roles[slot]
        return (role.verdict or VERDICT_WORDS.get(slot, ("PASS", "FAIL")))[0].lower()

    async def _workers(self, request: str, message: str, parts: list[str], round_no: int, user: Any,
                       secrets: list[str]) -> list[tuple[str, str, str]]:
        if round_no == 1 and self.parallel_edits and len(parts) > 1:
            jobs = [self.assign("worker", f"{message}\nYour part (others do the rest in parallel): {part}",
                                title=f"Work: {part[:60]}", index=i, group=f"w{round_no}", round_no=round_no,
                                user=user, secrets=secrets) for i, part in enumerate(parts)]
            return list(await asyncio.gather(*jobs))
        title = "Do the work" if round_no == 1 else "Fix the findings"
        return [await self.assign("worker", message, title=title, round_no=round_no, user=user, secrets=secrets)]

    async def _run_checks(self, round_no: int, files: list[str]) -> CheckResult | None:
        if self.checks is None:
            return None
        tr = self.trace
        assert tr is not None
        sid = tr.open("test", "checks", "Checks on the changed work", data={"round": round_no})
        try:
            got = await _maybe(self.checks, round_no, files)
            result = got if isinstance(got, CheckResult) or got is None else CheckResult(**got)
        except Exception as e:  # noqa: BLE001 - a check that cannot run is a failed check
            result = CheckResult(False, f"the checks could not run: {type(e).__name__}: {e}"[:1000])
        if result is None:
            tr.close(sid, status="unknown", data={"output": "nothing to check"})
            return None
        status = "pass" if result.passed else "fail" if result.passed is False else "unknown"
        tr.close(sid, status=status, data={"command": result.command, "passed": result.passed,
                                           "output": _cut(result.output, CHECK_CHARS)})
        return result

    async def _edit(self, request: str, context: str, steps: list[str], parallel: list[str], user: Any,
                    secrets: list[str]) -> SwarmResult:
        tr = self.trace
        assert tr is not None
        plan_text = "\n".join(f"{i}. {s}" for i, s in enumerate(steps, 1))
        verifiers = [s for s in VERIFIERS if s in self.roles]
        verdicts: dict[str, str] = {}
        outputs: dict[str, str] = {}
        findings, worker_out, worker_sid, check = "", "", "", None
        ok = False
        rnd = 0
        for rnd in range(1, self.max_rounds + 1):
            if rnd == 1:
                msg = (f"Task: {request}\n" + (f"Plan:\n{plan_text}\n" if plan_text else "")
                       + (f"<context>\n{context}\n</context>\n" if context and self.gets_context("worker", "edit")
                          else "") + "Do it now.")
            else:
                msg = (f"Task: {request}\nYour change did not pass yet. Fix ONLY these findings, nothing else:\n"
                       f"{findings}\nThe current diff:\n{_cut(await self._diff(), DIFF_CHARS) or '(no changes)'}")
            done = await self._workers(request, msg, parallel, rnd, user, secrets)
            worker_sid = done[0][0]
            worker_out = "\n\n".join(o for _, o, _ in done)
            worker_ok = all(st == "done" for _, _, st in done)
            files = list(await _maybe(self.files_fn) or [])
            if files:
                tr.update(worker_sid, files=files)
            diff = _cut(await self._diff(), DIFF_CHARS)
            check = await self._run_checks(rnd, files)
            check_note = ("(no checks were run)" if check is None else
                          f"`{check.command or 'checks'}`: {'PASSED' if check.passed else 'FAILED' if check.passed is False else 'NOT RUN'}"
                          f"\n```\n{_cut(check.output, CHECK_CHARS)}\n```")
            jobs, slots = [], []
            for slot in verifiers:
                accept, reject = (self.roles[slot].verdict or VERDICT_WORDS.get(slot, ("PASS", "FAIL")))
                vmsg = (f"Task: {request}\n"
                        + (f"<context>\n{context}\n</context>\n" if context and self.gets_context(slot, "edit") else "")
                        + f"The change:\n```diff\n{diff or '(no changes)'}\n```\n"
                        + (f"Checks run after the change: {check_note}\n" if slot == "tester" else "")
                        + f"End with exactly one line: `VERDICT: {accept}` or `VERDICT: {reject}`.")
                title = "Prove it works" if slot == "tester" else "Review the change"
                jobs.append(self.assign(slot, vmsg, title=title, group=f"r{rnd}", round_no=rnd, user=user,
                                        secrets=secrets))
                slots.append(slot)
            results = await asyncio.gather(*jobs)
            verdicts, outputs = {}, {}
            for slot, (_, out, _) in zip(slots, results):
                verdicts[slot] = verdict_of(out)
                outputs[slot] = out
                tr.add("verdict", self.role_name(slot), f"{self.role_name(slot)} {verdicts[slot].upper()}",
                       status=_verdict_status(verdicts[slot], self._accept(slot)), group=f"v{rnd}",
                       data={"round": rnd, "verdict": verdicts[slot],
                             ("evidence" if slot == "tester" else "findings"): out})
            failed = [s for s in slots if verdicts[s] != self._accept(s)]
            check_failed = check is not None and check.passed is False
            ok = worker_ok and not failed and not check_failed and bool(slots or check is not None)
            if ok:
                break
            findings = ""
            if not worker_ok:
                findings += f"Your run did not finish:\n{worker_out.strip()[-1500:]}\n"
            if check_failed:
                findings += f"Checks FAILED:\n{_cut(check.output, CHECK_CHARS)}\n"  # type: ignore[union-attr]
            for s in failed:
                findings += f"{self.role_name(s)} ({verdicts[s].upper()}):\n{outputs[s].strip()}\n"
            if not slots and check is None:
                findings += "Nothing could verify the change (no checks and no verifiers).\n"
                break
            if rnd < self.max_rounds:
                tr.add("loop", "coordinator", f"findings back to the {self.role_name('worker')} (round {rnd + 1})",
                       status="changes", data={"back_to": worker_sid, "findings": findings, "round": rnd + 1})
        status = "done" if ok else "not_done"
        verdict_line = ", ".join(f"{self.role_name(s)} {v.upper()}" for s, v in verdicts.items())
        if check is not None:
            verdict_line = (verdict_line + ", " if verdict_line else "") + \
                f"checks {'PASS' if check.passed else 'FAIL' if check.passed is False else 'NOT RUN'}"
        head = (f"DONE after {rnd} round(s): {verdict_line}." if ok else
                f"NOT DONE after {rnd} of {self.max_rounds} round(s): {verdict_line or 'nothing verified the change'}. "
                "The change is left as it is for a person to look at.")
        sections = [head, f"## {self.role_name('worker')}\n{worker_out.strip()}"]
        sections += [f"## {self.role_name(s)}\n{outputs[s].strip()}" for s in outputs]
        output = "\n\n".join(sections)
        tr.add("done", "coordinator", "DONE" if ok else "NOT DONE", status=status,
               data={"answer": output, "files": list(await _maybe(self.files_fn) or []),
                     "diff": _cut(await self._diff(), DIFF_CHARS)})
        return SwarmResult(status, output, "edit", tr, verdicts, rnd, "" if ok else findings, check)

    async def _diff(self) -> str:
        return str(await _maybe(self.diff_fn) or "")

    async def _research(self, request: str, context: str, steps: list[str], parallel: list[str], user: Any,
                        secrets: list[str]) -> SwarmResult:
        tr = self.trace
        assert tr is not None
        plan_text = "\n".join(f"{i}. {s}" for i, s in enumerate(steps, 1))
        questions = parallel if len(parallel) >= 2 else [request]
        group = "q" if len(questions) > 1 else None
        jobs = []
        for i, q in enumerate(questions):
            msg = (f"Question: {q}\n" + (f"(part of: {request})\n" if q != request else "")
                   + (f"Plan:\n{plan_text}\n" if plan_text else "")
                   + (f"<context>\n{context}\n</context>\n"
                      if context and self.gets_context("researcher", "research") else "") + "Answer it.")
            jobs.append(self.assign("researcher", msg, title=f"Research: {q[:60]}", index=i, group=group,
                                    user=user, secrets=secrets))
        results = await asyncio.gather(*jobs)
        out = results[0][1] if len(results) == 1 else "\n\n".join(
            f"## {q}\n{r[1].strip()}" for q, r in zip(questions, results))
        ok = all(r[2] == "done" for r in results)
        tr.add("done", "coordinator", "Answer ready" if ok else "Answer incomplete", status="done" if ok else "not_done",
               data={"answer": out})
        return SwarmResult("done" if ok else "not_done", out, "research", tr)

    async def _review(self, request: str, context: str, steps: list[str], user: Any,
                      secrets: list[str]) -> SwarmResult:
        tr = self.trace
        assert tr is not None
        accept, reject = self.roles["reviewer"].verdict or VERDICT_WORDS["reviewer"]
        plan_text = "\n".join(f"{i}. {s}" for i, s in enumerate(steps, 1))
        msg = (f"Task: {request}\n" + (f"Plan:\n{plan_text}\n" if plan_text else "")
               + (f"<context>\n{context}\n</context>\n" if context and self.gets_context("reviewer", "review")
                  else "")
               + f"Review what the task names. End with exactly one line: `VERDICT: {accept}` or `VERDICT: {reject}`.")
        _, out, run_status = await self.assign("reviewer", msg, title="Review", user=user, secrets=secrets)
        v = verdict_of(out)
        tr.add("verdict", self.role_name("reviewer"), f"{self.role_name('reviewer')} {v.upper()}",
               status=_verdict_status(v, accept.lower()), data={"verdict": v, "findings": out})
        ok = run_status == "done" and v in (accept.lower(), reject.lower())  # a report with a verdict is done work
        tr.add("done", "coordinator", "Report ready" if ok else "No verdict", status="done" if ok else "not_done",
               data={"answer": out})
        return SwarmResult("done" if ok else "not_done", out, "review", tr, {"reviewer": v})


def _verdict_status(verdict: str, accept: str) -> str:
    """The trace status of a verdict step: pass/approve when accepted, fail/changes when not, unknown when missing."""
    if verdict == "unknown":
        return "unknown"
    if verdict == accept:
        return "approve" if accept == "approve" else "pass"
    return "changes" if accept == "approve" else "fail"
