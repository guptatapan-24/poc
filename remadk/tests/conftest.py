"""Shared test helpers — scripted fake models, no network/keys."""

from __future__ import annotations

from typing import Any, Dict, List

import pytest
from langchain_core.messages import AIMessage

from remadk.models.factory import make_fake_chat_model


def tool_call(name: str, args: Dict[str, Any], call_id: str = "c") -> AIMessage:
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": call_id}])


def fake_model(*turns: Any):
    return make_fake_chat_model(list(turns))


@pytest.fixture
def fm():
    return fake_model


@pytest.fixture
def tc():
    return tool_call
