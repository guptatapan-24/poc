import pytest

from remadk.metrics.usage import UsageMetrics
from remadk.observability.otel import Tracer


def test_nested_spans_and_pass():
    t = Tracer()
    with t.span("run", kind="run", run_id="r1") as root:
        with t.span("child") as c:
            c.set(x=1)
    tree = t.last_root().to_dict()
    assert tree["status"] == "ok"
    assert tree["children"][0]["attributes"] == {"x": 1}
    assert tree["children"][0]["run_id"] == "r1"  # inherited from parent


def test_failure_capture_is_retraceable():
    t = Tracer()
    with pytest.raises(ValueError):
        with t.span("run", kind="run", run_id="r1"):
            with t.span("tool:boom", kind="tool", args={"a": 1}) as sp:
                sp.set(state="midway")
                raise ValueError("kaboom")
    tool_span = t.last_root().children[0]
    assert tool_span.status == "error"
    assert "kaboom" in tool_span.error
    assert tool_span.attributes["args"] == {"a": 1}      # full args retained
    assert tool_span.attributes["state"] == "midway"     # state context retained


def test_fail_open_disabled_tracer_still_yields_span():
    t = Tracer(enabled=False)
    with t.span("x") as sp:  # must not crash, must yield a usable span
        sp.set(y=2)
    assert t.roots == []  # nothing recorded when disabled


def test_usage_metrics_rollup_and_hot_cold():
    m = UsageMetrics()
    for _ in range(5):
        m.record("tool", "hot_tool", ok=True, latency_ms=10)
    m.record("tool", "cold_tool", ok=False, latency_ms=1)
    snap = m.snapshot()["tool"]
    assert snap["hot_tool"]["calls"] == 5
    assert snap["cold_tool"]["success_rate"] == 0.0
    hc = m.hot_cold(top=1)
    assert hc["hot"] == ["tool:hot_tool"]
