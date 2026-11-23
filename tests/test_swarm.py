"""The swarm verdict loop on the real deepagents graph, every role driven by its own ScriptedModel (offline)."""

import pytest
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.tools import tool

from adk.swarm import CheckResult, Role, Swarm, verdict_of
from adk.testing import ScriptedModel, call

PLAN = "1. change the file\n2. check it"


def task_of(messages):
    return next(str(m.content) for m in messages if isinstance(m, HumanMessage))


def by_round(first, later):
    return lambda messages: later if "did not pass yet" in task_of(messages) else first


class Store:
    """The product's work tree: files in a dict, with its own tools, diff and checks."""

    def __init__(self):
        self.files: dict[str, str] = {}
        self.check_calls = []

        @tool
        def save(path: str, text: str) -> str:
            """Write a file."""
            self.files[path] = text
            return f"saved {path}"

        @tool
        def look(path: str) -> str:
            """Read a file."""
            return self.files.get(path, "(missing)")

        self.save, self.look = save, look

    def diff(self):
        return "\n".join(f"+++ {p}\n+{t}" for p, t in sorted(self.files.items()))

    def changed(self):
        return sorted(self.files)

    def checks_passing_when(self, good):
        def checks(round_no, files):
            self.check_calls.append((round_no, files))
            ok = self.files.get("/src/app.py") == good
            return CheckResult(ok, "1 passed" if ok else "1 failed: wrong value", "run tests")
        return checks


def make(tmp_path, store, *, worker, tester="evidence\nVERDICT: PASS", reviewer="none\nVERDICT: APPROVE",
         coordinator=PLAN, checks=None, max_rounds=3, extra=None, **kw):
    as_list = lambda x: x if isinstance(x, list) else [x]  # noqa: E731
    models = {"coordinator": ScriptedModel(script=as_list(coordinator)), "worker": ScriptedModel(script=as_list(worker)),
              "tester": ScriptedModel(script=as_list(tester)), "reviewer": ScriptedModel(script=as_list(reviewer))}
    roles = {
        "coordinator": Role("You plan.", model=models["coordinator"]),
        "worker": Role("You change code.", name="coder", model=models["worker"], tools=[store.save, store.look],
                       write_tools=["save"]),
        "tester": Role("You test.", model=models["tester"], tools=[store.save, store.look], write_tools=["save"],
                       writable=["/tests/**"]),
        "reviewer": Role("You review.", model=models["reviewer"], tools=[store.look]),
        **(extra or {})}
    swarm = Swarm(roles, state_dir=tmp_path / "swarm", base_dir=tmp_path, checks=checks, diff=store.diff,
                  files=store.changed, max_rounds=max_rounds, **kw)
    return swarm, models


def test_edit_passes_in_one_round(tmp_path):
    store = Store()
    swarm, models = make(tmp_path, store, worker=[call("save", path="/src/app.py", text="good"), "changed /src/app.py"],
                         checks=store.checks_passing_when("good"), context=lambda req: "app.py holds the value")
    result = swarm.run("set the value")
    assert result.status == "done" and result.rounds == 1 and result.output.startswith("DONE")
    assert result.verdicts == {"tester": "pass", "reviewer": "approve"} and result.checks.passed
    tr = result.trace
    assert tr.status == "done"
    kinds = [s.kind for s in tr.steps]
    for k in ("task", "context", "plan", "assign", "model", "edit", "test", "verdict", "done"):
        assert k in kinds, k
    verifiers = [s for s in tr.steps if s.kind == "assign" and s.group == "r1"]
    assert sorted(s.role for s in verifiers) == ["reviewer", "tester"]  # one parallel group
    edit = next(s for s in tr.steps if s.kind == "edit")
    assert edit.role == "coder" and edit.data["files"] == ["/src/app.py"]
    assert store.check_calls == [(1, ["/src/app.py"])]
    # each role's model calls sit under its own assignment
    coder_step = next(s for s in tr.steps if s.kind == "assign" and s.role == "coder")
    assert any(s.parent == coder_step.id and s.kind == "model" for s in tr.steps)
    assert tr.summary["rounds"] == 1 and tr.summary["tokens"]["calls"] >= 5


def test_findings_loop_back_to_the_worker_only(tmp_path):
    store = Store()
    worker = by_round(call("save", path="/src/app.py", text="bad"), call("save", path="/src/app.py", text="good"))
    # a verifier never hears about rounds: it is told by the diff it gets
    reviewer = lambda m: "fine\nVERDICT: APPROVE" if "+good" in task_of(m) else "app.py:1 - wrong value\nVERDICT: CHANGES"  # noqa: E731
    swarm, models = make(tmp_path, store, worker=[worker, "done editing"], reviewer=reviewer)
    result = swarm.run("set the value")
    assert result.status == "done" and result.rounds == 2
    second = [p for p in models["worker"].prompts if "did not pass yet" in task_of(p)]
    assert second, "round 2 was not sent"
    msg = task_of(second[0])
    assert "app.py:1 - wrong value" in msg and "+bad" in msg and "1. change the file" not in msg  # findings + diff only
    loop = next(s for s in result.trace.steps if s.kind == "loop")
    assert result.trace.get(loop.data["back_to"]).role == "coder"


def test_never_done_when_a_verdict_keeps_failing(tmp_path):
    store = Store()
    swarm, _ = make(tmp_path, store, worker=[call("save", path="/src/app.py", text="x"), "ok"],
                    tester="it breaks\nVERDICT: FAIL", max_rounds=2)
    result = swarm.run("do it")
    assert result.status == "not_done" and result.rounds == 2 and result.output.startswith("NOT DONE")
    assert result.trace.status == "not_done" and "it breaks" in result.findings
    assert [s.status for s in result.trace.steps if s.kind == "done"] == ["not_done"]


def test_a_missing_verdict_is_a_fail(tmp_path):
    store = Store()
    swarm, _ = make(tmp_path, store, worker="nothing to do", reviewer="looks fine to me", max_rounds=1)
    result = swarm.run("do it")
    assert result.verdicts["reviewer"] == "unknown" and result.status == "not_done"
    assert verdict_of("a\n**VERDICT: approve**") == "approve" and verdict_of("") == "unknown"


def test_failed_checks_overrule_passing_verdicts(tmp_path):
    store = Store()
    swarm, _ = make(tmp_path, store, worker=call("save", path="/src/app.py", text="bad"),
                    checks=store.checks_passing_when("good"), max_rounds=1)
    result = swarm.run("do it")
    assert result.verdicts == {"tester": "pass", "reviewer": "approve"}
    assert result.status == "not_done" and "Checks FAILED" in result.findings


def test_nothing_to_verify_is_never_done(tmp_path):
    store = Store()
    roles = {"worker": Role("w", model=ScriptedModel(script=["edited"]))}
    result = Swarm(roles, state_dir=tmp_path / "s").run("do it")
    assert result.status == "not_done" and "Nothing could verify" in result.findings


def test_role_surfaces_are_lean_and_writes_are_scoped(tmp_path):
    store = Store()
    tester = [call("save", path="/src/app.py", text="hacked"), call("save", path="/tests/test_app.py", text="t"),
              "VERDICT: PASS"]
    swarm, models = make(tmp_path, store, worker=[call("save", path="/src/app.py", text="good"), "ok"], tester=tester,
                         reviewer=[call("save", path="/src/x.py", text="no"), "VERDICT: APPROVE"])
    swarm.run("do it")
    assert store.files["/src/app.py"] == "good" and store.files["/tests/test_app.py"] == "t" and "/src/x.py" not in store.files
    denied = [s for s in swarm.trace.steps if s.status == "denied"]
    assert {(s.role, s.data["reason"]) for s in denied} == {("tester", "not_writable"), ("reviewer", "not_offered")}
    # the model of each role sees only its own tools, in order, and only its own prompt
    assert models["worker"].bound_tools[0] == ["save", "look"]
    assert models["reviewer"].bound_tools[0] == ["look"]
    system = models["worker"].prompts[0][0]
    assert isinstance(system, SystemMessage) and system.content == "You change code."


def test_verifiers_get_fresh_contexts(tmp_path):
    store = Store()
    swarm, models = make(tmp_path, store, worker=[call("save", path="/src/app.py", text="good"),
                                                  "my private reasoning about it"])
    swarm.run("do it")
    seen = " ".join(str(m.content) for p in models["tester"].prompts + models["reviewer"].prompts for m in p)
    assert "my private reasoning" not in seen and "+good" in seen


def test_research_splits_in_parallel(tmp_path):
    a = ScriptedModel(script=["answer A"])
    b = ScriptedModel(script=["answer B"])
    coordinator = ScriptedModel(script=["1. look\nPARALLEL:\n- part one?\n- part two?"])

    roles = {"coordinator": Role("plan", model=coordinator), "researcher": Role("research", model=a)}
    swarm = Swarm(roles, state_dir=tmp_path / "s")
    original = swarm.agent

    def agent(slot, index=0):
        built = original(slot, index)
        if slot == "researcher" and index == 1:
            built.model = b
        return built

    swarm.agent = agent
    result = swarm.run("a two-part question", mode="research")
    assert result.status == "done" and "## part one?\nanswer A" in result.output and "## part two?\nanswer B" in result.output
    research = [s for s in result.trace.steps if s.kind == "assign" and s.role == "researcher"]
    assert len(research) == 2 and {s.group for s in research} == {"q"}


def test_review_mode_reports_a_verdict(tmp_path):
    roles = {"reviewer": Role("review", model=ScriptedModel(script=["## Findings\nnone\nVERDICT: CHANGES"]))}
    result = Swarm(roles, state_dir=tmp_path / "s").run("review the module", mode="review")
    assert result.status == "done" and result.verdicts == {"reviewer": "changes"}
    with pytest.raises(ValueError):
        Swarm(roles, state_dir=tmp_path / "s").run("x", mode="edit")
    with pytest.raises(ValueError):
        Swarm({"boss": Role("x")}, state_dir=tmp_path / "s")


def test_a_role_that_crashes_is_a_failed_step(tmp_path):
    store = Store()
    swarm, _ = make(tmp_path, store, worker=[RuntimeError("boom")], max_rounds=1)
    result = swarm.run("do it")
    assert result.status == "not_done"
    coder = next(s for s in result.trace.steps if s.kind == "assign" and s.role == "coder")
    assert coder.status == "error"
