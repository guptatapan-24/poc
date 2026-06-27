"""Eval harness — score Master runs against declarative expectations.

A tiny, dependency-free harness: declare :class:`EvalCase`s (input + what the
result must contain / which sub-agents must be delegated to / an optional custom
predicate), hand :func:`run_eval` a factory that builds a fresh Master per case,
and get back an :class:`EvalReport` with pass/fail, reasons and latency. Runs
fully offline with the fake chat model, and works unchanged against a real model.
"""

from __future__ import annotations

import inspect
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence

from ..agent.master import Master
from ..runner import run_master_result


@dataclass
class EvalCase:
    name: str
    input: str
    expect_substrings: Sequence[str] = ()
    expect_delegations: Sequence[str] = ()  # sub-agent slugs expected in the result
    predicate: Optional[Callable[[Dict[str, Any]], bool]] = None  # custom check on result event
    thread_id: str = ""


@dataclass
class CaseResult:
    name: str
    passed: bool
    reasons: List[str]
    latency_ms: float
    text: str


@dataclass
class EvalReport:
    results: List[CaseResult] = field(default_factory=list)

    @property
    def total(self) -> int:
        return len(self.results)

    @property
    def passed(self) -> int:
        return sum(1 for r in self.results if r.passed)

    @property
    def failed(self) -> int:
        return self.total - self.passed

    @property
    def pass_rate(self) -> float:
        return self.passed / self.total if self.total else 0.0

    def ok(self) -> bool:
        return self.failed == 0

    def render(self) -> str:
        lines = [f"Eval: {self.passed}/{self.total} passed ({self.pass_rate:.0%})"]
        for r in self.results:
            mark = "PASS" if r.passed else "FAIL"
            lines.append(f"  [{mark}] {r.name}  ({r.latency_ms:.0f} ms)")
            for reason in r.reasons:
                lines.append(f"         - {reason}")
        return "\n".join(lines)


def _build_master(factory: Callable[..., Master], case: EvalCase) -> Master:
    """Call the factory with the case if it accepts an arg, else with none.

    A per-case factory matters with the fake model (which repeats its last turn) —
    each case needs its own scripted model.
    """
    try:
        n_params = len(inspect.signature(factory).parameters)
    except (TypeError, ValueError):
        n_params = 0
    return factory(case) if n_params else factory()


def _check(case: EvalCase, res: Dict[str, Any]) -> List[str]:
    reasons: List[str] = []
    text = (res.get("text") or "").lower()
    for sub in case.expect_substrings:
        if sub.lower() not in text:
            reasons.append(f"missing substring: {sub!r}")
    delegated = set(res.get("delegations") or {})
    for d in case.expect_delegations:
        if d not in delegated:
            reasons.append(f"missing delegation: {d!r}")
    if case.predicate is not None:
        try:
            if not case.predicate(res):
                reasons.append("predicate returned False")
        except Exception as exc:  # noqa: BLE001 — a bad predicate is a case failure
            reasons.append(f"predicate raised: {exc}")
    return reasons


async def run_eval(
    factory: Callable[..., Master],
    cases: Sequence[EvalCase],
    *,
    checkpointer: Any = None,
) -> EvalReport:
    """Run every case against a fresh Master and score it."""
    report = EvalReport()
    for case in cases:
        t0 = time.perf_counter()
        try:
            master = _build_master(factory, case)
            res = await run_master_result(
                master,
                case.input,
                thread_id=case.thread_id or f"eval-{case.name}",
                checkpointer=checkpointer,
            )
            reasons = _check(case, res)
            text = res.get("text", "")
        except Exception as exc:  # noqa: BLE001 — a crash is a failing case, not a stop
            reasons, text = [f"run raised: {exc}"], ""
        latency_ms = (time.perf_counter() - t0) * 1000
        report.results.append(CaseResult(case.name, not reasons, reasons, latency_ms, text))
    return report
