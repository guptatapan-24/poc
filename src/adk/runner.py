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

from .compile import build_graph, open_checkpointer
from .context import TERMINAL, Approval, RunContext, RunRecord
from .cron import Cron
from .errors import ConfigError, LimitExceeded, RunPaused, RunStopped, Stalled
from .spec import parse_duration
from .telemetry import ModelCallRecorder, Telemetry, text_of

log = logging.getLogger("adk")
TICK_SECONDS = 0.1
GOAL_NOTE = "You work in repeated turns on one goal. When the goal is fully done, call `goal_done` with a short summary."
CONTINUE = "Continue working towards the goal."


class Conflict(Exception):
    """The request does not fit the run's state. The message is safe to show."""


class Runner:
    def __init__(self, agent: Any) -> None:
        self.agent = agent
        self.store = agent.store
        self.contexts: dict[str, RunContext] = {}
        self.tasks: dict[str, asyncio.Task[None]] = {}
        self.kill_file = agent.state_dir / "killed"
        self.kill_reason: str | None = self.kill_file.read_text(encoding="utf-8") if self.kill_file.exists() else None

    # ---- the public verbs -------------------------------------------------------------------------------
    async def start(self, text: str, principal: Any, *, thread_id: str | None = None, continuous: bool | None = None,
                    trigger: str = "manual", wait_first: bool = False, run_id: str | None = None) -> RunRecord:
        if self.kill_reason:
            raise Conflict(f"This agent was killed: {self.kill_reason}")
        spec = self.agent.spec
        if spec.auth.mode != "none" and principal.holder is None:  # every deployed agent answers to someone
            raise ConfigError(f'Auth mode "{spec.auth.mode}" needs a holder: add [holder] id = "..." to the spec, or a holder claim to the token.')
        run = RunRecord(agent=spec.name, input=text, trigger=trigger, principal=principal,
                        continuous=spec.trigger.continuous if continuous is None else continuous)
        if run_id:  # the host's own name for this run: started again elsewhere, it finds its own turns in the checkpoint
            run.id = run_id
        run.thread_id = thread_id or run.id
        if thread_id:
            human = principal.human.id if principal.human else None
            for other in self.store.all():
                if other.thread_id != thread_id or other.id == run.id:
                    continue
                if (other.principal.human.id if other.principal.human else None) != human:
                    raise Conflict("That thread belongs to someone else.")
                if other.status in ("running", "idle", "waiting_approval"):
                    raise Conflict("That thread already has an active run.")
        self.store.save(run)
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

    async def approve(self, run_id: str, approval_id: str, decision: str, *, by: str | None = None, note: str | None = None) -> RunRecord:
        run = self._get(run_id)
        if run.status != "waiting_approval":
            raise Conflict(f"This run is {run.status}, not waiting for an approval.")
        if decision not in ("approve", "reject"):
            raise Conflict("decision must be approve or reject.")
        item = next((a for a in run.approvals if a.id == approval_id), None)
        if item is None:
            raise Conflict("No such approval on this run.")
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
        self._spawn(run, run.input if run.turns == 0 else self.agent.spec.trigger.input if paced else CONTINUE)
        return run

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
    def _get(self, run_id: str) -> RunRecord:
        run = self.store.get(run_id)
        if run is None:
            raise KeyError(run_id)
        return run

    def _context(self, run: RunRecord) -> RunContext:
        ctx = self.contexts.get(run.id)
        if ctx is None:
            telemetry = Telemetry(run.id, run.agent, self.agent.sinks_for())
            telemetry.seq = len(self.store.event_log(run.id))
            ctx = RunContext(spec=self.agent.spec, run=run, telemetry=telemetry, authorizer=self.agent.authorizer,
                             save=self.store.save, killed=lambda: self.kill_reason)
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
        self.contexts.pop(run.id, None)

    def _pause(self, ctx: RunContext, reason: str) -> None:
        run = ctx.run
        ctx.end_turn()
        run.status, run.stop_reason, run.next_turn_at = "paused", reason, None
        self.store.save(run)
        ctx.telemetry.emit("run.paused", reason=reason, failures=run.failures)
        self.contexts.pop(run.id, None)
        hook = self.agent.on_pause
        if hook:
            try:
                hook(run, reason)
            except Exception:  # noqa: BLE001 - a broken hook must not change the outcome
                log.exception("on_pause hook failed")

    async def _drive(self, run: RunRecord, text: str | None, command: Any, wait_first: bool = False) -> None:
        ctx = self._context(run)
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

    async def _turn(self, ctx: RunContext, text: str | None, command: Any) -> str:
        """One graph invocation under the watchdog. Returns 'finished' or 'interrupted'."""
        agent, run = self.agent, ctx.run
        tools = await agent.attach(ctx.telemetry)
        offer_goal = run.continuous and not (agent.spec.trigger.every or agent.spec.trigger.cron)
        config = {"configurable": {"thread_id": run.thread_id}, "callbacks": [ModelCallRecorder(ctx)]}
        async with open_checkpointer(agent.spec.checkpoint, agent.state_dir) as saver:
            graph = build_graph(ctx, tools=tools, base_dir=agent.base_dir, model=agent.model, models=agent.models, checkpointer=saver,
                                extra_tools=[self._goal_tool(ctx)] if offer_goal else [], system_note=GOAL_NOTE if offer_goal else "",
                                state_dir=agent.state_dir)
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
                                      permissions=i.value.get("permissions", [])) for i in pending]
            run.status = "waiting_approval"
            self.store.save(run)
            for item in run.approvals:
                ctx.telemetry.emit("approval.requested", id=item.id, tool=item.tool, permissions=item.permissions,
                                   args_preview=item.args_preview if ctx.capture != "metadata" else None)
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
