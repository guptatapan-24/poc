"""ADK 0.3.1: the gaps a code team found while moving onto ADK 0.3.0 (offline)."""

import random

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from adk.telemetry import CONTEXT_TAGS, prompt_parts, scale_parts


# ---- 19: token parts ---------------------------------------------------------------------------------------------
def test_nested_context_tags_are_counted_once():
    inner = "<context-pack>" + "p" * 200 + "</context-pack>"
    text = "do it " + "<context>\n" + inner + "\n</context>"
    parts = prompt_parts([HumanMessage(content=text)], None)
    assert parts["context"] == len(text) - len("do it ")
    assert parts["task"] == len("do it ")


def _random_text(rng: random.Random, depth: int = 0) -> str:
    out = []
    for _ in range(rng.randint(0, 4)):
        roll = rng.random()
        if roll < 0.35 and depth < 3:
            tag = rng.choice(CONTEXT_TAGS)
            out.append(f"<{tag}>" + _random_text(rng, depth + 1) + f"</{tag}>")
        elif roll < 0.45:
            out.append(rng.choice(["<context>", "</context>", "<context-pack>", "</context-pack>"]))  # unbalanced
        else:
            out.append("x" * rng.randint(0, 50))
    return "".join(out)


def test_token_parts_property_sum_to_billed_and_never_negative():
    rng = random.Random(31)
    for _ in range(500):
        msgs = [SystemMessage(content="s" * rng.randint(0, 300))]
        for _ in range(rng.randint(1, 4)):
            kind = rng.random()
            if kind < 0.5:
                msgs.append(HumanMessage(content=_random_text(rng)))
            elif kind < 0.8:
                msgs.append(AIMessage(content=_random_text(rng)))
            else:
                msgs.append(ToolMessage(content=_random_text(rng), tool_call_id="1"))
        chars = prompt_parts(msgs, None)
        assert all(v >= 0 for v in chars.values()), chars
        total_chars = sum(len(str(m.content)) for m in msgs)
        assert sum(chars.values()) == total_chars  # every character in exactly one part
        billed = rng.randint(0, 20_000)
        scaled = scale_parts(chars, billed)
        assert all(v >= 0 for v in scaled.values()), scaled
        if billed:
            assert sum(scaled.values()) == billed
    assert scale_parts({"system": 0}, 120) == {"history": 120}  # nothing to share it by: still all billed


# ---- 16: a write allow-list and `execute` --------------------------------------------------------------------------
def _exec_agent(make_agent, tmp_path, *, readonly, permissions=("sandbox:exec",)):
    from test_sandbox import FakeSandbox

    from adk.testing import ScriptedModel, call

    (tmp_path / "work").mkdir(exist_ok=True)
    fake = FakeSandbox()
    fake.readonly = readonly
    model = ScriptedModel(script=[call("execute", "c1", command="pytest -q"), "done"])
    agent = make_agent(model=model, sandbox=fake, workspace="work", permissions=list(permissions),
                       surface={"writable": ["/tests/**"]})
    return agent, model, fake


def _result(model, call_id="c1"):
    return next(str(m.content) for m in model.prompts[-1] if isinstance(m, ToolMessage) and m.tool_call_id == call_id)


def test_writable_allows_execute_on_a_read_only_sandbox(make_agent, tmp_path):
    agent, model, fake = _exec_agent(make_agent, tmp_path, readonly=True)
    assert agent.run("go").status == "done"
    assert fake.commands == [("pytest -q", 600)]


def test_writable_still_refuses_execute_on_a_writable_sandbox(make_agent, tmp_path):
    agent, model, fake = _exec_agent(make_agent, tmp_path, readonly=False)
    assert agent.run("go").status == "done"
    assert fake.commands == [] and "may not run shell commands" in _result(model)


def test_a_read_only_sandbox_still_needs_sandbox_exec(make_agent, tmp_path):
    agent, model, fake = _exec_agent(make_agent, tmp_path, readonly=True, permissions=())
    agent.run("go")
    assert fake.commands == [] and "Permission denied" in _result(model)


# ---- 18: model options on the endpoint -----------------------------------------------------------------------------
def test_endpoint_model_options_reach_the_client(monkeypatch):
    import pytest

    from adk import ConfigError
    from adk.models import resolve_model
    from adk.spec import AgentSpec, Endpoint

    monkeypatch.setenv("TEAM_GATEWAY_URL", "http://gateway.invalid/v1")
    monkeypatch.setenv("TEAM_GATEWAY_KEY", "k" * 24)
    ep = Endpoint(api_key_env="TEAM_GATEWAY_KEY", base_url_env="TEAM_GATEWAY_URL",
                  tiers={"high": "big", "mid": "some-model", "low": "small"}, temperature=0, timeout=180, max_retries=1,
                  options={"high": {"temperature": 0.7, "timeout": 300}, "small": {"max_retries": 3}})
    mid = resolve_model("mid", None, ep)
    assert (mid.temperature, mid.request_timeout, mid.max_retries) == (0, 180, 1)
    high = resolve_model("high", None, ep)  # per tier
    assert (high.temperature, high.request_timeout, high.max_retries) == (0.7, 300, 1)
    low = resolve_model("low", None, ep)  # per model name
    assert (low.temperature, low.request_timeout, low.max_retries) == (0, 180, 3)
    plain = resolve_model("mid", None, Endpoint(api_key_env="TEAM_GATEWAY_KEY", tiers={"mid": "m"}))
    assert plain.max_retries == 0 and plain.request_timeout is None  # unset: as in 0.3.0
    monkeypatch.setenv("TEAM_ANTHROPIC_KEY", "a" * 24)
    claude = resolve_model("mid", None, Endpoint(provider="anthropic", api_key_env="TEAM_ANTHROPIC_KEY",
                                                 tiers={"mid": "some-claude"}, temperature=0, timeout=90))
    assert claude.temperature == 0 and claude.default_request_timeout == 90
    spec = AgentSpec.build({"name": "a", "prompt": "p", "endpoint": {
        "api_key_env": "K", "temperature": 0, "options": {"mid": {"timeout": 60}}}})
    assert spec.endpoint.options_for("mid") == {"temperature": 0, "timeout": 60}
    with pytest.raises(ConfigError):
        AgentSpec.build({"name": "a", "prompt": "p", "endpoint": {"api_key_env": "K", "temperature": 5}})
    with pytest.raises(ConfigError):
        AgentSpec.build({"name": "a", "prompt": "p", "endpoint": {"api_key_env": "K", "options": {"mid": {"x": 1}}}})


# ---- 21: the sandbox note names only the tools the agent has -------------------------------------------------------
def _system_prompt(make_agent, tmp_path, offered, *, readonly=False, workdir="/workspace"):
    from test_sandbox import FakeSandbox

    from adk.testing import ScriptedModel

    (tmp_path / "work").mkdir(exist_ok=True)
    fake = FakeSandbox()
    fake.readonly = readonly
    fake.workdir = workdir
    model = ScriptedModel(script=["done"])
    make_agent(model=model, sandbox=fake, workspace="work", permissions=["sandbox:exec"],
               surface={"offered": offered, "builtin_prompt": False}).run("go")
    return str(model.prompts[0][0].content)


def test_note_without_file_tools_does_not_mention_them(make_agent, tmp_path):
    text = _system_prompt(make_agent, tmp_path, ["execute"])
    assert "start in `/workspace`, the workspace root" in text and "Use paths relative to it" in text
    assert "file tool" not in text and "/src" not in text


def test_note_with_file_tools_maps_their_paths(make_agent, tmp_path):
    text = _system_prompt(make_agent, tmp_path, ["execute", "read_file", "edit_file"])
    assert "`/src/a.py` is `src/a.py` in a command (`/workspace/src/a.py`)" in text
    assert "no `/src` folder" in text


def test_no_note_about_commands_without_execute(make_agent, tmp_path):
    assert "Shell commands" not in _system_prompt(make_agent, tmp_path, ["read_file"])
    text = _system_prompt(make_agent, tmp_path, ["read_file"], readonly=True)
    assert "Shell commands" not in text and "read-only" in text
    assert "sandbox" not in _system_prompt(make_agent, tmp_path, ["write_todos"], readonly=True).lower()


def test_backends_name_their_working_directory(tmp_path):
    from adk.sandbox import DockerConfig, DockerSandbox, HttpSandbox

    (tmp_path / "w").mkdir()
    assert DockerSandbox("adk-t", tmp_path / "w", DockerConfig(image="python:3.12-slim")).workdir == "/workspace"
    assert HttpSandbox("http://svc.invalid", "r1", "/work/r1/", key="k" * 20).workdir == "/work/r1"


# ---- 22: execute output shaped by config ---------------------------------------------------------------------------
def test_shape_output_keeps_head_failures_and_tail():
    from adk.sandbox.base import shape_output
    from adk.spec import DEFAULT_FAILURE_PATTERN

    lines = [f"line {i}" for i in range(1000)]
    lines[500] = "E   assert 6.0 == 4"
    lines[600] = "FAILED tests/test_ops.py::test_mean"
    out = shape_output("\n".join(lines), head=5, tail=10, failure_lines=30, failure_pattern=DEFAULT_FAILURE_PATTERN,
                       max_chars=0, line_chars=0)
    kept = out.splitlines()
    assert kept[:5] == lines[:5] and kept[-10:] == lines[-10:]
    assert "E   assert 6.0 == 4" in kept and "FAILED tests/test_ops.py::test_mean" in kept
    assert "[... 983 lines skipped; failure lines kept ...]" in kept and len(kept) == 5 + 1 + 2 + 10
    no_fail = shape_output("\n".join(lines), head=2, tail=2, failure_lines=0, max_chars=0)
    assert "[... 996 lines skipped ...]" in no_fail and "assert" not in no_fail
    assert shape_output("short\noutput\n", head=5, tail=5) == "short\noutput\n"  # small output: untouched
    capped = shape_output("x" * 10_000, head=5, tail=5, max_chars=900, line_chars=0)
    assert len(capped) < 1000 and "characters cut" in capped
    assert shape_output("y" * 50, line_chars=10) == "y" * 10 + "..."


def test_exec_output_config_shapes_what_the_model_sees(make_agent, tmp_path):
    import pytest
    from test_sandbox import FakeSandbox

    from adk import ConfigError
    from adk.testing import ScriptedModel, call

    (tmp_path / "work").mkdir()
    long = "\n".join(["collecting"] * 300 + ["E   assert 1 == 2"] + ["noise"] * 300 + ["1 failed in 0.1s"]) + "\n"
    fake = FakeSandbox({"pytest": (1, long)})
    model = ScriptedModel(script=[call("execute", "c1", command="pytest"), "done"])
    make_agent(model=model, sandbox=fake, workspace="work", permissions=["sandbox:exec"],
               exec_output={"head": 3, "tail": 2, "failure_lines": 5}).run("go")
    seen = _result(model)
    assert "E   assert 1 == 2" in seen and "1 failed in 0.1s" in seen and seen.count("collecting") == 3
    assert "exit code 1" in seen.lower() or "exit code: 1" in seen.lower()  # the exit code is always kept
    plain = ScriptedModel(script=[call("execute", "c1", command="pytest"), "done"])
    make_agent(model=plain, sandbox=FakeSandbox({"pytest": (1, long)}), workspace="work",
               permissions=["sandbox:exec"], name="plain").run("go")
    assert _result(plain).count("collecting") == 300  # without exec_output: as in 0.3.0
    with pytest.raises(ConfigError):
        make_agent(exec_output={"failure_pattern": "(unclosed"})


# ---- 15: per-role sandbox in the swarm -------------------------------------------------------------------------------
class ModeSandbox:
    """A fake shared sandbox that records the mount mode every command ran under."""

    network_switch = True
    workdir = "/workspace"

    def __init__(self):
        import threading

        self.readonly, self.network, self.running = False, False, False
        self.runs, self.ensured, self.written, self.closed = [], [], {}, 0
        self.lock = threading.Lock()

    @property
    def id(self):
        return "team-1"

    def ensure(self, *, readonly=None, network=None):
        self.ensured.append(readonly)
        if readonly is not None:
            self.readonly = readonly
        if network is not None:
            self.network = network

    def exec(self, command, *, timeout=600, on_output=None):
        from adk.sandbox import ExecResult

        self.runs.append((command, self.readonly))
        return ExecResult(code=0, output=f"ran {command}\n", seconds=0.01)

    def read_file(self, path):
        return self.written.get(path, b"")

    def write_file(self, path, data):
        if self.readonly:
            raise PermissionError("read-only mount")
        self.written[path] = data

    def list_files(self, path=""):
        return []

    def close(self):
        self.closed += 1


def _team(tmp_path, sandbox, **role_kw):
    from adk.swarm import Role, Swarm
    from adk.testing import ScriptedModel, call

    worker = ScriptedModel(script=[call("execute", "w1", command="make change"), "changed"])
    tester = ScriptedModel(script=[call("execute", "t1", command="run tests"), "VERDICT: PASS"])
    reviewer = ScriptedModel(script=[call("execute", "r1", command="look"), "VERDICT: APPROVE"])
    common = {"permissions": ["sandbox:exec"], "offered": ["execute"]}
    roles = {"worker": Role("w", model=worker, **common, **role_kw.get("worker", {})),
             "tester": Role("t", model=tester, writable=["/tests/**"], **common, **role_kw.get("tester", {})),
             "reviewer": Role("r", model=reviewer, **common, **role_kw.get("reviewer", {}))}
    swarm = Swarm(roles, state_dir=tmp_path / "s", sandbox=sandbox, diff=lambda: "+x")
    return swarm, {"worker": worker, "tester": tester, "reviewer": reviewer}


def test_each_role_gets_its_view_of_the_team_sandbox(tmp_path):
    sb = ModeSandbox()
    swarm, models = _team(tmp_path, sb, reviewer={"sandbox": "none"})
    result = swarm.run("do it")
    assert result.status == "done", result.output
    # the worker ran writable; the tester read-only, and its `writable` allow-list did not refuse the command
    assert sb.runs == [("make change", False), ("run tests", True)]
    # the reviewer has no sandbox: its execute is not even a tool it has
    assert swarm.agent("reviewer").sandbox is None
    assert "Shell commands" not in str(models["reviewer"].prompts[0][0].content)
    assert swarm.agent("tester").sandbox.readonly and not swarm.agent("worker").sandbox.readonly
    assert swarm.agent("tester").sandbox.sandbox is sb
    swarm.agent("tester").close()
    assert sb.closed == 0  # a view owns nothing
    swarm.close()
    assert sb.closed == 1


def test_role_sandbox_choices_and_errors(tmp_path):
    import pytest

    from adk.swarm import Role, Swarm

    sb, own = ModeSandbox(), ModeSandbox()
    swarm, _ = _team(tmp_path, sb, tester={"sandbox": "writable"}, reviewer={"sandbox": own})
    assert not swarm.role_sandbox("tester").readonly and swarm.role_sandbox("reviewer") is own
    with pytest.raises(ValueError, match=r"Swarm\(sandbox"):
        Swarm({"worker": Role("w", sandbox="readonly")}, state_dir=tmp_path / "x")
    with pytest.raises(ValueError, match="not 'ro'"):
        Swarm({"worker": Role("w", sandbox="ro")}, state_dir=tmp_path / "x", sandbox=sb)
    # 0.3.0 hosts: no team sandbox, one sandbox for every role through agent_options, unchanged
    old = Swarm({"worker": Role("w"), "tester": Role("t")}, state_dir=tmp_path / "y", agent_options={"sandbox": sb})
    assert old.agent("worker").sandbox is sb and old.agent("tester").sandbox is sb
    per_role = Swarm({"worker": Role("w", agent_options={"sandbox": own})}, state_dir=tmp_path / "z",
                     agent_options={"sandbox": sb})
    assert per_role.agent("worker").sandbox is own


def test_views_never_change_the_mode_under_a_running_command():
    import threading
    import time

    from adk.sandbox import views

    sb = ModeSandbox()
    started, release = threading.Event(), threading.Event()
    plain_exec = sb.exec

    def slow_exec(command, **kw):
        if command == "slow":
            started.set()
            release.wait(5)
        return plain_exec(command, **kw)

    sb.exec = slow_exec
    ro, rw = views(sb)
    t1 = threading.Thread(target=ro.exec, args=("slow",))
    t1.start()
    started.wait(5)
    ro.exec("fast read")  # same mode: runs beside the slow one
    t2 = threading.Thread(target=rw.exec, args=("write",))
    t2.start()
    time.sleep(0.1)
    assert [c for c, _ in sb.runs] == ["fast read"]  # the writable command waits for the read-only ones
    release.set()
    t1.join(5)
    t2.join(5)
    assert sb.runs == [("fast read", True), ("slow", True), ("write", False)]
    import pytest

    with pytest.raises(PermissionError):
        ro.write_file("a.txt", b"x")
    rw.write_file("a.txt", b"x")
    assert sb.written == {"a.txt": b"x"} and ro.workdir == "/workspace" and ro.id == "team-1"


# ---- 17: which roles get the context -----------------------------------------------------------------------------
PACK = "PACK: ops.py:16 holds mean()"


def _first_task(model):
    from langchain_core.messages import HumanMessage

    return next(str(m.content) for m in model.prompts[0] if isinstance(m, HumanMessage))


def _ctx_team(tmp_path, **kw):
    from adk.swarm import Role, Swarm
    from adk.testing import ScriptedModel

    models = {"coordinator": ScriptedModel(script=["1. fix it"]), "worker": ScriptedModel(script=["fixed"]),
              "tester": ScriptedModel(script=["VERDICT: PASS"]), "reviewer": ScriptedModel(script=["VERDICT: APPROVE"])}
    roles = {slot: Role(slot, model=m) for slot, m in models.items()}
    swarm = Swarm(roles, state_dir=tmp_path / "s", context=lambda req: PACK, diff=lambda: "+x", **kw)
    return swarm, models


def test_the_coordinator_does_not_get_the_context_by_default(tmp_path):
    swarm, models = _ctx_team(tmp_path)
    assert swarm.run("fix mean", brief="python repo").status == "done"
    plan = _first_task(models["coordinator"])
    assert PACK not in plan and "python repo" in plan  # the brief only
    assert PACK in _first_task(models["worker"]) and "<context>" in _first_task(models["worker"])
    assert PACK not in _first_task(models["tester"]) and PACK not in _first_task(models["reviewer"])


def test_plan_context_gives_the_coordinator_a_summary(tmp_path):
    seen = []

    def summary(request, context):
        seen.append(context)
        return "1 place: ops.py:16"

    swarm, models = _ctx_team(tmp_path, plan_context=summary)
    swarm.run("fix mean")
    plan = _first_task(models["coordinator"])
    assert "1 place: ops.py:16" in plan and PACK not in plan and seen == [PACK]


def test_context_roles_choose_who_gets_it(tmp_path):
    import pytest

    from adk.swarm import Swarm

    swarm, models = _ctx_team(tmp_path, context_roles=["coordinator", "worker", "tester"])
    swarm.run("fix mean")
    assert PACK in _first_task(models["coordinator"]) and PACK in _first_task(models["worker"])
    assert PACK in _first_task(models["tester"]) and PACK not in _first_task(models["reviewer"])
    swarm, models = _ctx_team(tmp_path / "b", context_roles=[])
    swarm.run("fix mean")
    assert all(PACK not in _first_task(m) for m in models.values())
    with pytest.raises(ValueError, match="context_roles"):
        Swarm({}, state_dir=tmp_path, context_roles=["boss"])


def test_a_failing_plan_context_is_not_fatal(tmp_path):
    def broken(request, context):
        raise RuntimeError("no summary")

    swarm, models = _ctx_team(tmp_path, plan_context=broken)
    result = swarm.run("fix mean")
    assert result.status == "done" and PACK not in _first_task(models["coordinator"])
    assert any(s.title == "plan_context failed" for s in result.trace.steps)
