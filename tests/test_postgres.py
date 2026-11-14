"""Set ADK_TEST_POSTGRES_URL to run this against a throwaway database. It runs in a child process because
psycopg's async mode cannot use the default event loop on Windows."""

import os
import subprocess
import sys

import pytest

URL = os.environ.get("ADK_TEST_POSTGRES_URL")

SCRIPT = """
import asyncio, sys
from adk import Agent
from adk.testing import ScriptedModel, call
from langchain_core.tools import tool

@tool
def add(a: int, b: int) -> int:
    '''Add.'''
    return a + b

async def main():
    model = ScriptedModel(script=[call("add", a=1, b=2), "first", "second"])
    agent = Agent(name="pg", prompt="p", tools=[add], model=model, state_dir=sys.argv[1], checkpoint=sys.argv[2])
    one = await agent.arun("go")
    two = await agent.arun("more", thread_id=one.thread_id)
    print(one.output, two.output, sum(m.type == "human" for m in model.prompts[-1]))

asyncio.run(main(), loop_factory=asyncio.SelectorEventLoop)
"""


@pytest.mark.skipif(not URL, reason="ADK_TEST_POSTGRES_URL is not set")
def test_postgres_checkpoint_keeps_the_thread(tmp_path):
    result = subprocess.run([sys.executable, "-c", SCRIPT, str(tmp_path), URL], capture_output=True, text=True, timeout=85)
    assert result.returncode == 0, result.stderr[-2000:]
    assert result.stdout.split() == ["first", "second", "2"]
