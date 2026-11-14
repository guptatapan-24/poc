from datetime import datetime, timezone

import pytest

from adk.cron import Cron
from adk.errors import ConfigError
from adk.spec import AgentSpec, parse_duration


def test_only_name_and_prompt_are_required():
    spec = AgentSpec.build({"name": "a", "prompt": "p"})
    assert spec.auth.mode == "none" and spec.model == "mid" and spec.limits.max_steps == 200
    assert spec.telemetry.capture == "preview" and spec.permissions == []


def test_loads_toml_with_every_section(tmp_path):
    f = tmp_path / "agent.toml"
    f.write_text("""
name = "watcher"
prompt = "watch"
model = "mid"
skills = ["skills"]
knowledge = ["docs"]
permissions = ["file:read", "report:write"]
approvals = ["report:write"]
trigger = { every = "15m" }
limits = { max_steps = 300, max_seconds = 3600, max_spend_usd = 5, end_date = "2030-01-01T00:00:00" }
telemetry = { capture = "metadata" }
[[mcp]]
name = "files"
url = "http://localhost:1/mcp"
[[subagents]]
name = "helper"
description = "helps"
prompt = "help"
""")
    spec = AgentSpec.from_toml(f)
    assert spec.trigger.every == "15m" and spec.limits.max_steps == 300
    assert spec.limits.end_date.tzinfo is timezone.utc
    assert spec.mcp[0].name == "files" and spec.subagents[0].name == "helper"


def test_trigger_manual_shorthand_and_schema():
    assert AgentSpec(name="a", prompt="p", trigger="manual").trigger.every is None
    props = AgentSpec.json_schema()["properties"]
    assert {"name", "prompt", "model", "skills", "knowledge", "mcp", "permissions", "approvals", "trigger", "limits",
            "subagents", "telemetry"} <= set(props)


def _error(tmp_path, text):
    f = tmp_path / "agent.toml"
    f.write_text(text)
    with pytest.raises(ConfigError) as e:
        AgentSpec.from_toml(f)
    return str(e.value)


def test_errors_name_the_line_in_plain_words(tmp_path):
    msg = _error(tmp_path, 'name = "a"\nprompt = "p"\n[limits]\nmax_step = 1\n')
    assert "line 4" in msg and "`limits.max_step` is not a setting" in msg and "spelling" in msg

    msg = _error(tmp_path, 'name = "a"\nprompt = "p"\nlimits = { max_steps = 0 }\n')
    assert "line 3" in msg and "limits.max_steps" in msg and "greater than 0" in msg

    msg = _error(tmp_path, 'name = "a"\n')
    assert "`prompt` is required but missing" in msg and 'prompt = "..."' in msg

    msg = _error(tmp_path, 'name = "a"\nprompt = "p"\ntrigger = { every = "soon" }\n')
    assert "line 3" in msg and "bad duration" in msg and "'15m'" in msg

    msg = _error(tmp_path, 'name = "a\n')
    assert "not valid TOML" in msg

    msg = _error(tmp_path, 'name = "a"\nprompt = "p"\n[auth]\nmode = "magic"\n')
    assert "line 4" in msg and "auth.mode" in msg and "magic" in msg


def test_missing_file_says_what_to_do(tmp_path):
    with pytest.raises(ConfigError, match="adk new"):
        AgentSpec.from_toml(tmp_path / "nope.toml")


def test_python_errors_are_plain_too():
    with pytest.raises(ConfigError, match="`prompt` is required"):
        AgentSpec.build({"name": "a"})


@pytest.mark.parametrize("trigger", [
    {"cron": "* *"}, {"every": "soon"}, {"cron": "* * * * *", "every": "1m"}, {"webhook": True},
])
def test_bad_triggers_are_rejected(trigger):
    with pytest.raises(ConfigError):
        AgentSpec.build({"name": "a", "prompt": "p", "trigger": trigger})


def test_oidc_needs_its_fields():
    with pytest.raises(ConfigError, match="oidc needs"):
        AgentSpec.build({"name": "a", "prompt": "p", "auth": {"mode": "oidc", "issuer": "https://x"}})


def test_durations():
    assert parse_duration("15m") == 900 and parse_duration(2) == 2 and parse_duration("1h") == 3600
    with pytest.raises(ValueError):
        parse_duration("-1m")


def test_cron():
    c = Cron.parse("*/15 9-10 * * 1-5")
    assert c.matches(datetime(2026, 11, 2, 9, 30))  # a Monday
    assert not c.matches(datetime(2026, 11, 1, 9, 30))  # a Sunday
    assert not c.matches(datetime(2026, 11, 2, 9, 31))
    assert Cron.parse("0 0 * * 7").matches(datetime(2026, 11, 1))  # 7 is Sunday
    assert Cron.parse("5/20 * * * *").minute == {5, 25, 45}
    assert Cron.parse("0 0 1 * 1").matches(datetime(2026, 11, 2))  # both day fields: either one
    assert Cron.parse("0 12 * * *").next_after(datetime(2026, 1, 1, 12, 0)) == datetime(2026, 1, 2, 12, 0)
    with pytest.raises(ValueError):
        Cron.parse("61 * * * *")
    with pytest.raises(ValueError):
        Cron.parse("0 0 31 2 *").next_after(datetime(2026, 1, 1))
