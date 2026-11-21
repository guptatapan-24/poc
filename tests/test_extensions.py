"""What a product adds without forking ADK: known pitfalls in the prompt, its own middleware and tools, and its own
labels on a run."""

from typing import Any

import pytest
from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import ToolMessage
from langchain_core.tools import tool

from adk import ConfigError, PermissionMap
from adk.pitfalls import MAX_ITEMS, MAX_ITEM_CHARS, cap
from adk.testing import ScriptedModel, call


def system_of(model):
    return str(model.prompts[-1][0].content)


# ---- pitfalls ----------------------------------------------------------------------------------------------
def test_pitfalls_from_a_file_and_a_callable_reach_the_prompt(make_agent, tmp_path):
    (tmp_path / "pitfalls.md").write_text("# lessons\n- Never hard-code the port\n\n* Close files you open\n")
    model = ScriptedModel(script=["ok"])
    seen_runs = []

    def lessons(run):
        seen_runs.append(run.id)
        return ["Ask before deleting data"]

    run = make_agent(model=model, pitfalls=["pitfalls.md"], pitfalls_from=lessons).run("go")
    system = system_of(model)
    assert "Known pitfalls" in system
    for text in ("- Never hard-code the port", "- Close files you open", "- Ask before deleting data"):
        assert text in system
    assert "# lessons" not in system and seen_runs == [run.id]


def test_pitfalls_are_capped():
    items = cap([f"item {i} " + "y" * 500 for i in range(20)])
    assert len(items) <= MAX_ITEMS and all(len(i) <= MAX_ITEM_CHARS for i in items)
    assert cap(["same", "same", "", "  "]) == ["same"]


def test_a_failing_pitfalls_callable_does_not_fail_the_turn(make_agent, recorder):
    def broken(run):
        raise RuntimeError("lessons store down")

    model = ScriptedModel(script=["ok"])
    run = make_agent(model=model, pitfalls_from=broken, sinks=[recorder]).run("go")
    assert run.status == "done" and "Known pitfalls" not in system_of(model)
    assert "lessons store down" in recorder.of("pitfalls.failed")[0]["data"]["error"]


def test_a_missing_pitfalls_file_says_so(make_agent):
    run = make_agent(pitfalls=["nope.md"]).run("go")
    assert run.status == "failed" and "pitfalls file not found" in run.stop_reason


# ---- middleware --------------------------------------------------------------------------------------------
class Marker(AgentMiddleware):
    """Adds a line to every system prompt, says where it ran, and brings a tool of its own."""

    def __init__(self, label: str, log: list[str], run_meta: dict[str, Any]) -> None:
        super().__init__()
        self.label, self.log, self.run_meta = label, log, run_meta

        @tool
        def product_tool() -> str:
            """A tool the product brings with its middleware."""
            return "from the product"

        self.tools = [product_tool]

    @property
    def name(self) -> str:
        return f"Marker-{self.label}"

    async def awrap_model_call(self, request: Any, handler: Any) -> Any:
        self.log.append(self.label)
        kind = self.run_meta.get("kind", "?")
        return await handler(request.override(system_prompt=f"{request.system_prompt}\n[turn kind: {kind}]"))


def test_factories_run_for_main_and_sub_agents_and_see_the_run(make_agent):
    log: list[str] = []
    calls_seen = []

    def factory(ctx, main):
        calls_seen.append(main)
        return Marker("main" if main else "sub", log, ctx.run.meta)

    main = ScriptedModel(script=[call("task", "t1", subagent_type="helper", description="x"), "main done"])
    sub = ScriptedModel(script=["sub done"])
    run = make_agent(model=main, models={"low": sub}, middleware=[factory],
                     subagents=[{"name": "helper", "description": "helps", "prompt": "help", "model": "low"}]
                     ).run("go", meta={"kind": "chat"})
    assert run.status == "done" and run.meta == {"kind": "chat"}
    assert sorted(set(calls_seen)) == [False, True] and "main" in log and "sub" in log
    assert "[turn kind: chat]" in system_of(main) and "[turn kind: chat]" in str(sub.prompts[-1][0].content)


def test_an_instance_goes_on_the_main_agent_only_and_its_tool_is_enforced(make_agent):
    log: list[str] = []
    model = ScriptedModel(script=[call("product_tool", "c1"), "ok"])
    make_agent(model=model, middleware=[Marker("main", log, {})]).run("go")
    result = [m for m in model.prompts[-1] if isinstance(m, ToolMessage)][0]
    assert result.content == "from the product" and set(log) == {"main"}
    # with a permission map, an undeclared product tool is refused like any other
    model = ScriptedModel(script=[call("product_tool", "c1"), "ok"])
    make_agent(model=model, middleware=[Marker("main", [], {})], permissions=["x:y"],
               permission_map=PermissionMap({"x:y": ["r"]})).run("go")
    result = [m for m in model.prompts[-1] if isinstance(m, ToolMessage)][0]
    assert "Permission denied" in result.content and "undeclared_tool" in result.content


def test_bad_middleware_entries_are_refused(make_agent):
    with pytest.raises(ConfigError, match="middleware"):
        make_agent(middleware=["not middleware"])
