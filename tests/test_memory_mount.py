"""Memory entries are files: only the file is mounted, never what sits beside it."""

from langchain_core.messages import ToolMessage

from adk.testing import ScriptedModel, call


def _results(model):
    return [m for m in model.prompts[-1] if isinstance(m, ToolMessage)]


def test_a_sibling_env_file_is_not_readable(make_agent, tmp_path):
    (tmp_path / "mem").mkdir()
    (tmp_path / "mem" / "AGENTS.md").write_text("remember this fact")
    (tmp_path / "mem" / ".env").write_text("DB_PASSWORD=hunter2-sibling-value")
    model = ScriptedModel(script=[call("read_file", "c1", file_path="/memory/0/.env"),
                                  call("ls", "c2", path="/memory/0/"),
                                  call("grep", "c3", pattern="hunter2", path="/memory/"),
                                  call("read_file", "c4", file_path="/memory/0/AGENTS.md"), "ok"])
    run = make_agent(model=model, memory=["mem/AGENTS.md"]).run("go")
    assert run.status == "done"
    results = {m.tool_call_id: str(m.content) for m in _results(model)}
    assert all("hunter2" not in text for text in results.values())
    assert ".env" not in results["c2"] and "AGENTS.md" in results["c2"]
    assert "remember this fact" in results["c4"]
    assert "remember this fact" in str(model.prompts[-1][0].content)


def test_memory_edits_apply_on_the_next_turn(make_agent, tmp_path):
    (tmp_path / "AGENTS.md").write_text("first version")
    model = ScriptedModel(script=["a", "b"])
    agent = make_agent(model=model, memory=["AGENTS.md"])
    agent.run("one")
    (tmp_path / "AGENTS.md").write_text("second version")
    agent.run("two")
    assert "second version" in str(model.prompts[-1][0].content)


def test_missing_memory_file_says_so(make_agent):
    run = make_agent(memory=["nope/AGENTS.md"]).run("go")
    assert run.status == "failed" and "memory file not found" in run.stop_reason
