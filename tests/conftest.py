import os

import pytest

from adk import Agent
from adk.testing import ScriptedModel

for key in ("ADK_ENV", "ADK_MODEL", "ADK_MODEL_MID", "ADK_CHECKPOINT"):
    os.environ.pop(key, None)


@pytest.fixture
def make_agent(tmp_path):
    """An agent with a scripted model and its state under tmp_path. The script drives the real deepagents graph."""

    def build(script=("done",), *, tools=(), name="tester", prompt="You test.", **kwargs):
        model = kwargs.pop("model", None) or ScriptedModel(script=list(script))
        kwargs.setdefault("limits", {"retry_backoff_seconds": 0})
        return Agent(name=name, prompt=prompt, tools=tools, model=model, state_dir=tmp_path / "state", base_dir=tmp_path, **kwargs)

    return build


class Recorder:
    def __init__(self):
        self.events = []

    def emit(self, event):
        self.events.append(event)

    def of(self, kind):
        return [e for e in self.events if e["type"] == kind]


@pytest.fixture
def recorder():
    return Recorder()
