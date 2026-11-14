"""Continuous runs: the turn limit and the idle back-off (trigger.idle_backoff, limits.max_turns)."""

import time

import pytest

from adk.errors import ConfigError
from adk.spec import AgentSpec
from adk.testing import ScriptedModel


def test_max_turns_stops_a_continuous_run(make_agent):
    # Expect: a continuous run that never calls goal_done stops after exactly max_turns turns, reason limit_turns.
    model = ScriptedModel(script=[f"turn {i}" for i in range(50)])
    run = make_agent(model=model, limits={"max_turns": 2, "retry_backoff_seconds": 0}).run("go", continuous=True)
    assert run.status == "stopped" and run.stop_reason == "limit_turns" and run.turns == 2


def test_idle_backoff_waits_between_turns_and_nothing_new_is_no_failure(make_agent, recorder):
    # Expect: with an idle back-off, turns that repeat themselves are idle waits (doubling), never failures that pause.
    model = ScriptedModel(script=["same"] * 50)
    agent = make_agent(model=model, sinks=[recorder], trigger={"continuous": True, "idle_backoff": 0.05, "idle_backoff_max": 0.2},
                       limits={"max_turns": 4, "retry_backoff_seconds": 0})
    started = time.time()
    run = agent.run("go", continuous=True)
    assert run.status == "stopped" and run.stop_reason == "limit_turns" and run.failures == 0
    waits = [e["data"]["seconds"] for e in recorder.of("idle")]
    assert waits == [0.05, 0.1, 0.2]  # the first wait, then doubled to the cap
    assert time.time() - started >= 0.3


def test_backoff_restarts_after_a_turn_that_found_something(make_agent):
    # Expect: the wait goes back to idle_backoff after a turn with progress, and doubles only up to idle_backoff_max.
    agent = make_agent(trigger={"continuous": True, "idle_backoff": "1s", "idle_backoff_max": "3s"})
    nxt = agent.runner.backoff_seconds
    assert nxt(None, False) == 1 and nxt(1, False) == 2 and nxt(2, False) == 3 and nxt(3, False) == 3
    assert nxt(3, True) == 1


def test_idle_backoff_max_needs_a_start_and_is_not_shorter():
    # Expect: the spec refuses idle_backoff_max without idle_backoff, or shorter than it.
    with pytest.raises(ConfigError):
        AgentSpec.build({"name": "a", "prompt": "p", "trigger": {"idle_backoff_max": "1m"}})
    with pytest.raises(ConfigError):
        AgentSpec.build({"name": "a", "prompt": "p", "trigger": {"idle_backoff": "5m", "idle_backoff_max": "1m"}})
