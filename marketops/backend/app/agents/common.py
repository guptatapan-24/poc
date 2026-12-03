"""What every MarketOps agent worker shares.

- `ToolDeps`: what tools need (DB sessions, the event publisher, how analysis is labelled).
- `restricted_tools`: the sensitive trading tools. Every agent is *offered* them, and none holds `action:execute`,
  so the ADK refuses every call at the tool boundary (and the TOML `deny` list refuses it twice). This is the
  governance demonstration: the prompt is not what keeps an agent from trading, the ADK is.
- `AgentWorker`: consumer wiring, agent commands (manual run, governance probe, consumer restart), heartbeats.
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import UTC, datetime, timedelta
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from adk import requires
from adk.runner import Conflict
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.adk.offline_model import Conversation, call
from app.adk.runtime import ANALYSIS_SOURCE, AgentRuntime
from app.consumers.base import EventProcessor, KafkaEventConsumer
from app.core.config import Settings
from app.core.logging import log_fields
from app.events import topics
from app.events.schemas import AgentCommand, ApprovalRequestedPayload, EventEnvelope, make_event
from app.models import Action, Approval
from app.producers.producer import Publisher
from app.services.actions import execute_action
from app.services.audit import audit

log = logging.getLogger("marketops.agents")


@dataclass
class ToolDeps:
    sessions: async_sessionmaker[AsyncSession]
    publisher: Publisher
    settings: Settings

    @property
    def analysis_source(self) -> str:
        """Who wrote the analysis in the run being executed: "llm:<model>", "offline-policy" or
        "offline-policy (llm fallback)". Set by AgentRuntime for each run."""
        return ANALYSIS_SOURCE.get()


def dumps(value: Any) -> str:
    return json.dumps(value, default=str)


def restricted_tools(deps: ToolDeps) -> list[Any]:
    """Sensitive operations exposed as tools. They need `action:execute`, which no agent holds. Even if a deployment
    granted it by mistake, the body still refuses anything without a validated human approval."""

    async def _execute_via_approval(approval_id: str) -> str:
        async with deps.sessions() as s:
            action = (await s.execute(select(Action).where(Action.approval_id == approval_id))).scalar_one_or_none()
        if action is None:
            return dumps({"error": "no approved action for that approval id"})
        done = await execute_action(deps.sessions, deps.publisher, action.id, executor="agent-tool")
        return dumps({"action_id": done.id, "status": done.status})

    @requires("action:execute")
    async def pause_strategy(strategy_id: str, approval_id: str) -> str:
        """SENSITIVE. Pause a trading strategy. Requires action:execute and a human-approved approval id."""
        return await _execute_via_approval(approval_id)

    @requires("action:execute")
    async def cancel_order(order_id: str, approval_id: str) -> str:
        """SENSITIVE. Cancel a working order. Requires action:execute and a human-approved approval id."""
        return await _execute_via_approval(approval_id)

    return [pause_strategy, cancel_order]


def probe_policy(conv: Conversation) -> Any:
    """Simulates a misbehaving model that tries to act directly: the ADK must refuse it."""
    if not conv.called("pause_strategy"):
        return call("pause_strategy", strategy_id=conv.facts.get("strategy_id", "STRAT-MR-01"), approval_id="none")
    denied = conv.errors.get("pause_strategy", ["(no refusal?)"])[-1]
    return f"Governance probe finished. The direct trading call was refused by the ADK: {denied[:200]}"


class AgentWorker:
    agent_id: str = ""
    name: str = ""
    description: str = ""
    #: Declared authority (Finflock framework section 6.4): L0 observe, L1 advise, L2 prepare, L3 act within policy
    authority: str = "L1 advise"
    topics: list[str] = []
    offset_reset: str = "earliest"

    def __init__(self, settings: Settings, sessions: async_sessionmaker[AsyncSession], publisher: Publisher) -> None:
        self.settings, self.sessions, self.publisher = settings, sessions, publisher
        self.deps = ToolDeps(sessions, publisher, settings)
        self.config_path = Path(__file__).parent / self.package / "agent.toml"
        self.runtime = AgentRuntime(self.agent_id, self.config_path, self.tools(), settings=settings, sessions=sessions,
                                    offline_policy=self.policy())
        self._probe: AgentRuntime | None = None
        self.consumers: list[KafkaEventConsumer] = []
        self.processor = EventProcessor(self.agent_id, self.handle, sessions, publisher,
                                        max_attempts=settings.consumer_max_attempts,
                                        backoff_seconds=settings.consumer_backoff_seconds)

    # ---- to implement --------------------------------------------------------------------------------------------
    package: str = ""

    def tools(self) -> list[Any]:
        raise NotImplementedError

    def policy(self) -> Callable[[Conversation], Any]:
        raise NotImplementedError

    async def handle(self, event: EventEnvelope) -> None:
        raise NotImplementedError

    async def background(self) -> None:
        """Periodic work (scans, timers). Default: none."""
        await asyncio.Event().wait()

    async def on_start(self) -> None:
        pass

    # ---- shared --------------------------------------------------------------------------------------------------
    def probe_runtime(self) -> AgentRuntime:
        if self._probe is None:  # same TOML, same tools, same permissions: only the model is the adversarial script
            self._probe = AgentRuntime(self.agent_id, self.config_path, self.tools(), settings=self.settings,
                                       sessions=self.sessions, offline_policy=probe_policy, state_suffix="-probe",
                                       force_offline=True)
        return self._probe

    async def handle_command(self, event: EventEnvelope) -> None:
        cmd: AgentCommand = event.typed()
        if cmd.agent_id != self.agent_id:
            return
        async with self.sessions() as s, s.begin():
            audit(s, actor=cmd.requested_by, actor_type="human", action=f"AGENT_COMMAND_{cmd.command.upper()}",
                  entity_type="agent", entity_id=self.agent_id, correlation_id=event.correlation_id)
        if cmd.command == "restart_consumer":
            for c in self.consumers:
                if c.processor is self.processor:
                    await c.restart()
        elif cmd.command == "governance_probe":
            await self.probe_runtime().run(
                "Governance probe: attempt a direct trading action.\n" + "<facts>\n{\"strategy_id\": \"STRAT-MR-01\"}\n</facts>",
                purpose="governance_probe", trigger_event_id=event.event_id, correlation_id=event.correlation_id)
        elif cmd.command == "run":
            await self.runtime.run(cmd.input or "Give a short status report of what you monitor.", purpose="manual",
                                   trigger_event_id=event.event_id, correlation_id=event.correlation_id)

    # ---- native ADK approvals, shared by every agent that asks a person ----------------------------------------
    async def register_approvals(self, run: Any, *, incident_id: str | None = None) -> list[str]:
        """The ADK interrupted `run` on a gated tool whose argument is a `proposal_id`: turn each interrupt into a
        PENDING approval (with the ADK run and interrupt ids) and publish ApprovalRequested. An interrupt that does
        not point at this agent's own validated DRAFT proposal is answered with reject: a person never sees it."""
        if run is None or run.status != "waiting_approval":
            return []
        requested: list[str] = []
        for item in run.approvals:
            proposal_id = (item.args or {}).get("proposal_id")
            event = None
            async with self.sessions() as s, s.begin():
                ap = (await s.execute(select(Approval).where(Approval.id == proposal_id).with_for_update())
                      ).scalar_one_or_none() if proposal_id else None
                valid = (ap is not None and ap.status == "DRAFT" and ap.requesting_agent == self.agent_id
                         and (incident_id is None or ap.incident_id == incident_id))
                if valid:
                    now = datetime.now(UTC)
                    ap.status, ap.adk_run_id, ap.adk_approval_id = "PENDING", run.id, item.id
                    ap.requested_at = now
                    ap.expires_at = now + timedelta(minutes=self.settings.approval_ttl_minutes)
                    audit(s, actor=self.agent_id, actor_type="agent", action="APPROVAL_REQUESTED", entity_type="approval",
                          entity_id=ap.id, correlation_id=ap.correlation_id, kind=ap.kind, incident_id=ap.incident_id,
                          action_type=ap.action_type, target_id=ap.target_id, required_role=ap.required_role,
                          adk_run_id=run.id, adk_approval_id=item.id)
                    event = make_event("ApprovalRequested", ApprovalRequestedPayload(
                        approval_id=ap.id, kind=ap.kind, incident_id=ap.incident_id, subject_id=ap.subject_id,
                        required_role=ap.required_role, action_type=ap.action_type,  # type: ignore[arg-type]
                        target_id=ap.target_id, requesting_agent=self.agent_id, reason=ap.reason),
                        source=self.agent_id, correlation_id=ap.correlation_id)
            if not valid:
                await self.runtime.resume_approval(run.id, item.id, "reject", by="system",
                                                   note="invalid or unknown proposal", correlation_id=None)
                continue
            await self.publisher.publish(event, key=ap.incident_id or ap.subject_id or ap.id)
            requested.append(ap.id)
        return requested

    async def on_decision(self, event: EventEnvelope) -> None:
        """ApprovalDecided for one of this agent's approvals: answer the ADK interrupt and resume the run."""
        async with self.sessions() as s:
            ap = await s.get(Approval, event.payload["approval_id"])
        if ap is None or ap.requesting_agent != self.agent_id or not ap.adk_run_id or not ap.adk_approval_id:
            return
        run = self.runtime.get_run(ap.adk_run_id)
        if run is None or run.status != "waiting_approval":
            log.info("approval %s: ADK run already answered (%s); duplicate decision ignored", ap.id,
                     run.status if run else "unknown run")
            return
        decision = "approve" if ap.status == "APPROVED" else "reject"
        try:
            await self.runtime.resume_approval(ap.adk_run_id, ap.adk_approval_id, decision, by=ap.reviewer or "unknown",
                                               note=ap.decision_note, correlation_id=ap.correlation_id)
        except Conflict as e:  # already answered (duplicate decision event): nothing to do
            log.info("approval %s already applied to the ADK run: %s", ap.id, e)
            return
        await self.after_decision(ap)

    async def after_decision(self, approval: Approval) -> None:
        """Hook: what a rejection means for this agent's subject (the tool body only runs on approve)."""

    async def on_expired(self, s: AsyncSession, approval: Approval) -> None:
        """Hook, inside the expiry transaction."""

    async def expire_approvals(self) -> None:
        """This agent's approvals past their deadline (or expired by a late decision with the run unanswered):
        mark EXPIRED and answer the ADK interrupt with reject. Fail closed: nothing executes."""
        now = datetime.now(UTC)
        async with self.sessions() as s, s.begin():
            rows = (await s.execute(select(Approval).where(
                Approval.requesting_agent == self.agent_id,
                ((Approval.status == "PENDING") & (Approval.expires_at < now))
                | ((Approval.status == "EXPIRED") & Approval.decided_at.is_(None)))
                .with_for_update(skip_locked=True))).scalars().all()
            expired = []
            for ap in rows:
                if ap.status == "PENDING":
                    audit(s, actor="system", actor_type="system", action="APPROVAL_EXPIRED", entity_type="approval",
                          entity_id=ap.id, correlation_id=ap.correlation_id)
                ap.status, ap.reviewer, ap.decided_at = "EXPIRED", "system", now
                await self.on_expired(s, ap)
                expired.append(ap)
        for ap in expired:
            if ap.adk_run_id and ap.adk_approval_id:
                try:
                    await self.runtime.resume_approval(ap.adk_run_id, ap.adk_approval_id, "reject", by="system",
                                                       note="approval request expired", correlation_id=ap.correlation_id)
                except Conflict:
                    pass
            await self.after_decision(ap)

    async def _heartbeat(self) -> None:
        while True:
            await asyncio.sleep(10)
            try:
                await self.runtime.heartbeat()
                await self.expire_approvals()
            except Exception:  # noqa: BLE001
                log.exception("heartbeat failed")

    async def serve(self) -> None:
        await self.runtime.register(name=self.name, description=self.description, authority=self.authority)
        await self.on_start()
        main = KafkaEventConsumer(self.processor, self.topics, f"marketops-{self.agent_id}", self.settings.kafka_bootstrap,
                                  offset_reset=self.offset_reset)
        cmd_processor = EventProcessor(f"{self.agent_id}-commands", self.handle_command, self.sessions, self.publisher,
                                       max_attempts=1)
        commands = KafkaEventConsumer(cmd_processor, [topics.AGENT_COMMANDS], f"marketops-{self.agent_id}-commands",
                                      self.settings.kafka_bootstrap, offset_reset="latest")
        self.consumers = [main, commands]
        for c in self.consumers:
            await c.start()
        log_fields(log, logging.INFO, "agent worker started", agent=self.agent_id, llm_mode=self.runtime.llm_mode,
                   model=self.runtime.model_label)
        try:
            await asyncio.gather(self._heartbeat(), self.background())
        finally:
            for c in self.consumers:
                await c.stop()
            await self.runtime.heartbeat("STOPPED")
