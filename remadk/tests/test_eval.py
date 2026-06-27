"""Eval harness — declarative scoring, offline with the fake model."""

import pytest

from remadk import Agent, EvalCase, Master, run_eval


def _master_factory(fm, tc):
    def build(case: EvalCase) -> Master:
        worker = Agent(
            "worker", model=fm(tc("finish", {"summary": "did the work"}, "w")), mode="single_shot"
        )
        return Master(
            "orch",
            sub_agents=[worker],
            max_steps=8,
            model=fm(
                tc("delegate_to_worker", {"task": case.input}, "d"),
                tc("finish", {"summary": f"answer: {case.input}"}, "f"),
            ),
        )

    return build


@pytest.mark.asyncio
async def test_eval_all_pass(fm, tc):
    cases = [
        EvalCase("echo", "build a cli", expect_substrings=["answer: build a cli"]),
        EvalCase("delegated", "fix a bug", expect_delegations=["worker"]),
        EvalCase("predicate", "x", predicate=lambda res: res["text"].startswith("answer")),
    ]
    report = await run_eval(_master_factory(fm, tc), cases)
    assert report.ok()
    assert report.total == 3 and report.passed == 3
    assert report.pass_rate == 1.0
    assert "3/3 passed" in report.render()


@pytest.mark.asyncio
async def test_eval_records_failures_without_stopping(fm, tc):
    cases = [
        EvalCase("good", "go", expect_substrings=["answer: go"]),
        EvalCase("bad_substr", "go", expect_substrings=["NOT PRESENT"]),
        EvalCase("bad_delg", "go", expect_delegations=["ghost"]),
    ]
    report = await run_eval(_master_factory(fm, tc), cases)
    assert report.passed == 1 and report.failed == 2
    assert not report.ok()
    failed = {r.name for r in report.results if not r.passed}
    assert failed == {"bad_substr", "bad_delg"}
    # reasons captured per case
    by_name = {r.name: r for r in report.results}
    assert any("missing substring" in x for x in by_name["bad_substr"].reasons)
    assert any("missing delegation" in x for x in by_name["bad_delg"].reasons)


@pytest.mark.asyncio
async def test_eval_zero_arg_factory(fm, tc):
    def build() -> Master:
        return Master("orch", max_steps=4, model=fm(tc("finish", {"summary": "done"}, "f")))

    report = await run_eval(build, [EvalCase("c", "hi", expect_substrings=["done"])])
    assert report.ok()
