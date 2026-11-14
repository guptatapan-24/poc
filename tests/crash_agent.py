"""Run by test_running.py in a child process. `crash` mode dies inside the second tool, `resume` picks the run up.

Usage: crash_agent.py STATE_DIR LOG crash | STATE_DIR LOG resume RUN_ID
"""

import os
import sys
from pathlib import Path

from langchain_core.tools import tool

from adk import Agent
from adk.testing import ScriptedModel, call

state, log, mode = sys.argv[1], Path(sys.argv[2]), sys.argv[3]


def note(line: str) -> None:
    with log.open("a") as f:
        f.write(line + "\n")


@tool
def first() -> str:
    """The first step."""
    note("first")
    return "first done"


@tool
def second() -> str:
    """The second step. Kills the process the first time."""
    note("second")
    if mode == "crash":
        os._exit(137)  # no cleanup, no goodbye: as a killed container
    return "second done"


def model_saw(messages):
    note("model:" + ",".join(m.type for m in messages))
    return call("second")


agent = Agent(name="crasher", prompt="You test.", tools=[first, second], state_dir=state,
              model=ScriptedModel(script=[call("first"), model_saw, "finished"]))
if mode == "crash":
    agent.run("go")
    note("unreachable")
else:
    run = agent.resume(sys.argv[4])
    note(f"status:{run.status}:{run.output}:{run.turns}")
