"""`workspace`: a real folder as the agent's files, with no way out of it."""

import os
import subprocess
import sys

import pytest
from langchain_core.messages import ToolMessage

from adk import ConfigError
from adk import workspace as ws
from adk.testing import ScriptedModel, call
from adk.workspace import PathRefused, WorkspaceBackend


def _results(model):
    return {m.tool_call_id: str(m.content) for m in model.prompts[-1] if isinstance(m, ToolMessage)}


@pytest.fixture
def tree(tmp_path):
    root = tmp_path / "work"
    (root / "src").mkdir(parents=True)
    (root / "src" / "app.py").write_text("print('hi')\n")
    (root / ".git").mkdir()
    (root / ".git" / "config").write_text("[core]\n")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("TOP-SECRET-OUTSIDE")
    return root, outside


def _symlink(link, target, *, directory=False):
    try:
        os.symlink(target, link, target_is_directory=directory)
    except (OSError, NotImplementedError):
        pytest.skip("this machine cannot make symlinks (Windows without developer mode)")


def _junction(link, target):
    res = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True, timeout=30)
    if res.returncode != 0:
        pytest.skip("could not make a junction")


# ---- the path rules -------------------------------------------------------------------------------------------
@pytest.mark.parametrize("bad", ["../x", "/a/../../x", "a/../../x", "~/x", "C:/Windows", "c:\\x", "//server/share",
                                 "a\x00b", "..\\x"])
def test_escapes_are_refused(tree, bad):
    root, _ = tree
    with pytest.raises(PathRefused):
        ws.check(root, bad)


def test_virtual_and_relative_paths_land_inside(tree):
    root, _ = tree
    assert ws.check(root, "/src/app.py") == root / "src" / "app.py"
    assert ws.check(root, "src\\app.py") == root / "src" / "app.py"
    assert ws.check(root, "/") == root
    assert ws.check(root, "/new/file.txt") == root / "new" / "file.txt"
    with pytest.raises(FileNotFoundError):
        ws.check(root, "/new/file.txt", must_exist=True)


def test_symlinked_file_and_folder_are_refused(tree):
    root, outside = tree
    _symlink(root / "leak.txt", outside / "secret.txt")
    _symlink(root / "dir", outside, directory=True)
    for path in ("/leak.txt", "/dir/secret.txt", "/dir"):
        with pytest.raises(PathRefused, match="not followed"):
            ws.check(root, path)
    with pytest.raises(PathRefused):
        ws.read_bytes(root, "leak.txt")
    with pytest.raises(PathRefused):
        ws.write_bytes(root, "dir/planted.txt", b"x")
    assert not (outside / "planted.txt").exists()
    names = {e["name"]: e["type"] for e in ws.list_dir(root, "/")}
    assert names["leak.txt"] == "link" and names["dir"] == "link"


@pytest.mark.skipif(sys.platform != "win32", reason="junctions are a Windows thing")
def test_a_junction_is_refused(tree):
    root, outside = tree
    _junction(root / "jn", outside)
    with pytest.raises(PathRefused, match="not followed"):
        ws.check(root, "/jn/secret.txt")
    backend = WorkspaceBackend(root)
    assert "TOP-SECRET" not in str(backend.read("/jn/secret.txt"))
    assert backend.write("/jn/planted.txt", "x").error
    assert not (outside / "planted.txt").exists()
    assert all("jn" not in e["path"] for e in backend.ls("/").entries)


def test_the_workspace_itself_must_be_a_real_folder(tmp_path, tree):
    root, outside = tree
    with pytest.raises(ConfigError, match="not found"):
        ws.resolve_root(tmp_path / "missing")
    with pytest.raises(ConfigError, match="not a folder"):
        ws.resolve_root(root / "src" / "app.py")
    if sys.platform == "win32":
        _junction(tmp_path / "rootlink", root)
    else:
        _symlink(tmp_path / "rootlink", root, directory=True)
    with pytest.raises(ConfigError, match="link"):
        ws.resolve_root(tmp_path / "rootlink")


def test_size_caps(tree):
    root, _ = tree
    (root / "big.bin").write_bytes(b"x" * 2000)
    with pytest.raises(PathRefused, match="too big"):
        ws.read_bytes(root, "big.bin", limit=1000)
    with pytest.raises(PathRefused, match="too big"):
        ws.write_bytes(root, "other.bin", b"y" * 2000, limit=1000)
    backend = WorkspaceBackend(root, max_file_bytes=1000)
    assert "too big" in backend.read("/big.bin").error
    assert "too big" in backend.write("/x.txt", "z" * 2000).error
    assert backend.download_files(["/big.bin"])[0].error


def test_protect_and_read_only(tree):
    root, _ = tree
    backend = WorkspaceBackend(root)
    assert "protected" in backend.write("/.git/hooks/pre-commit", "evil").error
    assert "protected" in backend.edit("/.git/config", "[core]", "[evil]").error
    assert backend.delete("/.git/config").error
    assert (root / ".git" / "config").read_text() == "[core]\n"
    assert backend.read("/.git/config").file_data  # reading is fine
    ro = WorkspaceBackend(root, read_only=True)
    assert "read-only" in ro.write("/src/new.py", "x").error
    assert "read-only" in ro.edit("/src/app.py", "hi", "ho").error
    assert ro.upload_files([("/src/up.py", b"x")])[0].error
    assert not (root / "src" / "new.py").exists()
    globbed = WorkspaceBackend(root, protect=["*.lock"])
    assert "protected" in globbed.write("/poetry.lock", "x").error


def test_listings_leave_links_out(tree):
    root, outside = tree
    _symlink(root / "leak.txt", outside / "secret.txt")
    backend = WorkspaceBackend(root)
    assert "/leak.txt" not in [e["path"] for e in backend.ls("/").entries]
    assert all("leak" not in m["path"] for m in backend.glob("**/*.txt").matches or [])
    found = backend.grep("TOP-SECRET", "/").matches or []
    assert found == []


# ---- through an agent ---------------------------------------------------------------------------------------------
def test_unset_means_files_stay_in_state(make_agent, tmp_path):
    model = ScriptedModel(script=[call("write_file", "c1", file_path="/note.txt", content="in state"), "ok"])
    run = make_agent(model=model).run("go")
    assert run.status == "done" and not (tmp_path / "note.txt").exists()


def test_agent_works_on_the_folder(make_agent, tree):
    root, outside = tree
    model = ScriptedModel(script=[
        call("write_file", "c1", file_path="/src/new.py", content="x = 1\n"),
        call("read_file", "c2", file_path="/src/app.py"),
        call("read_file", "c3", file_path="/../outside/secret.txt"),
        call("write_file", "c4", file_path="/.git/hooks/post-checkout", content="evil"),
        call("ls", "c5", path="/"),
        "done"])
    run = make_agent(model=model, workspace="work").run("go")
    assert run.status == "done"
    results = _results(model)
    assert (root / "src" / "new.py").read_text() == "x = 1\n"
    assert "print('hi')" in results["c2"]
    assert "TOP-SECRET" not in results["c3"]
    assert "protected" in results["c4"] and not (root / ".git" / "hooks").exists()
    assert "/src" in results["c5"] and str(root) not in "".join(results.values())


def test_offloads_stay_out_of_the_folder(make_agent, tree):
    root, _ = tree
    from adk.compile import _backend
    from adk.sandbox.backend import workspace_backend

    agent = make_agent(workspace={"path": "work", "read_only": True})
    backend, note = workspace_backend(type("Ctx", (), {"spec": agent.spec})(), _backend(agent.spec, agent.base_dir)[0],
                                      agent.base_dir)
    assert note == ""
    assert backend.artifacts_root == ws.SCRATCH.rstrip("/")
    from deepagents.backends import StateBackend

    assert isinstance(backend.routes[ws.SCRATCH], StateBackend)
    assert isinstance(backend.default, WorkspaceBackend) and backend.default.read_only


def test_a_missing_workspace_is_a_config_error(make_agent):
    with pytest.raises(ConfigError, match="workspace folder not found"):
        make_agent(workspace="nope")


# ---- aliases of a protected name (case, trailing dots/spaces, 8.3, streams, devices) --------------------------------
WINDOWS = pytest.mark.skipif(sys.platform != "win32", reason="Windows name aliasing")


@WINDOWS
@pytest.mark.parametrize("alias", [".GIT/config", ".Git/hooks/pre-commit", ".git./config", ".git /x", ".git. ./x",
                                   ".GIT"])
def test_aliases_of_git_are_protected(tree, alias):
    root, _ = tree
    backend = WorkspaceBackend(root)
    assert ws.protected(alias, [".git"], root)
    assert ws.protected(alias, [], root)  # always, even when protect forgot it
    result = backend.write("/" + alias, "evil")
    assert result.error, alias
    assert (root / ".git" / "config").read_text() == "[core]\n"
    assert not (root / ".git" / "x").exists() and not (root / ".git" / "hooks").exists()


@WINDOWS
def test_an_8_3_short_name_of_git_is_protected(tree):
    root, _ = tree
    res = subprocess.run(["cmd", "/c", "dir", "/x", "/a", str(root)], capture_output=True, text=True, timeout=30)
    short = next((line.split()[-2] for line in res.stdout.splitlines()
                  if line.rstrip().endswith(" .git") and "~" in line), None)
    if not short:
        pytest.skip("8.3 names are off on this volume")
    backend = WorkspaceBackend(root)
    assert ws.protected(f"{short}/config", [".git"], root)
    assert backend.write(f"/{short}/config", "evil").error
    assert (root / ".git" / "config").read_text() == "[core]\n"


@WINDOWS
def test_protect_entries_are_case_insensitive_too(tree):
    root, _ = tree
    (root / "Secrets").mkdir()
    backend = WorkspaceBackend(root, protect=["secrets", "*.LOCK"])
    assert backend.write("/SECRETS/key.txt", "x").error and backend.write("/secrets./key.txt", "x").error
    assert backend.write("/poetry.lock", "x").error
    assert backend.write("/src/ok.py", "x = 1\n").error is None  # normal files still work


@pytest.mark.parametrize("bad", ["a.txt:evil", "src/a.py:$DATA", "CON", "nul.txt", "src/COM1", "LPT9.log", "aux ",
                                 ". .", "..."])
def test_streams_devices_and_dot_names_are_refused(tree, bad):
    root, _ = tree
    with pytest.raises(PathRefused):
        ws.check(root, bad)
    assert WorkspaceBackend(root).write("/" + bad, "x").error


def test_allow_git_lets_the_agent_write_git(tree):
    root, _ = tree
    backend = WorkspaceBackend(root, protect=[], allow_git=True)
    assert backend.write("/.git/info/exclude", "x\n").error is None
    assert WorkspaceBackend(root, protect=[]).write("/.git/info/exclude", "x\n").error


def test_ordinary_names_with_dots_and_case_still_work(tree):
    root, _ = tree
    backend = WorkspaceBackend(root)
    for path in ("/README.MD", "/src/.gitignore", "/docs/v1.2/notes.txt", "/.github/workflows/ci.yml", "/console.py"):
        assert backend.write(path, "ok").error is None, path
