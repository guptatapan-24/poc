"""Runs: repeated checkpointed turns on one thread, never one endless model call.

A watchdog tracks progress, not liveness: something new from the model or a tool. No progress means restart from the
checkpoint; after `max_failures` the run pauses and calls the host's hook. A turn may run a tool again after a crash
if its result was not yet checkpointed, so tools with side effects should be idempotent.
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timezone
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import tool
from langgraph.types import Command

from . import pitfalls, redaction
from .compile import _resolve, build_graph, open_checkpointer
from .context import TERMINAL, Approval, RunContext, RunRecord, principal_key
from .cron import Cron
from .errors import ConfigError, LimitExceeded, RunPaused, RunStopped, Stalled
from .middleware import STEER
from .models import resolve_model
from .planner import PLAN_APPROVAL, clean_steps, make_plan, plan_message, revise_plan
from .spec import parse_duration
from .telemetry import ModelCallRecorder, Telemetry, preview, text_of
from .trace import Trace

log = logging.getLogger("adk")
TICK_SECONDS = 0.1
GOAL_NOTE = "You work in repeated turns on one goal. When the goal is fully done, call `goal_done` with a short summary."
CONTINUE = "Continue working towards the goal."
#: How a run ended -> the trace: (kind of the closing step, its status and the trace's).
TRACE_END = {"done": ("done", "done"), "failed": ("error", "error"), "stopped": ("done", "stopped"),
             "cancelled": ("done", "cancelled")}


class _TraceLink:
    """Where one run records its steps: its own trace (`owned`), or a trace the host passed in."""

    def __init__(self, trace: Trace, step: str, *, owned: bool, opened: bool, role: str | None) -> None:
        self.trace, self.step, self.owned, self.opened, self.role = trace, step, owned, opened, role


class Conflict(Exception):
    """The request does not fit the run's state. The message is safe to show."""


class ThreadForbidden(Conflict):
    """The thread belongs to another principal. HTTP 403."""


class Runner:
    def __init__(self, agent: Any) -> None:
        self.agent = agent
        self.store = agent.store
        self.contexts: dict[str, RunContext] = {}
        self.tasks: dict[str, asyncio.Task[None]] = {}
        self.traces: dict[str, _TraceLink] = {}
        self.run_sinks: dict[str, list[Any]] = {}
        self.run_middleware: dict[str, list[Any]] = {}
        self.kill_file = agent.state_dir / "killed"
        self.kill_reason: str | None = self.kill_file.read_text(encoding="utf-8") if self.kill_file.exists() else None

    # ---- the public verbs -------------------------------------------------------------------------------
    async def start(self, text: str, principal: Any, *, thread_id: str | None = None, continuous: bool | None = None,
                    trigger: str = "manual", wait_first: bool = False, run_id: str | None = None,
                    brief: str | None = None, plan: bool | None = None, meta: dict[str, Any] | None = None,
                    trace: Trace | None = None, trace_step: str | None = None, trace_role: str | None = None,
                    sinks: Any = (), secrets: Any = (), deny: Any = (), middleware: Any = ()) -> RunRecord:
        """`plan` overrides `plan.enabled` for this run; `brief` is background for the plan and the work; `meta` is the
        host's own labels (e.g. what kind of turn this is), read by its middleware through `ctx.run.meta`.

        `trace`: record this run into the host's trace, under `trace_step` (else under a new `assign` step), with
        `trace_role` as the role; without one the run keeps a trace of its own (`Agent.trace(run_id)`). `sinks`:
        telemetry sinks for this run only. `secrets`: values to mask from now on (see `adk.redaction.add_values`).
        `deny`: tool names or permissions refused for this run only. `middleware`: extension middleware for this run
        only, after the agent's own (see `Agent(middleware=...)`)."""
        if secrets:
            redaction.add_values(secrets)
        if self.kill_reason:
            raise Conflict(f"This agent was killed: {self.kill_reason}")
        spec = self.agent.spec
        if spec.auth.mode != "none" and principal.holder is None:  # every deployed agent answers to someone
            raise ConfigError(f'Auth mode "{spec.auth.mode}" needs a holder: add [holder] id = "..." to the spec, or a holder claim to the token.')
        run = RunRecord(agent=spec.name, input=text, trigger=trigger, principal=principal,
                        continuous=spec.trigger.continuous if continuous is None else continuous,
                        planning=spec.plan.enabled if plan is None else plan, brief=brief, meta=dict(meta or {}),
                        deny=[str(d) for d in deny or ()])
        if run_id:  # the host's own name for this run: started again elsewhere, it finds its own turns in the checkpoint
            run.id = run_id
        run.thread_id = thread_id or run.id
        owner = principal_key(principal, local=spec.auth.mode == "none")
        if thread_id:
            recorded = self.store.thread_owner(thread_id)
            if recorded is not None and recorded != owner:
                raise ThreadForbidden("That thread belongs to someone else.")
            human = principal.human.id if principal.human else None
            for other in self.store.all():  # threads used before owners were recorded
                if other.thread_id != thread_id or other.id == run.id:
                    continue
                if (other.principal.human.id if other.principal.human else None) != human:
                    raise ThreadForbidden("That thread belongs to someone else.")
                if other.status in ("running", "idle", "waiting_approval"):
                    raise Conflict("That thread already has an active run.")
        self.store.claim_thread(run.thread_id, owner)
        self.store.save(run)
        self.run_sinks[run.id] = list(sinks or ())
        if middleware:
            self.run_middleware[run.id] = list(middleware)
        self._link_trace(run, text, trace, trace_step, trace_role)
        ctx = self._context(run)
        ctx.telemetry.emit("run.start", trigger=trigger, continuous=run.continuous, thread_id=run.thread_id,
                           human=principal.human.id if principal.human else None,
                           holder=principal.holder.id if principal.holder else None, delegation=principal.delegation)
        self._spawn(run, text, wait_first=wait_first)
        return run

    async def wait(self, run_id: str) -> RunRecord:
        task = self.tasks.get(run_id)
        if task:
            await asyncio.wait({task})
        return self._get(run_id)

    async def approve(self, run_id: str, approval_id: str, decision: str, *, by: str | None = None, note: str | None = None,
                      plan: list[str] | None = None) -> RunRecord:
        """A tool call: approve, always (approve, and do not ask again for this tool on this thread) or reject.
        The plan (`approval_id="plan"`): approve, with `plan` the edited steps if any; revise, with `note` the change
        to make (one more planning call, then it waits again); or reject, which ends the run."""
        run = self._get(run_id)
        if run.status != "waiting_approval":
            raise Conflict(f"This run is {run.status}, not waiting for an approval.")
        item = next((a for a in run.approvals if a.id == approval_id), None)
        if item is None:
            raise Conflict("No such approval on this run.")
        if item.tool == PLAN_APPROVAL and item.interrupt_id == "":
            return await self._answer_plan(run, decision, by=by, note=note, steps=plan)
        if decision not in ("approve", "reject", "always"):
            raise Conflict("decision must be approve, always or reject.")
        item.decision, item.by, item.note = decision, by, note  # type: ignore[assignment]
        self.store.save(run)
        if all(a.decision for a in run.approvals):  # parallel calls wait for each other, on this thread only
            answers = {a.interrupt_id: {"decision": a.decision, "by": a.by, "note": a.note} for a in run.approvals}
            run.approvals, run.status = [], "running"
            self.store.save(run)
            self._spawn(run, None, command=Command(resume=answers))
        return run

    async def resume(self, run_id: str, *, principal: Any = None) -> RunRecord:
        """After a pause or a crash: continue from the checkpoint. A new principal renews a human's token."""
        run = self._get(run_id)
        if run.status in TERMINAL:
            raise Conflict(f"This run is {run.status} and cannot be resumed.")
        if run_id in self.tasks:
            raise Conflict("This run is already running.")
        if any(a.tool == PLAN_APPROVAL and a.interrupt_id == "" for a in run.approvals):
            raise Conflict("This run waits for its plan to be approved, revised or rejected.")
        if principal is not None:
            old, new = run.principal.human, principal.human
            if (old.id if old else None) != (new.id if new else None):
                raise Conflict("Only the same person can renew this run.")
            run.principal = principal
        run.failures, run.stop_reason = 0, None
        was = run.status
        run.status = "running"
        self.store.save(run)
        ctx = self._context(run)
        ctx.stop_requested = None
        ctx.telemetry.emit("resume", was=was, turns=run.turns)
        paced = self.agent.spec.trigger.every or self.agent.spec.trigger.cron
        self._spawn(run, self._first_text(run) if run.turns == 0 else self.agent.spec.trigger.input if paced else CONTINUE)
        return run

    @staticmethod
    def _first_text(run: RunRecord) -> str | None:
        """The first turn's message: the request, or the request with its approved plan."""
        if run.plan is not None and run.plan.status == "approved":
            return plan_message(run.input or "", run.plan, run.brief)
        return run.input

    async def cancel(self, run_id: str, reason: str = "cancelled") -> RunRecord:
        run = self._get(run_id)
        if run.status in TERMINAL:
            return run
        if run_id in self.tasks:
            self._context(run).stop_requested = reason  # the driver sees it within a tick
            await self.wait(run_id)
        else:
            self._finish(self._context(run), "cancelled", reason)
        return run

    async def message(self, run_id: str, text: str) -> RunRecord:
        run = self._get(run_id)
        if run.status in TERMINAL:
            raise Conflict(f"This run is {run.status}.")
        run.inbox.append(text)
        self.store.save(run)
        return run

    async def kill(self, reason: str = "kill switch") -> None:
        """Stops every run and refuses new ones, across restarts too, until `revive`."""
        self.kill_reason = reason
        self.kill_file.write_text(reason, encoding="utf-8")
        for run in self.store.all():
            if run.status not in TERMINAL:
                await self.cancel(run.id, reason)

    def revive(self) -> None:
        self.kill_reason = None
        self.kill_file.unlink(missing_ok=True)

    # ---- internals --------------------------------------------------------------------------------------
    # ---- the run trace ------------------------------------------------------------------------------------
    def trace_path(self, run_id: str) -> Any:
        return self.store.root / f"{run_id}.trace.json"

    def _link_trace(self, run: RunRecord, text: str, trace: Trace | None, step: str | None, role: str | None) -> None:
        name = self.agent.spec.name
        if trace is None:
            labels = {"agent": name, **{k: v for k, v in run.meta.items() if isinstance(v, (str, int, float, bool))}}
            own = Trace(text, run_id=run.id, labels=labels)
            self.traces[run.id] = _TraceLink(own, own.root, owned=True, opened=False, role=role)
            own.save(self.trace_path(run.id))
            return
        opened = step is None
        if step is None:
            step = trace.open("assign", role or name, f"run of {name}", agent=name, data={"assigned": text})
        trace.update(step, run_id=run.id)
        self.traces[run.id] = _TraceLink(trace, step, owned=False, opened=opened, role=role)

    def trace_of(self, run_id: str) -> Trace | None:
        link = self.traces.get(run_id)
        if link is not None:
            return link.trace
        path = self.trace_path(run_id)
        return Trace.load(path) if len(run_id) == 32 and run_id.isalnum() and path.exists() else None

    def _trace_link(self, run: RunRecord) -> _TraceLink | None:
        link = self.traces.get(run.id)
        if link is None and run.status not in TERMINAL and self.trace_path(run.id).exists():  # picked up after a restart
            try:
                own = Trace.load(self.trace_path(run.id))
                link = self.traces[run.id] = _TraceLink(own, own.root, owned=True, opened=False, role=None)
            except (OSError, ValueError, KeyError, TypeError):
                log.exception("trace: cannot read %s", self.trace_path(run.id))
        return link

    def _trace_save(self, run: RunRecord, *, waiting: bool = False) -> None:
        link = self.traces.get(run.id)
        if link is None or not link.owned:
            return
        if waiting:
            link.trace.status = "waiting"
        try:
            link.trace.save(self.trace_path(run.id))
        except OSError:
            log.exception("trace: cannot save")

    def _trace_end(self, run: RunRecord, status: str, reason: str | None) -> None:
        link = self.traces.pop(run.id, None)
        if link is None:
            return
        try:
            kind, outcome = TRACE_END.get(status, ("done", "stopped"))
            role = link.role or self.agent.spec.name
            data = {"run_id": run.id, "run_status": status, "reason": reason, "answer": run.output}
            if link.owned:
                link.trace.add(kind, role, "Done" if outcome == "done" else f"Ended: {status}", status=outcome,
                               agent=self.agent.spec.name, data=data)
                link.trace.finish(outcome, {"turns": run.turns, "steps": run.steps,
                                            "spend_usd": round(run.spend_usd, 6), "reason": reason})
                link.trace.save(self.trace_path(run.id))
            elif link.opened:
                link.trace.close(link.step, status="ok" if status == "done" else "error",
                                 data={"run_status": status, "reason": reason, "output": run.output})
            else:
                link.trace.update(link.step, run_status=status, run_reason=reason)
        except Exception:  # noqa: BLE001 - the trace must never change how a run ends
            log.exception("trace: closing failed")

    def _get(self, run_id: str) -> RunRecord:
        run = self.store.get(run_id)
        if run is None:
            raise KeyError(run_id)
        return run

    def _context(self, run: RunRecord) -> RunContext:
        ctx = self.contexts.get(run.id)
        if ctx is None:
            telemetry = Telemetry(run.id, run.agent, [*self.agent.sinks_for(), *self.run_sinks.get(run.id, ())])
            telemetry.seq = len(self.store.event_log(run.id))
            ctx = RunContext(spec=self.agent.spec, run=run, telemetry=telemetry, authorizer=self.agent.authorizer,
                             save=self.store.save, killed=lambda: self.kill_reason, allowances=self.store)
            link = self._trace_link(run)
            if link is not None:
                ctx.trace, ctx.trace_step, ctx.trace_role = link.trace, link.step, link.role
            self.contexts[run.id] = ctx
        return ctx

    def _spawn(self, run: RunRecord, text: str | None, command: Any = None, wait_first: bool = False) -> None:
        task = asyncio.create_task(self._drive(run, text, command, wait_first))
        self.tasks[run.id] = task
        task.add_done_callback(lambda _: self.tasks.pop(run.id, None))

    def _finish(self, ctx: RunContext, status: Any, reason: str | None) -> None:
        run = ctx.run
        ctx.end_turn()
        run.status, run.stop_reason, run.next_turn_at = status, reason, None
        self.store.save(run)
        ctx.telemetry.emit("run.end", status=status, reason=reason, turns=run.turns, steps=run.steps, tokens_in=run.tokens_in,
                           tokens_out=run.tokens_out, spend_usd=round(run.spend_usd, 6), active_seconds=round(run.active_seconds, 3))
        self._trace_end(run, status, reason)
        self.run_sinks.pop(run.id, None)
        self.run_middleware.pop(run.id, None)
        self.contexts.pop(run.id, None)

    def _pause(self, ctx: RunContext, reason: str) -> None:
        run = ctx.run
        ctx.end_turn()
        run.status, run.stop_reason, run.next_turn_at = "paused", reason, None
        self.store.save(run)
        ctx.telemetry.emit("run.paused", reason=reason, failures=run.failures)
        self._trace_save(run, waiting=True)
        self.contexts.pop(run.id, None)
        hook = self.agent.on_pause
        if hook:
            try:
                hook(run, reason)
            except Exception:  # noqa: BLE001 - a broken hook must not change the outcome
                log.exception("on_pause hook failed")

    async def _drive(self, run: RunRecord, text: str | None, command: Any, wait_first: bool = False) -> None:
        ctx = self._context(run)
        link = self.traces.get(run.id)
        if link is not None and link.owned:
            link.trace.status = "running"
        try:
            if wait_first:
                await self._idle(ctx)
            while True:
                ctx.check_stop()
                ctx.start_turn()
                ctx.check_limits()
                decision = await ctx.authorizer.check_run(run.principal)
                ctx.telemetry.emit("authz", allow=decision.allow, reason=decision.reason, subject=decision.subject,
                                   permission="agent:run", tool=None)
                if not decision.allow:
                    if decision.pause:
                        raise RunPaused(decision.reason)
                    raise RunStopped(f"denied: {decision.reason}")
                if run.planning and run.plan is None and run.turns == 0 and text is not None and command is None:
                    text = await self._plan_first(ctx, text)
                    if text is None:  # the plan waits for a person
                        return
                paced = bool(self.agent.spec.trigger.every or self.agent.spec.trigger.cron)
                if paced:  # the same "all quiet" on every firing is healthy; only a turn's own repeats are stuck
                    ctx.seen.clear()
                before = ctx.progress_count
                try:
                    outcome = await self._turn(ctx, text, command)
                except Stalled:
                    await self._failed(ctx, "stalled", f"No progress for {self.agent.spec.limits.stall_seconds:g} s.")
                    command = None
                    continue
                except (RunStopped, LimitExceeded, RunPaused, ConfigError):
                    raise
                except Exception as e:  # noqa: BLE001 - any other failure: try again from the checkpoint
                    await self._failed(ctx, "error", f"{type(e).__name__}: {e}"[:300])
                    command = None
                    continue
                command = None
                ctx.end_turn()
                if outcome == "interrupted":
                    return
                run.turns += 1
                self.store.save(run)
                ctx.telemetry.emit("turn.end", turn=run.turns, steps=run.steps, spend_usd=round(run.spend_usd, 6))
                late = [t for t in run.inbox if t and t.strip()]
                if late:  # sent after the turn's last model call: answered in one more turn, never dropped
                    run.inbox = []
                    self.store.save(run)
                    ctx.telemetry.emit("inbox.read", count=len(late), after_turn=True)
                    text = "\n\n".join(STEER.format(text=t) for t in late)
                    continue
                if run.goal_summary:
                    self._finish(ctx, "done", "goal_done")
                    return
                if not run.continuous:
                    self._finish(ctx, "done", "turn_complete")
                    return
                limit = self.agent.spec.limits.max_turns
                if limit and run.turns >= limit:
                    raise LimitExceeded("limit_turns", f"Turn limit reached ({limit} turns).")
                backoff = not paced and self.agent.spec.trigger.idle_backoff is not None
                if ctx.progress_count == before and not backoff:
                    await self._failed(ctx, "no_progress", "A whole turn produced nothing new.")
                ctx.check_stop()
                if backoff:
                    await self._back_off(ctx, found=ctx.progress_count != before)
                await self._idle(ctx)
                text = self.agent.spec.trigger.input if paced else CONTINUE
        except RunStopped as e:
            self._finish(ctx, "stopped" if self.kill_reason else "cancelled", e.reason)
        except LimitExceeded as e:
            ctx.telemetry.emit("limit.reached", limit=e.kind, detail=str(e))
            self._finish(ctx, "stopped", e.kind)
        except RunPaused as e:
            self._pause(ctx, e.reason)
        except ConfigError as e:  # retrying cannot help: say what to fix
            ctx.telemetry.emit("run.config_error", detail=str(e))
            self._finish(ctx, "failed", str(e))
        except asyncio.CancelledError:  # the process is shutting down: the record stays `running`, to be resumed
            ctx.end_turn()
            self.store.save(run)
            self.contexts.pop(run.id, None)
            raise

    async def _failed(self, ctx: RunContext, kind: str, detail: str) -> None:
        run = ctx.run
        ctx.end_turn()
        run.failures += 1
        self.store.save(run)
        ctx.telemetry.emit("stall" if kind in ("stalled", "no_progress") else "turn.failed", kind=kind, detail=detail, failures=run.failures)
        if run.failures >= self.agent.spec.limits.max_failures:
            raise RunPaused("no_progress" if kind != "error" else "repeated_failures")
        await self._sleep(ctx, self.agent.spec.limits.retry_backoff_seconds * 2 ** (run.failures - 1))
        ctx.telemetry.emit("resume", was="failed_turn", failures=run.failures)

    async def _sleep(self, ctx: RunContext, seconds: float) -> None:
        end = time.time() + seconds
        while time.time() < end:
            ctx.check_stop()
            await asyncio.sleep(min(TICK_SECONDS, max(0.0, end - time.time())))
        ctx.check_stop()

    async def _idle(self, ctx: RunContext) -> None:
        """Between turns of a paced run. Idle time spends nothing and is not counted against limits."""
        trigger = self.agent.spec.trigger
        if trigger.every is not None:
            at = time.time() + parse_duration(trigger.every)
        elif trigger.cron:
            at = Cron.parse(trigger.cron).next_after(datetime.now(timezone.utc)).timestamp()
        else:
            return
        run = ctx.run
        run.status, run.next_turn_at = "idle", at
        self.store.save(run)
        while time.time() < at:
            ctx.check_stop()
            ctx.check_limits()
            await asyncio.sleep(min(TICK_SECONDS, max(0.0, at - time.time())))
        run.status, run.next_turn_at = "running", None
        self.store.save(run)

    def backoff_seconds(self, previous: float | None, found: bool) -> float:
        """The next wait of the idle back-off: the start value after a turn that found something new, else doubled up
        to ``idle_backoff_max`` (a wait never grows without one)."""
        trigger = self.agent.spec.trigger
        start = parse_duration(trigger.idle_backoff)
        if found or previous is None:
            return start
        cap = parse_duration(trigger.idle_backoff_max) if trigger.idle_backoff_max is not None else start
        return min(previous * 2, cap)

    async def _back_off(self, ctx: RunContext, *, found: bool) -> None:
        """Between turns of a continuous run with an idle back-off: idle, free, and not counted against limits.
        A turn with nothing new is not a failure here: the wait grows instead."""
        run = ctx.run
        wait = self.backoff_seconds(run.backoff_seconds, found)
        run.backoff_seconds = wait
        at = time.time() + wait
        run.status, run.next_turn_at = "idle", at
        self.store.save(run)
        ctx.telemetry.emit("idle", seconds=wait, found=found)
        while time.time() < at:
            ctx.check_stop()
            ctx.check_limits()
            await asyncio.sleep(min(TICK_SECONDS, max(0.0, at - time.time())))
        run.status, run.next_turn_at = "running", None
        self.store.save(run)

    def _goal_tool(self, ctx: RunContext) -> Any:
        @tool
        def goal_done(summary: str) -> str:
            """Call this once, when the whole goal is done. It ends the run."""
            ctx.run.goal_summary = summary
            ctx.save(ctx.run)
            return "Recorded. Finish with a short closing message."

        return goal_done

    # ---- plan first -------------------------------------------------------------------------------------
    def _plan_model(self) -> Any:
        agent, name = self.agent, self.agent.spec.plan.model
        if name:
            return resolve_model(name, agent.models, agent.spec.endpoint)
        return agent.model if agent.model is not None else resolve_model(agent.spec.model, agent.models, agent.spec.endpoint)

    def _plan_event(self, ctx: RunContext, kind: str, **extra: Any) -> None:
        plan = ctx.run.plan
        assert plan is not None
        show = ctx.capture != "metadata"
        ctx.telemetry.emit(kind, steps=len(plan.steps), source=plan.source, revisions=plan.revisions, **extra,
                           **({"title": plan.title, "plan": plan.steps, "risks": plan.risks} if show else {}))

    def _plan_preview(self, run: RunRecord) -> str:
        assert run.plan is not None
        return preview("\n".join(f"{i + 1}. {s}" for i, s in enumerate(run.plan.steps)))

    async def _plan_first(self, ctx: RunContext, text: str) -> str | None:
        """One planning call. Returns the work's first message, or None when the plan now waits for a person."""
        run = ctx.run
        plan = await make_plan(ctx, self._plan_model(), text, run.brief)
        if plan is None:  # nothing to plan, a plain question: the turn runs as it would without planning
            run.planning = False
            self.store.save(run)
            ctx.telemetry.emit("plan.skipped", reason="nothing_to_plan")
            return text
        run.plan = plan
        self.store.save(run)
        self._plan_event(ctx, "plan.proposed")
        if self.agent.spec.plan.approval == "auto":
            return self._approved(ctx, by="auto")
        self._wait_for_plan(ctx)
        return None

    def _wait_for_plan(self, ctx: RunContext) -> None:
        run = ctx.run
        item = Approval(id=PLAN_APPROVAL, interrupt_id="", tool=PLAN_APPROVAL, args_preview=self._plan_preview(run))
        run.approvals, run.status = [item], "waiting_approval"
        ctx.end_turn()
        self.store.save(run)
        ctx.telemetry.emit("approval.requested", id=item.id, tool=item.tool, permissions=[],
                           args_preview=item.args_preview if ctx.capture != "metadata" else None)
        self._trace_plan(ctx, "waiting")
        self._trace_save(run, waiting=True)
        self.contexts.pop(run.id, None)

    def _approved(self, ctx: RunContext, *, by: str | None) -> str:
        run = ctx.run
        assert run.plan is not None
        run.plan.status, run.plan.by = "approved", by
        if self.agent.spec.plan.fresh_context:  # the work's own checkpoint thread: none of the earlier transcript
            run.graph_thread = f"{run.thread_id}~plan-{run.id}"
        self.store.save(run)
        self._plan_event(ctx, "plan.approved", by=by)
        self._trace_plan(ctx, "ok", by=by)
        return plan_message(run.input or "", run.plan, run.brief)

    def _trace_plan(self, ctx: RunContext, status: str, by: str | None = None) -> None:
        plan = ctx.run.plan
        if ctx.trace is None or plan is None:
            return
        try:
            ctx.trace.add("plan", ctx.trace_role or self.agent.spec.name, plan.title or "Plan", status=status,
                          parent=ctx.trace_step, agent=self.agent.spec.name,
                          data={"steps": plan.steps, "risks": plan.risks, "source": plan.source, "by": by,
                                "revisions": plan.revisions})
        except Exception:  # noqa: BLE001
            log.exception("trace: plan step failed")

    async def _answer_plan(self, run: RunRecord, decision: str, *, by: str | None, note: str | None,
                           steps: list[str] | None) -> RunRecord:
        if decision not in ("approve", "revise", "reject"):
            raise Conflict("A plan's decision must be approve, revise or reject.")
        if run.plan is None:
            raise Conflict("This run has no plan.")
        if run.id in self.tasks:
            raise Conflict("This plan is already being revised.")
        ctx = self._context(run)
        ctx.telemetry.emit("approval.answered", tool=PLAN_APPROVAL, call_id=PLAN_APPROVAL, decision=decision, by=by)
        if decision == "reject":
            run.plan.status, run.plan.by, run.approvals = "rejected", by, []
            self._finish(ctx, "cancelled", "plan rejected" + (f": {note}" if note else ""))
            return run
        if decision == "revise":
            if not note or not note.strip():
                raise Conflict("Say what to change in `note`.")
            ctx.start_turn()
            try:
                revised = await revise_plan(ctx, self._plan_model(), run.input or "", run.plan, note, run.brief)
            except LimitExceeded as e:
                ctx.telemetry.emit("limit.reached", limit=e.kind, detail=str(e))
                self._finish(ctx, "stopped", e.kind)
                return run
            if revised is None:
                ctx.telemetry.emit("plan.revise_failed")
            else:
                run.plan = revised
                self._plan_event(ctx, "plan.proposed")
            self._wait_for_plan(ctx)
            return run
        if steps is not None:
            edited = clean_steps(steps, self.agent.spec.plan.max_steps)
            if not edited:
                raise Conflict("An edited plan needs at least one step.")
            if edited != run.plan.steps:
                run.plan.steps, run.plan.source = edited, "edited"
        text = self._approved(ctx, by=by)
        run.approvals, run.status = [], "running"
        self.store.save(run)
        self._spawn(run, text)
        return run

    def _system_note(self, ctx: RunContext, offer_goal: bool) -> str:
        agent = self.agent
        files = [_resolve(p, agent.base_dir) for p in agent.spec.pitfalls]
        items = pitfalls.collect(files, agent.pitfalls_from, ctx.run,
                                 on_error=lambda e: ctx.telemetry.emit("pitfalls.failed", error=e))
        return "\n\n".join(n for n in (GOAL_NOTE if offer_goal else "", pitfalls.note(items)) if n)

    async def _turn(self, ctx: RunContext, text: str | None, command: Any) -> str:
        """One graph invocation under the watchdog. Returns 'finished' or 'interrupted'."""
        agent, run = self.agent, ctx.run
        tools = await agent.attach(ctx.telemetry)
        offer_goal = run.continuous and not (agent.spec.trigger.every or agent.spec.trigger.cron)
        config = {"configurable": {"thread_id": run.graph_thread or run.thread_id}, "callbacks": [ModelCallRecorder(ctx)]}
        async with open_checkpointer(agent.spec.checkpoint, agent.state_dir) as saver:
            ctx.denied_hooks = []  # the extensions built for this turn register theirs again
            graph = build_graph(ctx, tools=tools, base_dir=agent.base_dir, model=agent.model, models=agent.models, checkpointer=saver,
                                extra_tools=[self._goal_tool(ctx)] if offer_goal else [],
                                system_note=self._system_note(ctx, offer_goal), state_dir=agent.state_dir,
                                extensions=[*agent.middleware, *self.run_middleware.get(run.id, ())])
            state = await graph.aget_state(config)
            message_id = f"{run.id}-turn-{run.turns}"
            seen = any(getattr(m, "id", None) == message_id for m in (state.values or {}).get("messages", []))
            if command is not None:
                payload: Any = command
            elif state.next:  # something was under way: go on from the checkpoint
                payload = None
                ctx.telemetry.emit("checkpoint.continue", next=list(state.next))
            elif text is None:
                return self._after_turn(ctx, state)
            elif seen:  # the process died around the end of this turn
                last = (state.values or {}).get("messages", [])[-1]
                if isinstance(last, AIMessage) and not last.tool_calls:
                    return self._after_turn(ctx, state)
                # a step's writes can all be saved with the step not yet committed: `next` is empty, yet there is work
                payload = None
                ctx.telemetry.emit("checkpoint.continue", next=[])
            else:
                payload = {"messages": [HumanMessage(content=text, id=message_id)]}
            ctx.telemetry.emit("turn.start", turn=run.turns + 1, resumed=payload is None or command is not None)
            # durability="sync": every step is on disk before the next begins, so a hard kill loses at most one step
            await self._watched(ctx, graph.ainvoke(payload, config, durability="sync"))
            state = await graph.aget_state(config)
            outcome = self._after_turn(ctx, state)
            messages = (state.values or {}).get("messages", [])
            if outcome == "finished" and messages and isinstance(messages[-1], AIMessage) and messages[-1].tool_calls:
                raise RuntimeError("the graph stopped with tool calls unanswered")  # never report this as success
            return outcome

    def _after_turn(self, ctx: RunContext, state: Any) -> str:
        run = ctx.run
        pending = [i for i in (state.interrupts or ()) if isinstance(i.value, dict) and i.value.get("kind") == "approval"]
        if pending:
            run.approvals = [Approval(id=i.value["id"], interrupt_id=i.id, tool=i.value["tool"], args_preview=i.value.get("args_preview", ""),
                                      args=i.value.get("args"), permissions=i.value.get("permissions", [])) for i in pending]
            run.status = "waiting_approval"
            self.store.save(run)
            for item in run.approvals:
                ctx.telemetry.emit("approval.requested", id=item.id, tool=item.tool, permissions=item.permissions,
                                   args_preview=item.args_preview if ctx.capture != "metadata" else None)
            self._trace_save(run, waiting=True)
            self.contexts.pop(run.id, None)
            return "interrupted"
        messages = (state.values or {}).get("messages", [])
        last = next((m for m in reversed(messages) if isinstance(m, AIMessage)), None)
        if last is not None:
            run.output = text_of(last.content)
        return "finished"

    async def _watched(self, ctx: RunContext, work: Any) -> None:
        """Waits for the work; a stop request or a lack of progress cancels it. A checkpoint survives the cancel."""
        task = asyncio.create_task(work)
        stall = self.agent.spec.limits.stall_seconds
        ctx.touch()
        try:
            while True:
                done, _ = await asyncio.wait({task}, timeout=TICK_SECONDS)
                if done:
                    task.result()
                    return
                ctx.check_stop()
                if time.time() - ctx.progress_at > stall:
                    raise Stalled()
        finally:
            if not task.done():
                task.cancel()
                await asyncio.wait({task}, timeout=5)
