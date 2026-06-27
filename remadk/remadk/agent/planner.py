"""Planning & task-generation agent — built from RemADK's own primitives.

A planner is just an :class:`Agent` in ``single_shot`` mode with one tool:
``record_plan``. The model reads a goal and emits an ordered, dependency-aware
task list in a single turn. ``record_plan`` validates the structure (unique ids,
existing dependency refs, no cycles), topologically orders it, stashes it on
``ctx.runtime["plan"]`` and ends the run.

    from remadk.agent.planner import make_planner, get_plan

    planner = make_planner(resolver=resolver, level="high")
    ctx = ToolContext()
    planner.invoke("Ship a login page", ctx=ctx)
    plan = get_plan(ctx)   # [{"id": "t1", "title": ..., "depends_on": [...]}, ...]
"""

from __future__ import annotations

from typing import Any, List, Optional

from ..tools.base import ToolContext, ToolResult, tool
from .base import Agent

PLANNER_PROMPT = (
    "You are a planning agent. Given a goal, decompose it into the smallest set "
    "of concrete, ordered tasks that fully achieve it. Call `record_plan` exactly "
    "once with the full task list. Each task needs a short stable `id` (e.g. t1), "
    "a one-line `title`, and `depends_on` (list of ids that must finish first; "
    "empty for the first tasks). Dependencies must form a DAG — no cycles. Do not "
    "invent work beyond the goal."
)


def validate_plan(tasks: List[dict]) -> List[dict]:
    """Normalise + validate a task list; return it in topological order.

    Raises ``ValueError`` on an empty plan, missing title, duplicate/unknown id,
    or a dependency cycle. Pure — no agent/loop coupling, so it tests standalone.
    """
    if not tasks:
        raise ValueError("plan is empty")

    norm: List[dict] = []
    seen: set[str] = set()
    for i, t in enumerate(tasks):
        tid = str(t.get("id") or f"t{i + 1}").strip()
        title = str(t.get("title") or "").strip()
        if not title:
            raise ValueError(f"task {tid!r} has no title")
        if tid in seen:
            raise ValueError(f"duplicate task id {tid!r}")
        seen.add(tid)
        deps = [str(d).strip() for d in (t.get("depends_on") or [])]
        norm.append({"id": tid, "title": title, "depends_on": deps})

    for t in norm:
        for d in t["depends_on"]:
            if d not in seen:
                raise ValueError(f"task {t['id']!r} depends on unknown id {d!r}")
            if d == t["id"]:
                raise ValueError(f"task {t['id']!r} depends on itself")

    # Kahn's algorithm: gives a topological order and detects any cycle.
    incoming = {t["id"]: set(t["depends_on"]) for t in norm}
    by_id = {t["id"]: t for t in norm}
    ready = [tid for tid, deps in incoming.items() if not deps]
    ordered: List[dict] = []
    while ready:
        tid = ready.pop(0)
        ordered.append(by_id[tid])
        for other, deps in incoming.items():
            if tid in deps:
                deps.discard(tid)
                if not deps:
                    ready.append(other)
    if len(ordered) != len(norm):
        stuck = sorted(set(by_id) - {t["id"] for t in ordered})
        raise ValueError(f"dependency cycle among tasks {stuck}")
    return ordered


@tool(
    name="record_plan",
    description=(
        "Record the final ordered task list and end the run. tasks is a list of "
        "{id, title, depends_on} objects; depends_on lists task ids that must "
        "complete first. Must form a DAG (no cycles)."
    ),
)
def record_plan(ctx: ToolContext, tasks: List[dict], notes: str = "") -> ToolResult:
    try:
        plan = validate_plan(tasks)
    except ValueError as exc:
        # Hand the error back so the loop model can correct it next turn.
        return ToolResult.error(f"invalid plan: {exc}")
    ctx.runtime["plan"] = plan
    if notes:
        ctx.runtime["plan_notes"] = notes
    ctx.finished = True
    ctx.final_summary = f"Planned {len(plan)} task(s)."
    return ToolResult.success(
        "\n".join(f"{i + 1}. [{t['id']}] {t['title']}" for i, t in enumerate(plan)),
        finished=True,
        task_count=len(plan),
    )


def get_plan(ctx: ToolContext) -> List[dict]:
    """Pull the recorded plan off the run context (empty list if none)."""
    return ctx.runtime.get("plan", [])


def make_planner(
    *,
    name: str = "planner",
    model: Any = None,
    resolver: Any = None,
    level: Optional[str] = None,
    mode: str = "loop",
    max_steps: int = 4,
    system_prompt: str = PLANNER_PROMPT,
    **kwargs: Any,
) -> Agent:
    """An :class:`Agent` preconfigured to emit validated task plans.

    Default ``mode="loop"`` (capped at a few steps) lets the model retry if it
    emits an invalid plan; use ``mode="single_shot"`` for a strict one-turn call.
    """
    return Agent(
        name,
        tools=[record_plan],
        system_prompt=system_prompt,
        model=model,
        resolver=resolver,
        level=level,  # type: ignore[arg-type]
        mode=mode,  # type: ignore[arg-type]
        max_steps=max_steps,
        **kwargs,
    )


def _selfcheck() -> None:
    from langchain_core.messages import AIMessage

    from ..models.factory import make_fake_chat_model

    # validator: good plan topo-orders, bad plans raise.
    out = validate_plan(
        [
            {"id": "b", "title": "build", "depends_on": ["a"]},
            {"id": "a", "title": "design", "depends_on": []},
        ]
    )
    assert [t["id"] for t in out] == ["a", "b"], out
    for bad in ([], [{"title": ""}], [{"id": "x", "title": "x", "depends_on": ["y"]}]):
        try:
            validate_plan(bad)  # type: ignore[arg-type]
        except ValueError:
            pass
        else:
            raise AssertionError(f"expected ValueError for {bad!r}")
    # cycle
    try:
        validate_plan(
            [
                {"id": "a", "title": "a", "depends_on": ["b"]},
                {"id": "b", "title": "b", "depends_on": ["a"]},
            ]
        )
    except ValueError:
        pass
    else:
        raise AssertionError("expected cycle ValueError")

    # end-to-end: a fake model that calls record_plan once drives the real agent.
    fake = make_fake_chat_model(
        [
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "record_plan",
                        "args": {
                            "tasks": [
                                {"id": "t2", "title": "Write form", "depends_on": ["t1"]},
                                {"id": "t1", "title": "Design UI", "depends_on": []},
                            ]
                        },
                        "id": "p1",
                    }
                ],
            )
        ]
    )
    planner = make_planner(model=fake, mode="single_shot")
    ctx = ToolContext()
    planner.invoke("Build a login page", ctx=ctx)
    plan = get_plan(ctx)
    assert [t["id"] for t in plan] == ["t1", "t2"], plan
    assert ctx.finished
    print("planner selfcheck ok:", [t["title"] for t in plan])


if __name__ == "__main__":
    _selfcheck()
