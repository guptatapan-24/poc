from remadk.tools import ToolContext, ToolRegistry, builtin_tools, tool


@tool
def add(ctx, a: int, b: int = 2) -> str:
    """Add two ints."""
    return str(a + b)


def test_schema_inference():
    fn = add.to_openai_schema()["function"]
    assert fn["name"] == "add"
    assert fn["parameters"]["properties"]["a"] == {"type": "integer"}
    assert fn["parameters"]["required"] == ["a"]  # b has a default


def test_invoke_and_default():
    assert add.invoke(ToolContext(), {"a": 3}).content == "5"


def test_tool_error_becomes_observation():
    @tool
    def boom(ctx):
        raise ValueError("x")

    res = boom.invoke(ToolContext(), {})
    assert res.ok is False and "boom failed" in res.content


def test_builtin_finish_sets_context():
    ctx = ToolContext()
    reg = ToolRegistry(builtin_tools())
    reg.get("finish").invoke(ctx, {"summary": "done"})
    assert ctx.finished and ctx.final_summary == "done"


def test_builtin_ask_user_sets_pending():
    ctx = ToolContext()
    ToolRegistry(builtin_tools()).get("ask_user").invoke(ctx, {"question": "which?"})
    assert ctx.pending_question == {"question": "which?"}
