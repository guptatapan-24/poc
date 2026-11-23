"""The run trace: every step a run takes, as one JSON document a product or a UI codes against.

A trace is a tree of steps. The runner and ADK's middleware record steps with no product code: the run itself, plan
first, every model call (tokens in/out/cached, input tokens by part), every tool call (name, arguments, result, files
written, refusals), and how the run ended. A product adds its own steps (`open` / `close` / `add`), and an
orchestrator such as `adk.swarm` passes one trace to many runs, so all of them land in one tree.

Every string is redacted with ADK redaction and truncated before it is stored, so a trace can be saved, rendered and
shared without carrying a secret. The schema is versioned: `docs/trace.md`, and the JSON Schema file
`adk/trace/trace.schema.json` (`schema_path()`).
"""

from __future__ import annotations

import json
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from ..redaction import redact

SCHEMA = "adk.trace"
VERSION = 1
KEEP_CHARS = 6000   # one string in a step's data
KEEP_LIST = 200     # items of one list in a step's data
TITLE_CHARS = 300
#: What a step is. Products use these; `kind` outside this list is refused, so UIs can rely on it.
KINDS = ("task", "context", "plan", "assign", "model", "tool", "edit", "test", "review", "verdict", "loop", "done",
         "error")
#: What a step's `status` may be. `running` until it is closed.
STATUSES = ("running", "ok", "error", "denied", "pass", "fail", "approve", "changes", "unknown", "done", "not_done",
            "stopped", "cancelled", "waiting")
#: The kinds of the first trace format (a proof of concept's `trace.json`, no `schema` key), read by `Trace.from_dict`.
LEGACY_KINDS = {"request": "task", "prep": "context", "agent": "assign", "loopback": "loop", "answer": "done"}
#: Input-token parts of a model call (see `adk.telemetry.prompt_parts`).
PARTS = ("system", "skills", "memory", "tools", "task", "context", "history", "tool_outputs")


def clean(value: Any, limit: int = KEEP_CHARS) -> Any:
    """A redacted, truncated, JSON-safe copy of anything."""
    value = redact(value)
    if isinstance(value, str):
        return value if len(value) <= limit else value[:limit] + f"\n[... {len(value) - limit} characters cut ...]"
    if isinstance(value, dict):
        return {str(k): clean(v, limit) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        seq = sorted(value, key=str) if isinstance(value, (set, frozenset)) else list(value)
        items = [clean(v, limit) for v in seq[:KEEP_LIST]]
        if len(seq) > KEEP_LIST:
            items.append(f"[... {len(seq) - KEEP_LIST} more ...]")
        return items
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return clean(str(value), limit)


@dataclass
class Step:
    id: str
    parent: str | None
    role: str
    kind: str
    title: str
    start: float
    end: float | None = None
    status: str = "running"
    agent: str | None = None           # the ADK agent (spec name) that took the step, when one did
    group: str | None = None           # steps of one parallel group share it (drawn side by side)
    tokens: dict[str, int] = field(default_factory=lambda: {"in": 0, "out": 0, "cached": 0})
    parts: dict[str, int] = field(default_factory=dict)  # input tokens by part, when known
    data: dict[str, Any] = field(default_factory=dict)


class Trace:
    """Thread-safe; parallel runs append to one trace. Step ids are `s1, s2, ...` in creation order.

    `Trace("the request")` opens the root step (kind `task`); a step without a parent goes under it.
    """

    def __init__(self, request: str = "", *, run_id: str | None = None, labels: dict[str, Any] | None = None,
                 title: str = "Task started", role: str = "person") -> None:
        self.run_id = run_id or time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
        self.labels: dict[str, Any] = clean(dict(labels or {}))
        self.request = clean(request)
        self.started = time.time()
        self.ended: float | None = None
        self.status = "running"
        self.summary: dict[str, Any] = {}
        self.steps: list[Step] = []
        self._index: dict[str, Step] = {}
        self._lock = threading.RLock()
        self._n = 0
        self.root = self.open("task", role, title, data={"request": request} if request else None)

    # ---- writing --------------------------------------------------------------------------------------
    def open(self, kind: str, role: str, title: str, *, parent: str | None = None, agent: str | None = None,
             group: str | None = None, start: float | None = None, data: dict[str, Any] | None = None) -> str:
        """A step that is under way. Returns its id; `close` it when it ends."""
        if kind not in KINDS:
            raise ValueError(f"unknown step kind {kind!r}: use one of {', '.join(KINDS)}")
        with self._lock:
            self._n += 1
            sid = f"s{self._n}"
            if parent is None and self.steps:
                parent = self.steps[0].id
            elif parent is not None and parent not in self._index:
                raise KeyError(f"no step {parent!r} in this trace")
            step = Step(sid, parent, str(role), kind, clean(title, TITLE_CHARS), start or time.time(), agent=agent,
                        group=group, data=clean(data or {}))
            self.steps.append(step)
            self._index[sid] = step
            return sid

    def close(self, sid: str, *, status: str = "ok", end: float | None = None, tokens: dict[str, int] | None = None,
              parts: dict[str, int] | None = None, data: dict[str, Any] | None = None) -> None:
        if status not in STATUSES:
            raise ValueError(f"unknown step status {status!r}: use one of {', '.join(STATUSES)}")
        with self._lock:
            step = self.get(sid)
            step.end = end or time.time()
            step.status = status
            for k, v in (tokens or {}).items():
                if k in ("in", "out", "cached"):
                    step.tokens[k] = step.tokens.get(k, 0) + int(v or 0)
            for k, v in (parts or {}).items():
                step.parts[k] = step.parts.get(k, 0) + int(v or 0)
            if data:
                step.data.update(clean(data))

    def add(self, kind: str, role: str, title: str, *, status: str = "ok", parent: str | None = None,
            agent: str | None = None, group: str | None = None, start: float | None = None, end: float | None = None,
            tokens: dict[str, int] | None = None, parts: dict[str, int] | None = None,
            data: dict[str, Any] | None = None) -> str:
        """A step that is already over (its end is its start unless given)."""
        sid = self.open(kind, role, title, parent=parent, agent=agent, group=group, start=start, data=data)
        step = self.get(sid)
        self.close(sid, status=status, end=end or step.start, tokens=tokens, parts=parts)
        return sid

    def update(self, sid: str, **data: Any) -> None:
        with self._lock:
            self.get(sid).data.update(clean(data))

    def get(self, sid: str) -> Step:
        with self._lock:
            step = self._index.get(sid)
        if step is None:
            raise KeyError(sid)
        return step

    def children(self, sid: str) -> list[Step]:
        with self._lock:
            return [s for s in self.steps if s.parent == sid]

    def finish(self, status: str = "done", summary: dict[str, Any] | None = None) -> None:
        """The whole run ended: the root step spans it, `status` is the run's honest outcome."""
        with self._lock:
            self.ended = time.time()
            self.status = status
            self.summary = clean({**self.totals(), **(summary or {})})
            root = self.steps[0]
            root.end = self.ended
            if root.status == "running":
                root.status = "ok"

    # ---- reading --------------------------------------------------------------------------------------
    def totals(self) -> dict[str, Any]:
        """Tokens of the model steps: all, by role and by part."""
        with self._lock:
            models = [s for s in self.steps if s.kind == "model"]
        by_role: dict[str, dict[str, int]] = {}
        by_part: dict[str, int] = {}
        for s in models:
            r = by_role.setdefault(s.role, {"calls": 0, "in": 0, "out": 0, "cached": 0})
            r["calls"] += 1
            for k in ("in", "out", "cached"):
                r[k] += int(s.tokens.get(k) or 0)
            for k, v in s.parts.items():
                by_part[k] = by_part.get(k, 0) + int(v or 0)
        tokens = {k: sum(r[k] for r in by_role.values()) for k in ("calls", "in", "out", "cached")}
        return {"tokens": tokens, "by_role": dict(sorted(by_role.items())), "by_part": by_part}

    def to_dict(self) -> dict[str, Any]:
        with self._lock:
            return {"schema": SCHEMA, "version": VERSION, "run_id": self.run_id, "labels": self.labels,
                    "request": self.request, "started": self.started, "ended": self.ended, "status": self.status,
                    "summary": self.summary, "steps": [asdict(s) for s in self.steps]}

    def to_json(self, indent: int | None = 1) -> str:
        """Deterministic: keys sorted, so the same trace gives the same text."""
        return json.dumps(self.to_dict(), indent=indent, sort_keys=True, ensure_ascii=False)

    def save(self, path: str | Path) -> Path:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(self.to_json(), encoding="utf-8")
        tmp.replace(path)
        return path

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Trace:
        """A trace read back, this schema or the first format (no `schema` key; kinds are mapped, see `LEGACY_KINDS`)."""
        legacy = "schema" not in data
        if not legacy and data.get("schema") != SCHEMA:
            raise ValueError(f"not an ADK trace: schema {data.get('schema')!r}")
        if not legacy and int(data.get("version") or 0) > VERSION:
            raise ValueError(f"trace version {data.get('version')} is newer than this ADK reads ({VERSION})")
        trace = cls.__new__(cls)
        trace._lock = threading.RLock()
        trace.run_id = str(data.get("run_id") or "")
        labels = dict(data.get("labels") or {})
        if legacy:
            labels |= {k: data[k] for k in ("workspace", "mode", "engine") if data.get(k)}
        trace.labels, trace.request = labels, data.get("request") or ""
        trace.started, trace.ended = data.get("started") or 0.0, data.get("ended")
        trace.summary = dict(data.get("summary") or {})
        trace.steps = []
        for raw in data.get("steps") or []:
            raw = dict(raw)
            raw["kind"] = LEGACY_KINDS.get(raw.get("kind"), raw.get("kind"))
            raw.setdefault("agent", None)
            raw.setdefault("parts", {})
            raw.setdefault("group", None)
            raw.setdefault("tokens", {"in": 0, "out": 0, "cached": 0})
            raw.setdefault("data", {})
            trace.steps.append(Step(**{k: raw.get(k) for k in Step.__dataclass_fields__ if k in raw}))
        trace._index = {s.id: s for s in trace.steps}
        trace._n = max((int(s.id[1:]) for s in trace.steps if s.id[1:].isdigit()), default=0)
        trace.root = trace.steps[0].id if trace.steps else trace.open("task", "person", "Task started")
        status = data.get("status")
        if not status:
            done = [s for s in trace.steps if s.kind == "done"]
            status = done[-1].status if done else ("running" if trace.ended is None else "done")
        trace.status = status
        return trace

    @classmethod
    def load(cls, path: str | Path) -> Trace:
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))


def schema_path() -> Path:
    """The JSON Schema of `Trace.to_dict()`."""
    return Path(__file__).with_name("trace.schema.json")


def schema() -> dict[str, Any]:
    return json.loads(schema_path().read_text(encoding="utf-8"))


#: Built-in tools that write a file named by their `file_path` / `path` argument.
EDIT_TOOLS = frozenset({"write_file", "edit_file", "delete"})


def files_of(args: dict[str, Any]) -> list[str]:
    return [str(args[k]) for k in ("file_path", "path") if isinstance(args.get(k), str) and args.get(k)]


def render_html(trace: Trace | dict[str, Any]) -> str:
    """A standalone HTML page of the trace: flow chart, summary, details on click. See `adk.trace.html`."""
    from .html import render

    return render(trace.to_dict() if isinstance(trace, Trace) else trace)


__all__ = ["EDIT_TOOLS", "KINDS", "PARTS", "SCHEMA", "STATUSES", "VERSION", "Step", "Trace", "clean", "files_of",
           "render_html", "schema", "schema_path"]

