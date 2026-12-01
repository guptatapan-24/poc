"""The one place MarketOps touches the ADK. Each agent is `adk.Agent.from_file(<its agent.toml>)` with its tools.

What the ADK provides here (native): the TOML spec, `@requires` permission enforcement on every tool call, `deny`,
`[surface]` tool offering, limits (steps/seconds), the human-approval interrupt (`approvals = [...]`) and its
`aapprove` resume from the SQLite checkpoint, per-run telemetry events, redaction and the watchdog.

What this module adds (application level): choosing the model (LLM or the offline policy), an `agent_executions` row
per run with a telemetry summary, the agent's registry row and heartbeat.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from adk import Agent, RunRecord
from adk.models import resolve_id
from sqlalchemy import update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.adk.offline_model import Conversation, PolicyModel
from app.core.config import Settings
from app.core.logging import log_fields
from app.models import AgentExecution, AgentRecord
from app.services.audit import audit

log = logging.getLogger("marketops.adk")
KEEP_TYPES = {"run.start", "run.end", "tool.call", "tool.denied", "authz", "approval.requested", "approval.answered",
              "model.call", "limit.reached", "limit.warning", "turn.failed", "stall", "resume", "run.paused"}
STATUS_MAP = {"done": "SUCCEEDED", "waiting_approval": "WAITING_APPROVAL", "failed": "FAILED", "stopped": "FAILED",
              "cancelled": "FAILED", "paused": "FAILED", "idle": "SUCCEEDED", "running": "RUNNING"}


@dataclass
class RunOutcome:
    run: RunRecord
    execution_id: int
    denied: list[dict[str, Any]]
    tool_results: list[str]


def summarize(events: list[dict[str, Any]]) -> dict[str, Any]:
    """Compact telemetry: counts plus the governance-relevant events, for the dashboard."""
    tool_calls = sum(1 for e in events if e["type"] == "tool.call" and e["data"].get("status") == "ok")
    denied = [e for e in events if e["type"] == "tool.denied" or (e["type"] == "authz" and e["data"].get("allow") is False
                                                                   and e["data"].get("tool"))]
    kept = []
    for e in events:
        if e["type"] not in KEEP_TYPES:
            continue
        if e["type"] == "authz" and e["data"].get("allow"):
            continue
        data = {k: v for k, v in e["data"].items() if k not in ("context", "parts", "prompt", "completion", "messages")}
        kept.append({"seq": e["seq"], "ts": e["ts"], "type": e["type"], "agent": e["agent"], "data": data})
    return {"tool_calls": tool_calls, "denied": denied, "events": kept[-150:],
            "tool_names": [e["data"].get("tool") for e in events if e["type"] == "tool.call" and e["data"].get("status") == "ok"]}


class AgentRuntime:
    def __init__(self, agent_id: str, config_path: Path, tools: Iterable[Any], *, settings: Settings,
                 sessions: async_sessionmaker[AsyncSession], offline_policy: Callable[[Conversation], Any],
                 state_suffix: str = "", force_offline: bool = False) -> None:
        self.agent_id = agent_id
        self.sessions = sessions
        self.config_path = config_path
        self.llm_mode = "offline" if force_offline else settings.resolved_llm_mode
        model = PolicyModel(policy=offline_policy, model_name=f"offline-policy:{agent_id}") if self.llm_mode == "offline" else None
        state_dir = Path(settings.adk_state_dir) / f"{agent_id}{state_suffix}"
        self.agent = Agent.from_file(config_path, tools=list(tools), model=model, state_dir=state_dir)
        if model is not None:
            self.model_label = f"offline-policy (rule-based, no LLM) via ADK ScriptedModel"
        else:
            try:
                self.model_label = resolve_id(self.agent.spec.model)
            except Exception as e:  # noqa: BLE001 - reported in the registry, the run itself will fail loudly
                self.model_label = f"unresolved ({e})"

    @property
    def spec(self) -> Any:
        return self.agent.spec

    async def register(self, *, name: str, description: str) -> None:
        caps = await self.agent.capabilities()
        tools = [{"name": t["name"], "requires": t["requires"], "needs_approval": t["needs_approval"], "source": t["source"]}
                 for t in caps["tools"] if t["source"] == "custom"]
        spec = self.spec
        values = dict(name=name, description=description, config_path=str(self.config_path.name),
                      permissions=list(spec.permissions), denied=list(spec.deny), approvals=list(spec.approvals),
                      limits={"max_steps": spec.limits.max_steps, "max_seconds": spec.limits.max_seconds,
                              "stall_seconds": spec.limits.stall_seconds},
                      tools=tools, model=self.model_label, llm_mode=self.llm_mode, status="IDLE",
                      last_heartbeat=datetime.now(UTC))
        async with self.sessions() as s, s.begin():
            await s.execute(insert(AgentRecord).values(id=self.agent_id, **values)
                            .on_conflict_do_update(index_elements=["id"], set_=values))

    async def heartbeat(self, status: str | None = None) -> None:
        values: dict[str, Any] = {"last_heartbeat": datetime.now(UTC)}
        if status:
            values["status"] = status
        async with self.sessions() as s, s.begin():
            await s.execute(update(AgentRecord).where(AgentRecord.id == self.agent_id).values(**values))

    async def run(self, text: str, *, purpose: str, trigger_event_id: str | None = None,
                  correlation_id: str | None = None, deny: Iterable[str] = ()) -> RunOutcome:
        execution_id = await self._open(purpose, trigger_event_id, correlation_id)
        started = time.monotonic()
        try:
            run = await self.agent.arun(text, meta={"purpose": purpose, "correlation_id": correlation_id,
                                                    "trigger_event_id": trigger_event_id}, deny=list(deny))
        except Exception as e:
            await self._close(execution_id, None, started, error=f"{type(e).__name__}: {e}")
            raise
        return await self._close(execution_id, run, started)

    async def resume_approval(self, run_id: str, approval_id: str, decision: str, *, by: str, note: str | None,
                              correlation_id: str | None) -> RunOutcome:
        """Native ADK human-in-the-loop: answer the interrupt and continue the run from its checkpoint."""
        async with self.sessions() as s, s.begin():  # the interrupted execution is now answered
            await s.execute(update(AgentExecution).where(AgentExecution.adk_run_id == run_id,
                                                         AgentExecution.status == "WAITING_APPROVAL")
                            .values(status="RESUMED", stop_reason=f"human decision: {decision} by {by}"))
        execution_id = await self._open(f"approval_{decision}", None, correlation_id, adk_run_id=run_id)
        started = time.monotonic()
        try:
            run = await self.agent.aapprove(run_id, approval_id, decision, by=by, note=note)
        except Exception as e:
            await self._close(execution_id, None, started, error=f"{type(e).__name__}: {e}")
            raise
        return await self._close(execution_id, run, started, since_resume=True)

    async def _open(self, purpose: str, trigger_event_id: str | None, correlation_id: str | None,
                    adk_run_id: str | None = None) -> int:
        async with self.sessions() as s, s.begin():
            row = AgentExecution(agent_id=self.agent_id, purpose=purpose, trigger_event_id=trigger_event_id,
                                 correlation_id=correlation_id, status="RUNNING", model=self.model_label,
                                 adk_run_id=adk_run_id)
            s.add(row)
            await s.execute(update(AgentRecord).where(AgentRecord.id == self.agent_id).values(
                status="PROCESSING", last_heartbeat=datetime.now(UTC)))
            await s.flush()
            return row.id

    async def _close(self, execution_id: int, run: RunRecord | None, started: float, *, error: str | None = None,
                     since_resume: bool = False) -> RunOutcome:
        now = datetime.now(UTC)
        duration = int((time.monotonic() - started) * 1000)
        events = self.agent.events(run.id) if run else []
        if since_resume and events:  # only this resume's slice of the run's event log
            last_start = max((i for i, e in enumerate(events) if e["type"] == "resume" or e["type"] == "approval.answered"),
                             default=0)
            events = events[max(0, last_start - 1):]
        summary = summarize(events)
        status = "FAILED" if error else STATUS_MAP.get(run.status if run else "failed", "FAILED")
        async with self.sessions() as s, s.begin():
            values: dict[str, Any] = dict(status=status, finished_at=now, duration_ms=duration, error=error,
                                          telemetry=summary["events"], tool_calls=summary["tool_calls"],
                                          denied_calls=len([d for d in summary["denied"] if d["type"] == "tool.denied"]))
            if run is not None:
                values.update(adk_run_id=run.id, adk_status=run.status, stop_reason=run.stop_reason, steps=run.steps,
                              tokens_in=run.tokens_in, tokens_out=run.tokens_out, output=(run.output or "")[:8000])
            await s.execute(update(AgentExecution).where(AgentExecution.id == execution_id).values(**values))
            await s.execute(update(AgentRecord).where(AgentRecord.id == self.agent_id).values(
                status="IDLE", last_execution_at=now, last_heartbeat=now))
            for d in summary["denied"]:
                if d["type"] != "tool.denied":
                    continue
                audit(s, actor=self.agent_id, actor_type="agent", action="TOOL_CALL_DENIED", entity_type="agent",
                      entity_id=self.agent_id, correlation_id=(run.meta.get("correlation_id") if run else None),
                      tool=d["data"].get("tool"), reason=d["data"].get("reason"), adk_run_id=run.id if run else None)
        log_fields(log, logging.INFO if not error else logging.ERROR, "agent run finished", agent=self.agent_id,
                   adk_run_id=run.id if run else None, adk_status=run.status if run else None, duration_ms=duration,
                   tool_calls=summary["tool_calls"], denied=len(summary["denied"]), error=error)
        if run is None:  # the caller re-raises the original exception, keeping its type (e.g. adk Conflict)
            return None  # type: ignore[return-value]
        return RunOutcome(run=run, execution_id=execution_id, denied=summary["denied"], tool_results=summary["tool_names"])
