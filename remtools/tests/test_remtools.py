"""RemTools toolkits — folder-bound exec, confined files, docker fallback, opt-in.

All offline: codeexec/files/docker_runner are stdlib-only; browser/ssh assert the
clean missing-extra error. No network, no Docker required.
"""

import importlib.util
from pathlib import Path

import pytest
from remadk.tools.base import ToolContext


def _has(mod: str) -> bool:
    return importlib.util.find_spec(mod) is not None

import remtools
from remtools._sandbox import SandboxFS
from remtools.codeexec import codeexec_tools
from remtools.docker_runner import DockerRunner, docker_runner_tools
from remtools.files import files_tools
from remtools.search import search_tools


def _by_name(tools):
    return {t.name: t for t in tools}


# --- search toolkit -----------------------------------------------------------


def test_grep_and_find_files(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("def hello():\n    return 42\n", encoding="utf-8")
    (tmp_path / "src" / "b.txt").write_text("nothing here\n", encoding="utf-8")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "junk.py").write_text("def hello(): pass\n", encoding="utf-8")
    tools = _by_name(search_tools(str(tmp_path)))

    hits = tools["grep"].invoke(ToolContext(), {"pattern": r"def hello"})
    assert hits.ok and "src/a.py:1:" in hits.content
    assert "node_modules" not in hits.content  # skipped dir

    py = tools["find_files"].invoke(ToolContext(), {"glob": "*.py"})
    assert "src/a.py" in py.content and "node_modules/junk.py" not in py.content

    none = tools["grep"].invoke(ToolContext(), {"pattern": "zzz-not-present"})
    assert none.ok and none.content == "(no matches)"


# --- SandboxFS confinement ----------------------------------------------------
def test_sandbox_blocks_escape(tmp_path):
    fs = SandboxFS(tmp_path / "box")
    inside = fs.resolve("sub/ok.txt")
    assert str(inside).startswith(str((tmp_path / "box").resolve()))
    with pytest.raises(ValueError):
        fs.resolve("../escape.txt")
    with pytest.raises(ValueError):
        fs.resolve("a/../../escape.txt")


# --- codeexec -----------------------------------------------------------------
def test_run_code_captures_stdout(tmp_path):
    tools = _by_name(codeexec_tools(str(tmp_path)))
    res = tools["run_code"].invoke(ToolContext(), {"code": "print('hello-rem')"})
    assert res.ok and "hello-rem" in res.content


def test_run_code_nonzero_is_no_fail(tmp_path):
    tools = _by_name(codeexec_tools(str(tmp_path)))
    res = tools["run_code"].invoke(ToolContext(), {"code": "import sys; sys.exit(3)"})
    assert res.ok is False
    assert res.meta["exit_code"] == 3  # structured, not an exception


def test_run_shell_runs_in_sandbox_cwd(tmp_path):
    (Path(tmp_path) / "marker.txt").write_text("x")
    tools = _by_name(codeexec_tools(str(tmp_path)))
    # python one-liner is portable across win/posix shells
    res = tools["run_shell"].invoke(
        ToolContext(), {"command": "python -c \"import os;print(os.path.exists('marker.txt'))\""}
    )
    assert "True" in res.content


# --- files (confined) ---------------------------------------------------------
def test_files_roundtrip_and_escape(tmp_path):
    tools = _by_name(files_tools(str(tmp_path)))
    w = tools["write_file"].invoke(ToolContext(), {"path": "d/a.txt", "content": "hi"})
    assert w.ok
    r = tools["read_file"].invoke(ToolContext(), {"path": "d/a.txt"})
    assert r.content == "hi"
    ls = tools["list_dir"].invoke(ToolContext(), {"path": "d"})
    assert "a.txt" in ls.content
    # escape attempt -> error observation, never a crash
    bad = tools["write_file"].invoke(ToolContext(), {"path": "../evil.txt", "content": "x"})
    assert bad.ok is False and "escapes sandbox" in bad.content
    assert not (Path(tmp_path).parent / "evil.txt").exists()


# --- docker_runner fallback ---------------------------------------------------
def test_docker_runner_falls_back_without_docker(tmp_path, monkeypatch):
    monkeypatch.setattr("remtools.docker_runner.docker_available", lambda: False)
    runner = DockerRunner(str(tmp_path))
    assert runner.available() is False
    r = runner.run("print('via-fallback')")
    assert r.ok and "via-fallback" in r.stdout
    assert r.engine == "codeexec-fallback"


def test_docker_runner_tool_works(tmp_path, monkeypatch):
    monkeypatch.setattr("remtools.docker_runner.docker_available", lambda: False)
    tools = _by_name(docker_runner_tools(str(tmp_path)))
    res = tools["run_in_container"].invoke(ToolContext(), {"code": "print(2+2)"})
    assert "4" in res.content
    assert res.meta["engine"] == "codeexec-fallback"


# --- opt-in registration ------------------------------------------------------
class _FakeAgent:
    def __init__(self):
        self.name = "worker"
        self.tools = []

    def add_tools(self, tools):
        self.tools.extend(tools)
        return self


def test_register_attaches_only_allowed(tmp_path):
    agent = _FakeAgent()
    remtools.register_remtools(agent, allow=["codeexec", "files"], sandbox=str(tmp_path))
    names = {t.name for t in agent.tools}
    assert {"run_code", "run_shell", "read_file", "write_file", "list_dir"} <= names
    assert "ssh_run" not in names  # ssh off unless allowed
    assert "run_in_container" not in names


def test_unknown_toolkit_rejected(tmp_path):
    with pytest.raises(ValueError):
        remtools.register_remtools(_FakeAgent(), allow=["nope"], sandbox=str(tmp_path))


def test_available_toolkits():
    assert set(remtools.available_toolkits()) == {
        "codeexec", "docker_runner", "files", "search", "browser", "ssh"
    }


@pytest.mark.skipif(_has("paramiko"), reason="paramiko installed")
def test_ssh_requires_extra(tmp_path):
    with pytest.raises(ImportError):
        remtools.register_remtools(_FakeAgent(), allow=["ssh"], sandbox=str(tmp_path))


@pytest.mark.skipif(_has("playwright"), reason="playwright installed")
def test_browser_requires_extra(tmp_path):
    with pytest.raises(ImportError):
        remtools.register_remtools(_FakeAgent(), allow=["browser"], sandbox=str(tmp_path))
