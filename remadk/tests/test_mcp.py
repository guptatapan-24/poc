import pytest
from langchain_core.tools import StructuredTool

from remadk.mcp import connect_mcp
from remadk.mcp.client import _to_remtool
from remadk.tools import ToolContext


def _adder(a: int, b: int) -> str:
    """add two ints"""
    return str(a + b)


def test_mcp_tool_adapts_to_remtool():
    lc = StructuredTool.from_function(_adder, name="adder", description="add two ints")
    rt = _to_remtool(lc)
    assert rt.name == "adder"
    props = rt.to_openai_schema()["function"]["parameters"]["properties"]
    assert "a" in props and "b" in props
    res = rt.invoke(ToolContext(), {"a": 2, "b": 3})
    assert res.ok and res.content == "5"


def test_connect_mcp_requires_extra():
    try:
        import langchain_mcp_adapters  # noqa: F401
        pytest.skip("mcp extra is installed; nothing to assert")
    except ImportError:
        with pytest.raises(ImportError, match="mcp"):
            connect_mcp({"x": {"url": "http://localhost/mcp", "transport": "streamable_http"}})
