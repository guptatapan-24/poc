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
