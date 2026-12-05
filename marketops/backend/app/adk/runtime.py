"""The one place MarketOps touches the ADK. Each agent is `adk.Agent.from_file(<its agent.toml>)` with its tools.

What the ADK provides here (native): the TOML spec, `@requires` permission enforcement on every tool call, `deny`,
`[surface]` tool offering, limits (steps/seconds), the human-approval interrupt (`approvals = [...]`) and its
`aapprove` resume from the SQLite checkpoint, per-run telemetry events, redaction and the watchdog.

What this module adds (application level): choosing the model (LLM or the offline policy), an `agent_executions` row
per run with a telemetry summary, the agent's registry row and heartbeat.
"""

from __future__ import annotations

import logging
import os
import time
from contextvars import ContextVar
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from adk import Agent, RunRecord
from adk.models import resolve_id, resolve_model
from adk.spec import AgentSpec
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
#: The run's analysis source, read by tools while it runs ("llm:<model>", "offline-policy", ...).
ANALYSIS_SOURCE: ContextVar[str] = ContextVar("analysis_source", default="offline-policy")
OK_STATUSES = ("done", "waiting_approval", "idle")
STATUS_MAP = {"done": "SUCCEEDED", "waiting_approval": "WAITING_APPROVAL", "failed": "FAILED", "stopped": "FAILED",
              "cancelled": "FAILED", "paused": "FAILED", "idle": "SUCCEEDED", "running": "RUNNING"}


@dataclass
class RunOutcome:
    run: RunRecord
    execution_id: int
    denied: list[dict[str, Any]]
    tool_results: list[str]
    fallback: bool = False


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


def agent_model_override(agent_id: str, config_path: Path) -> str | None:
    """`AGENT_MODEL_<AGENT_ID>` pins one agent to a model, e.g. AGENT_MODEL_REBALANCER_AGENT=llama-3.3-70b-versatile.
    Useful on Groq, whose rate limits are per model: spreading busy agents over models avoids 429s. A name without a
    provider prefix gets the provider of the agent's tier model."""
    value = os.environ.get(f"AGENT_MODEL_{agent_id.upper()}", "").strip()
    if not value:
        return None
    if ":" in value:
        return value
    provider = resolve_id(AgentSpec.from_toml(config_path).model).partition(":")[0] or "openai"
    return f"{provider}:{value}"


class AgentRuntime:
    """One ADK agent (from its TOML) as MarketOps runs it.

    Live mode: `agent` uses the model the ADK resolves (an LLM). A second ADK agent from the same TOML, `fallback`,
    uses the offline policy model; a live run that fails (provider error, rate limit, malformed tool call, a limit)
    is run again on it, so the pipeline never stalls on the LLM. Both are full ADK agents: same permissions, same
    approval interrupt, own checkpoints. Every analysis says which one wrote it (`ANALYSIS_SOURCE`).
    """

    def __init__(self, agent_id: str, config_path: Path, tools: Iterable[Any], *, settings: Settings,
                 sessions: async_sessionmaker[AsyncSession], offline_policy: Callable[[Conversation], Any],
                 state_suffix: str = "", force_offline: bool = False) -> None:
        self.agent_id = agent_id
        self.sessions = sessions
        self.config_path = config_path
        self.llm_mode = "offline" if force_offline else settings.resolved_llm_mode
        tools = list(tools)
        root = Path(settings.adk_state_dir)
        offline = PolicyModel(policy=offline_policy, model_name=f"offline-policy:{agent_id}")
        self.offline_label = "offline-policy (rule-based, no LLM) via ADK ScriptedModel"
        if self.llm_mode == "offline":
            self.agent = Agent.from_file(config_path, tools=tools, model=offline, state_dir=root / f"{agent_id}{state_suffix}")
            self.fallback: Agent | None = None
            self.model_label = self.offline_label
        else:
            override = agent_model_override(agent_id, config_path)
            pinned: dict[str, Any] = {}
            if override:
                try:
                    pinned["model"] = resolve_model(override)
                except Exception:  # noqa: BLE001 - a bad override must not take the agent down
                    log.exception("AGENT_MODEL_%s=%s cannot be used; keeping the tier model", agent_id.upper(), override)
                    override = None
            self.agent = Agent.from_file(config_path, tools=tools, state_dir=root / f"{agent_id}{state_suffix}", **pinned)
            self.fallback = Agent.from_file(config_path, tools=tools, model=offline,
                                            state_dir=root / f"{agent_id}{state_suffix}-fallback")
            try:
                self.model_label = override or resolve_id(self.agent.spec.model)
            except Exception as e:  # noqa: BLE001 - reported in the registry; runs then use the fallback
                self.model_label = f"unresolved ({e})"

    @property
    def spec(self) -> Any:
        return self.agent.spec

    def source_label(self, fallback: bool) -> str:
        if fallback:
            return "offline-policy (llm fallback)"
        return "offline-policy" if self.llm_mode == "offline" else f"llm:{self.model_label.partition(':')[2] or self.model_label}"

    def owner(self, run_id: str) -> tuple[Agent, bool]:
        """The ADK agent whose state holds this run (the live one or the fallback)."""
        if self.fallback is not None and self.agent.get(run_id) is None and self.fallback.get(run_id) is not None:
            return self.fallback, True
        return self.agent, False

    def get_run(self, run_id: str) -> Any:
        agent, _ = self.owner(run_id)
        return agent.get(run_id)

    async def register(self, *, name: str, description: str, authority: str = "L1 advise") -> None:
        caps = await self.agent.capabilities()
        tools = [{"name": t["name"], "requires": t["requires"], "needs_approval": t["needs_approval"], "source": t["source"]}
                 for t in caps["tools"] if t["source"] == "custom"]
        spec = self.spec
        model = self.model_label + (" · fallback: offline policy" if self.fallback is not None else "")
        values = dict(name=name, description=description, config_path=str(self.config_path.name),
                      permissions=list(spec.permissions), denied=list(spec.deny), approvals=list(spec.approvals),
                      limits={"max_steps": spec.limits.max_steps, "max_seconds": spec.limits.max_seconds,
                              "stall_seconds": spec.limits.stall_seconds},
                      tools=tools, model=model, llm_mode=self.llm_mode, status="IDLE", authority=authority,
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
                  correlation_id: str | None = None, deny: Iterable[str] = (), use_fallback: bool = False) -> RunOutcome:
        """One ADK run. Live mode: on failure, the same input runs again on the offline fallback agent."""
        deny = list(deny)
        if not use_fallback or self.fallback is None:
            try:
                outcome = await self._run_on(self.agent, False, text, purpose, trigger_event_id, correlation_id, deny)
            except Exception:
                if self.fallback is None:
                    raise
                log.exception("live run failed; running it on the offline fallback")
            else:
                if self.fallback is None or outcome.run.status in OK_STATUSES:
                    return outcome
                log_fields(log, logging.WARNING, "live run ended badly; running it on the offline fallback",
                           agent=self.agent_id, adk_status=outcome.run.status, stop_reason=outcome.run.stop_reason)
        return await self._run_on(self.fallback or self.agent, self.fallback is not None, text, purpose,
                                  trigger_event_id, correlation_id, deny)

    async def _run_on(self, agent: Agent, fallback: bool, text: str, purpose: str, trigger_event_id: str | None,
                      correlation_id: str | None, deny: list[str]) -> RunOutcome:
        label = self.offline_label if fallback else self.model_label
        execution_id = await self._open(purpose + (" (offline fallback)" if fallback else ""), trigger_event_id,
                                        correlation_id, model=label)
        started = time.monotonic()
        token = ANALYSIS_SOURCE.set(self.source_label(fallback))
        try:
            run = await agent.arun(text, meta={"purpose": purpose, "correlation_id": correlation_id,
                                               "trigger_event_id": trigger_event_id}, deny=deny)
        except Exception as e:
            await self._close(agent, execution_id, None, started, error=f"{type(e).__name__}: {e}")
            raise
        finally:
            ANALYSIS_SOURCE.reset(token)
        outcome = await self._close(agent, execution_id, run, started)
        outcome.fallback = fallback
        return outcome

    async def resume_approval(self, run_id: str, approval_id: str, decision: str, *, by: str, note: str | None,
                              correlation_id: str | None) -> RunOutcome:
        """Native ADK human-in-the-loop: answer the interrupt and continue the run from its checkpoint, on whichever
        ADK agent (live or fallback) owns the run."""
        agent, fallback = self.owner(run_id)
        async with self.sessions() as s, s.begin():  # the interrupted execution is now answered
            await s.execute(update(AgentExecution).where(AgentExecution.adk_run_id == run_id,
                                                         AgentExecution.status == "WAITING_APPROVAL")
                            .values(status="RESUMED", stop_reason=f"human decision: {decision} by {by}"))
        execution_id = await self._open(f"approval_{decision}", None, correlation_id, adk_run_id=run_id,
                                        model=self.offline_label if fallback else self.model_label)
        started = time.monotonic()
        token = ANALYSIS_SOURCE.set(self.source_label(fallback))
        try:
            run = await agent.aapprove(run_id, approval_id, decision, by=by, note=note)
        except Exception as e:
            await self._close(agent, execution_id, None, started, error=f"{type(e).__name__}: {e}")
            raise
        finally:
            ANALYSIS_SOURCE.reset(token)
        return await self._close(agent, execution_id, run, started, since_resume=True)

    async def _open(self, purpose: str, trigger_event_id: str | None, correlation_id: str | None,
                    adk_run_id: str | None = None, model: str | None = None) -> int:
        async with self.sessions() as s, s.begin():
            row = AgentExecution(agent_id=self.agent_id, purpose=purpose, trigger_event_id=trigger_event_id,
                                 correlation_id=correlation_id, status="RUNNING", model=model or self.model_label,
                                 adk_run_id=adk_run_id)
            s.add(row)
            await s.execute(update(AgentRecord).where(AgentRecord.id == self.agent_id).values(
                status="PROCESSING", last_heartbeat=datetime.now(UTC)))
            await s.flush()
            return row.id

    async def _close(self, agent: Agent, execution_id: int, run: RunRecord | None, started: float, *,
                     error: str | None = None, since_resume: bool = False) -> RunOutcome:
        now = datetime.now(UTC)
        duration = int((time.monotonic() - started) * 1000)
        events = agent.events(run.id) if run else []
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
