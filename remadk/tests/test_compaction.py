from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from remadk import HistoryCompactor
from remadk.compaction import SUMMARY_TAG
from remadk.memory import ShortTermMemory


def _convo(n=6, size=60):
    return [SystemMessage(content="system rules")] + [
        HumanMessage(content="u" * size) if i % 2 == 0 else AIMessage(content="a" * size)
        for i in range(n)
    ]


def test_noop_under_threshold():
    hc = HistoryCompactor(trigger_tokens=10_000)
    msgs = _convo()
    assert hc.compact(msgs) is msgs


def test_compacts_old_keeps_recent_and_system():
    hc = HistoryCompactor(trigger_tokens=5, keep_recent=2)
    msgs = _convo(n=6)
    out = hc.compact(msgs)
    assert out[0].content == "system rules"                # system preserved
    assert any(
        isinstance(m, SystemMessage) and SUMMARY_TAG in m.content for m in out
    )                                                       # summary inserted
    assert out[-1].content == msgs[-1].content             # most recent verbatim
    assert len(out) < len(msgs)


def test_model_summariser_path(fm):
    hc = HistoryCompactor(model=fm(AIMessage(content="DISTILLED STATE")), trigger_tokens=5, keep_recent=1)
    out = hc.compact(_convo(n=6))
    summary = next(m for m in out if isinstance(m, SystemMessage) and SUMMARY_TAG in m.content)
    assert "DISTILLED STATE" in summary.content


def test_plugs_into_short_term_memory():
    hc = HistoryCompactor(trigger_tokens=5, keep_recent=2)
    st = ShortTermMemory(max_tokens=5, compactor=hc.as_compactor())
    out = st.manage(_convo(n=8))
    assert any(SUMMARY_TAG in getattr(m, "content", "") for m in out)
