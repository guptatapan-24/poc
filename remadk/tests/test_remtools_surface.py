"""RemTools opt-in contract — toolkits are never wired by default.

RemTools lives in a sibling package; import is skipped if not installed.
"""

import importlib.util

import pytest

remtools = pytest.importorskip("remtools") if importlib.util.find_spec("remtools") else None


@pytest.mark.skipif(remtools is None, reason="remtools not installed")
def test_unknown_toolkit_rejected():
    from remadk import Agent

    with pytest.raises(ValueError):
        remtools.register_remtools(Agent("a", model=object()), allow=["does_not_exist"])


@pytest.mark.skipif(remtools is None, reason="remtools not installed")
def test_allowed_toolkit_attaches_tools(tmp_path):
    from remadk import Agent

    agent = Agent("a", model=object())
    remtools.register_remtools(agent, allow=["codeexec", "files"], sandbox=str(tmp_path))
    names = {t.name for t in agent.build_registry().all()}
    assert {"run_code", "run_shell", "read_file"} <= names
    assert "ssh_run" not in names  # opt-in: not requested -> not present
