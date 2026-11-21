"""Plan first: one cheap model call writes the plan before any agent runs.

The plan is approved by the engine (`plan.approval = "auto"`) or by a person through the same approval API as a gated
tool call (`approve(run_id, "plan", ...)`), who may edit its steps or ask for a revision. The work then starts from a
fresh context: the request, the approved plan and the optional brief, never the planning or the thread's earlier
transcript (`plan.fresh_context`). A failed or unreadable plan call falls back to a one-step plan made from the request,
so a person who must approve always has something to approve.
"""

from __future__ import annotations

import json
import re
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage

from .context import Plan, RunContext
from .errors import LimitExceeded, RunPaused, RunStopped
from .telemetry import ModelCallRecorder, text_of

#: The approval id of a plan waiting for a person.
PLAN_APPROVAL = "plan"
MAX_STEP_CHARS = 200
MAX_RISKS = 4

PLAN_SYSTEM = """You plan one piece of work for an agent before it starts. Do not do the work.
Answer with ONLY one JSON object, no prose:
{{"needs_plan": true, "title": "<the work, max 8 words>", "steps": ["<step>", ...], "risks": ["<risk>", ...]}}
- steps: 1 to {max_steps} short steps in order, one line each, in plain words; only what was asked for.
- risks: what could go wrong or is unclear; [] when there is nothing real.
- {{"needs_plan": false}} when the message is only a question or chat that needs no work.{extra}"""

REVISE_SYSTEM = """You update the plan of one piece of work after the person asked for a change. Apply their \
instruction: add, remove, reword or reorder steps; keep every step the instruction does not touch, word for word.
Answer with ONLY one JSON object, no prose:
{{"needs_plan": true, "title": "<max 8 words>", "steps": ["<step>", ...], "risks": ["<risk>", ...]}} \
(1 to {max_steps} steps).{extra}"""


def clean_steps(items: Any, limit: int, chars: int = MAX_STEP_CHARS) -> list[str]:
    """Strings, one line each, trimmed and capped, no empties or duplicates."""
    out: list[str] = []
    for item in items if isinstance(items, (list, tuple)) else []:
        text = item.get("text", "") if isinstance(item, dict) else item
        text = " ".join(str(text or "").split())[:chars]
        if text and text not in out:
            out.append(text)
    return out[:limit]


def parse_plan(text: str, limit: int) -> Plan | None | bool:
    """A Plan; False when the model says there is nothing to plan; None when the answer is unreadable."""
    match = re.search(r"\{.*\}", text or "", re.S)
    if not match:
        return None
    try:
        data = json.loads(match.group(0))
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    if data.get("needs_plan") is False:
        return False
    steps = clean_steps(data.get("steps"), limit)
    if not steps:
        return None
    return Plan(title=" ".join(str(data.get("title") or "").split())[:80], steps=steps,
                risks=clean_steps(data.get("risks"), MAX_RISKS))


def fallback_plan(request: str) -> Plan:
    """The engine's own plan when the plan call failed: the request's first sentence, as one step."""
    text = " ".join((request or "").split())
    first = re.split(r"(?<=[.!?])\s", text, maxsplit=1)[0] if text else ""
    return Plan(steps=clean_steps([first or "Do what was asked"], 1), source="fallback")


def plan_message(request: str, plan: Plan, brief: str | None = None) -> str:
    """The work's first message: the request, the approved plan and the brief. Nothing else from the planning."""
    steps = "\n".join(f"{i + 1}. {s}" for i, s in enumerate(plan.steps))
    background = f"\n\nBackground:\n{brief.strip()}" if brief and brief.strip() else ""
    return (f"The request:\n{request.strip()}{background}\n\nThe approved plan (do exactly this, nothing more):\n{steps}\n\n"
            "Do it now: no more planning, no questions unless something blocks you.")


def _user(request: str, brief: str | None) -> str:
    return (f"Background:\n{brief.strip()}\n\n" if brief and brief.strip() else "") + f"The request:\n{request.strip()}"


async def _call(ctx: RunContext, model: Any, system: str, user: str) -> str | None:
    """One model call, counted like any other: a step against the limits, tokens, cost and a `model.call` event."""
    ctx.check_stop()
    ctx.run.steps += 1
    ctx.check_limits()
    config = {"callbacks": [ModelCallRecorder(ctx)], "metadata": {"adk_purpose": "plan", "lc_agent_name": ctx.spec.name}}
    try:
        message = await model.ainvoke([SystemMessage(content=system), HumanMessage(content=user)], config=config)
    except (RunStopped, LimitExceeded, RunPaused):
        raise
    except Exception as e:  # noqa: BLE001 - a failed plan call falls back; the recorder has the error
        ctx.telemetry.emit("plan.failed", error=f"{type(e).__name__}: {e}"[:300])
        return None
    ctx.touch()
    return text_of(message.content)


def _system(template: str, ctx: RunContext) -> str:
    spec = ctx.spec.plan
    extra = f"\n{spec.instructions.strip()}" if spec.instructions.strip() else ""
    return template.format(max_steps=spec.max_steps, extra=extra)


async def make_plan(ctx: RunContext, model: Any, request: str, brief: str | None = None) -> Plan | None:
    """The plan for a request, or None when there is nothing to plan (a plain question). Never raises on a bad answer:
    it falls back to `fallback_plan`."""
    answer = await _call(ctx, model, _system(PLAN_SYSTEM, ctx), _user(request, brief))
    parsed = parse_plan(answer or "", ctx.spec.plan.max_steps)
    if parsed is False:
        return None
    return parsed or fallback_plan(request)


async def revise_plan(ctx: RunContext, model: Any, request: str, plan: Plan, instruction: str,
                      brief: str | None = None) -> Plan | None:
    """The plan with the person's change applied, or None when the revision failed (the old plan stands)."""
    current = "\n".join(f"{i + 1}. {s}" for i, s in enumerate(plan.steps)) or "(empty)"
    user = f"{_user(request, brief)}\n\nThe current plan:\n{current}\n\nThe person's change:\n{instruction.strip()}"
    parsed = parse_plan(await _call(ctx, model, _system(REVISE_SYSTEM, ctx), user) or "", ctx.spec.plan.max_steps)
    if not isinstance(parsed, Plan):
        return None
    return parsed.model_copy(update={"revisions": plan.revisions + 1})
