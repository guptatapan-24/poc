"""One run's durable record, and the live context middleware and the runner share."""

from __future__ import annotations

import hashlib
import json
import os
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field

from .authz import Authorizer, Principal, normalize
from .errors import LimitExceeded, RunStopped
from .spec import AgentSpec
from .telemetry import Telemetry

Status = Literal["running", "idle", "waiting_approval", "paused", "done", "stopped", "cancelled", "failed"]
TERMINAL = ("done", "stopped", "cancelled", "failed")
WARN_AT = 0.8


def principal_key(principal: Principal, *, local: bool = False) -> str:
    """Who a thread and its "always" answers belong to: the human, else the agent acting on its own. With auth `none`
    and no human, every caller is the same local user: "local"."""
    if principal.human is not None:
        return f"human:{principal.human.id}"
    return "local" if local else f"agent:{principal.agent.id}"


class Approval(BaseModel):
    id: str = Field(description="The tool call's id. Use it to answer.")
    interrupt_id: str
    tool: str
    args_preview: str = ""
    args: dict[str, Any] | None = Field(None, description="The full arguments, redacted (long strings cut), so the "
                                                           "person sees what they approve.")
    permissions: list[str] = Field(default_factory=list)
    decision: Literal["approve", "reject", "always"] | None = None
    by: str | None = None
    note: str | None = None


class Plan(BaseModel):
    """The plan of a plan-first run. `steps` is what the work starts from once `status` is approved."""

    title: str = ""
    steps: list[str] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)
    status: Literal["proposed", "approved", "rejected"] = "proposed"
    source: Literal["model", "fallback", "edited"] = "model"
    revisions: int = 0
    by: str | None = None


class RunRecord(BaseModel):
    id: str = Field(default_factory=lambda: uuid4().hex)
    thread_id: str = ""
    agent: str
    input: str | None = None
    trigger: str = "manual"
    continuous: bool = False
    status: Status = "running"
    stop_reason: str | None = None
    output: str | None = None
    principal: Principal
    turns: int = 0
    steps: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    spend_usd: float = 0.0
    active_seconds: float = 0.0
    failures: int = 0
    goal_summary: str | None = None
    next_turn_at: float | None = None
    backoff_seconds: float | None = None  # the last wait of the idle back-off (trigger.idle_backoff)
    approvals: list[Approval] = Field(default_factory=list)
    inbox: list[str] = Field(default_factory=list)
    planning: bool = Field(False, description="This run plans first (spec `plan.enabled`, or the run's own choice).")
    plan: Plan | None = None
    brief: str | None = Field(None, description="Background for the plan and the work, e.g. what exists already.")
    meta: dict[str, Any] = Field(default_factory=dict, description="The host's own labels for this run, for its "
                                                                     "middleware and tools. Not used by ADK.")
    deny: list[str] = Field(default_factory=list, description="Tool names or permissions refused for this run only "
                                                              "(narrows the agent, never widens it).")
    graph_thread: str | None = Field(None, description="The checkpoint thread when it is not thread_id (fresh context).")
    created_at: float = Field(default_factory=time.time)
    updated_at: float = Field(default_factory=time.time)

    def public(self) -> dict[str, Any]:
        return self.model_dump(exclude={"inbox", "brief"})


@dataclass
class RunContext:
    spec: AgentSpec
    run: RunRecord
    telemetry: Telemetry
    authorizer: Authorizer
    save: Any = lambda *_: None
    allowances: Any = None  # the RunStore: tools a person said "always" to, per thread
    killed: Any = lambda: None
    stop_requested: str | None = None
    capture: str = "preview"
    unpriced: str | None = None
    warned: bool = False
    turn_started: float | None = None
    progress_at: float = field(default_factory=time.time)
    progress_count: int = 0
    seen: set[str] = field(default_factory=set)
    soft_marks: set[float] = field(default_factory=set)
    base_steps: int = 0
    base_spend: float = 0.0
    base_seconds: float = 0.0
    trace: Any = None               # adk.trace.Trace this run records into, if any
    trace_step: str | None = None   # the step model and tool steps of this run go under
    trace_role: str | None = None   # the role shown on them (default: the agent's name)
    denied_hooks: list[Any] = field(default_factory=list)  # extension middleware's on_tool_denied

    def __post_init__(self) -> None:
        self.capture = self.spec.telemetry.capture
        if self.capture == "full" and "telemetry:capture_full" not in {normalize(p) for p in self.spec.permissions}:
            self.capture = "preview"
            self.telemetry.emit("telemetry.capture_refused", reason="agent lacks telemetry:capture_full")

    # ---- progress -------------------------------------------------------------------------------------
    def touch(self) -> None:
        """Alive, but not progress: restart the stall timer when a new attempt begins."""
        self.progress_at = time.time()

    def note_progress(self, signature: Any) -> None:
        """Only something new is progress: the same call with the same result, again and again, is a stuck agent."""
        digest = hashlib.sha256(json.dumps(signature, default=str, sort_keys=True).encode()).hexdigest()
        if digest not in self.seen:
            self.seen.add(digest)
            self.progress_count += 1
            self.progress_at = time.time()
            self.run.failures = 0

    # ---- usage ----------------------------------------------------------------------------------------
    def price(self, model: str, tokens: dict[str, int], meta: dict[str, Any]) -> float | None:
        """Cost of one call, or None when no price is known."""
        headers = meta.get("headers") or {}
        for reported in (meta.get("cost_usd"), headers.get("x-litellm-response-cost")):
            try:
                if reported is not None:
                    return float(reported)
            except (TypeError, ValueError):
                pass
        table: dict[str, Any] = {k: v.model_dump() for k, v in self.spec.pricing.items()}
        try:
            table = json.loads(os.environ.get("ADK_PRICES") or "{}") | table
        except ValueError:
            pass
        price = table.get(model) or table.get(model.rsplit(":", 1)[-1])
        if not price:
            if tokens["input_tokens"] or tokens["output_tokens"]:
                self.unpriced = model
            return None
        read, write = tokens["cache_read_tokens"], tokens["cache_write_tokens"]
        fresh = max(0, tokens["input_tokens"] - read - write)
        return (fresh * price["input"] + tokens["output_tokens"] * price["output"]
                + read * (price.get("cache_read") if price.get("cache_read") is not None else price["input"])
                + write * (price.get("cache_write") if price.get("cache_write") is not None else price["input"])) / 1e6

    def add_usage(self, tokens: dict[str, int], cost: float | None) -> None:
        self.run.tokens_in += tokens["input_tokens"]
        self.run.tokens_out += tokens["output_tokens"]
        self.run.spend_usd += cost or 0.0
        self.save(self.run)

    # ---- limits ---------------------------------------------------------------------------------------
    def seconds_used(self) -> float:
        live = time.time() - self.turn_started if self.turn_started else 0.0
        return self.run.active_seconds + live

    def start_turn(self) -> None:
        self.turn_started = time.time()
        self.touch()
        if self.spec.limits.per == "turn":
            self.base_steps, self.base_spend, self.base_seconds = self.run.steps, self.run.spend_usd, self.run.active_seconds
            self.soft_marks.clear()

    def end_turn(self) -> None:
        self.run.active_seconds = self.seconds_used()
        self.turn_started = None

    def owner_key(self) -> str:
        return principal_key(self.run.principal, local=self.spec.auth.mode == "none")

    def check_stop(self) -> None:
        reason = self.stop_requested or self.killed()
        if reason:
            raise RunStopped(reason)

    def usage(self) -> dict[str, float]:
        limits = self.spec.limits
        return {"steps": (self.run.steps - self.base_steps) / limits.max_steps if limits.max_steps else 0.0,
                "seconds": (self.seconds_used() - self.base_seconds) / limits.max_seconds if limits.max_seconds else 0.0,
                "spend": (self.run.spend_usd - self.base_spend) / limits.max_spend_usd if limits.max_spend_usd else 0.0}

    def check_limits(self) -> None:
        limits = self.spec.limits
        if limits.end_date and datetime.now(timezone.utc) >= limits.end_date:
            raise LimitExceeded("end_date", f"The end date {limits.end_date.isoformat()} has passed.")
        used = self.usage()
        if used["steps"] > 1:
            raise LimitExceeded("limit_steps", f"Step limit reached ({limits.max_steps} model calls).")
        if used["seconds"] > 1:
            raise LimitExceeded("limit_time", f"Time limit reached ({limits.max_seconds:g} s).")
        if used["spend"] >= 1:
            raise LimitExceeded("limit_spend", f"Spend limit reached (${limits.max_spend_usd:g}).")
        if limits.max_spend_usd and self.unpriced:
            raise LimitExceeded("limit_spend_unpriced",
                                f"max_spend_usd is set but model {self.unpriced} has no price. Add it to [pricing].")


class RunStore:
    """Run records and events on local disk: what survives a restart beside the checkpoints.

    Records are written atomically. One serving process per state dir; `claim` enforces that.
    """

    LEASE_SECONDS = 30

    def __init__(self, root: Path) -> None:
        self.root = Path(root) / "runs"
        self.root.mkdir(parents=True, exist_ok=True)
        self.lease_path = Path(root) / "serve.lease"
        self.owner = uuid4().hex
        self.records: dict[str, RunRecord] = {}
        self.events: dict[str, list[dict[str, Any]]] = {}

    def _safe(self, run_id: str) -> bool:
        return len(run_id) == 32 and run_id.isalnum()

    def save(self, run: RunRecord) -> None:
        run.updated_at = time.time()
        self.records[run.id] = run
        target = self.root / f"{run.id}.json"
        tmp = target.with_suffix(f".{self.owner}.tmp")
        tmp.write_text(run.model_dump_json(), encoding="utf-8")
        os.replace(tmp, target)

    def get(self, run_id: str) -> RunRecord | None:
        if run_id in self.records:
            return self.records[run_id]
        path = self.root / f"{run_id}.json"
        if not self._safe(run_id) or not path.exists():
            return None
        self.records[run_id] = RunRecord.model_validate_json(path.read_text(encoding="utf-8"))
        return self.records[run_id]

    def all(self) -> list[RunRecord]:
        for path in self.root.glob("*.json"):
            self.get(path.stem)
        return sorted(self.records.values(), key=lambda r: r.created_at)

    def event_log(self, run_id: str) -> list[dict[str, Any]]:
        if run_id not in self.events:
            path = self.root / f"{run_id}.events.jsonl"
            lines = path.read_text(encoding="utf-8").splitlines() if self._safe(run_id) and path.exists() else []
            self.events[run_id] = [json.loads(line) for line in lines]
        return self.events[run_id]

    def append_event(self, event: dict[str, Any]) -> None:
        log = self.event_log(event["run_id"])
        log.append(event)
        with (self.root / f"{event['run_id']}.events.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps(event, default=str) + "\n")

    def claim(self) -> bool:
        """The serve lease. False when a live process holds it; a dead one's lease expires."""
        self.lease_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(self.lease_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, self.owner.encode())
            os.close(fd)
            return True
        except FileExistsError:
            try:
                age = time.time() - self.lease_path.stat().st_mtime
                if self.lease_path.read_text() == self.owner:
                    return True
                if age <= self.LEASE_SECONDS:
                    return False
                self.lease_path.unlink(missing_ok=True)
            except OSError:
                return False
            return self.claim()

    # ---- small JSON maps beside the run records --------------------------------------------------------
    def _read_map(self, name: str) -> dict[str, Any]:
        try:
            data = json.loads((self.lease_path.parent / name).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _write_map(self, name: str, data: dict[str, Any]) -> None:
        path = self.lease_path.parent / name
        tmp = path.with_suffix(f".{self.owner}.tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        os.replace(tmp, path)

    # ---- who owns a thread ------------------------------------------------------------------------------
    def thread_owner(self, thread_id: str) -> str | None:
        owner = self._read_map("threads.json").get(thread_id)
        return owner if isinstance(owner, str) else None

    def claim_thread(self, thread_id: str, owner: str) -> None:
        """Records the first principal to use a thread; an existing owner is never replaced."""
        data = self._read_map("threads.json")
        if thread_id not in data:
            data[thread_id] = owner
            self._write_map("threads.json", data)

    # ---- "always" answers to approvals, per thread AND principal ---------------------------------------
    def allowed(self, thread_id: str, owner: str) -> set[str]:
        entry = self._read_map("allowances.json").get(thread_id)
        tools = entry.get(owner) if isinstance(entry, dict) else None  # anything else: fail closed
        return set(tools) if isinstance(tools, list) else set()

    def allow(self, thread_id: str, owner: str, tool: str) -> None:
        data = self._read_map("allowances.json")
        entry = data.get(thread_id) if isinstance(data.get(thread_id), dict) else {}
        entry[owner] = sorted({*(entry.get(owner) or []), tool})
        data[thread_id] = entry
        self._write_map("allowances.json", data)

    def renew(self) -> None:
        os.utime(self.lease_path)

    def release(self) -> None:
        try:
            if self.lease_path.read_text() == self.owner:
                self.lease_path.unlink()
        except OSError:
            pass
