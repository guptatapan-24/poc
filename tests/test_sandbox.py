"""Sandboxed execution: the protocol, the Docker argv, the HTTP contract, and the wiring into an agent (offline)."""

import json
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest
from langchain_core.messages import ToolMessage

from adk import ConfigError
from adk.sandbox import (DockerConfig, DockerSandbox, ExecResult, HttpSandbox, Sandbox, SandboxError, SandboxRefused)
from adk.sandbox.backend import RemoteFiles, SandboxedWorkspace
from adk.testing import ScriptedModel, call
from adk.workspace import PathRefused


def _results(model):
    return {m.tool_call_id: str(m.content) for m in model.prompts[-1] if isinstance(m, ToolMessage)}


class FakeSandbox:
    """An in-memory sandbox: commands are answered from a table, files live in a dict."""

    network_switch = True

    def __init__(self, answers=None):
        self.answers = answers or {}
        self.files = {}
        self.commands = []
        self.network = False
        self.readonly = False
        self.closed = False
        self.ensured = []

    @property
    def id(self):
        return "fake-1"

    def ensure(self, *, readonly=None, network=None):
        self.ensured.append((readonly, network))
        if network is not None:
            self.network = network

    def exec(self, command, *, timeout=600, on_output=None):
        self.commands.append((command, timeout))
        code, out = self.answers.get(command, (0, f"ran: {command}\n"))
        if on_output:
            for line in out.splitlines(keepends=True):
                on_output(line)
        return ExecResult(code=code, output=out, seconds=0.01, timed_out=code == 124)

    def read_file(self, path):
        key = "/" + path.strip("/")
        if key not in self.files:
            raise FileNotFoundError(path)
        return self.files[key]

    def write_file(self, path, data):
        self.files["/" + path.strip("/")] = data

    def list_files(self, path=""):
        prefix = "/" + path.strip("/")
        prefix = "" if prefix == "/" else prefix
        names = {k[len(prefix) + 1:].split("/")[0] for k in self.files if k.startswith(prefix + "/")}
        return [{"name": n, "type": "file", "size": 1} for n in sorted(names)]

    def close(self):
        self.closed = True


EXEC_PERMS = ["sandbox:exec"]


# ---- protocol -------------------------------------------------------------------------------------------------------
def test_the_backends_have_the_protocol(tmp_path):
    assert isinstance(FakeSandbox(), Sandbox)
    assert isinstance(DockerSandbox("adk-t", tmp_path, DockerConfig(image="python:3.12-slim")), Sandbox)
    assert isinstance(HttpSandbox("http://127.0.0.1:1", "r1", "/ws", key="k" * 12), Sandbox)


# ---- docker: argv and lifecycle, no engine needed ---------------------------------------------------------------------
def _docker(tmp_path, **cfg):
    (tmp_path / "w").mkdir(exist_ok=True)
    return DockerSandbox("adk-test", tmp_path / "w", DockerConfig(image="python:3.12-slim", docker="docker", **cfg))


def test_docker_run_argv_is_locked_down(tmp_path):
    sb = _docker(tmp_path)
    (tmp_path / "w" / ".git").mkdir()
    argv = sb.run_argv(readonly=False, network=False)
    joined = " ".join(argv)
    for part in ("--init", "--cap-drop ALL", "--security-opt no-new-privileges", "--network none", "--memory 1g",
                 "--memory-swap 1g", "--cpus 1", "--pids-limit 256", "--label adk.sandbox=true", "--name adk-test",
                 "-w /workspace", "--entrypoint sleep", "python:3.12-slim infinity"):
        assert part in joined, part
    mounts = [argv[i + 1] for i, a in enumerate(argv) if a == "-v"]
    host = str(tmp_path / "w").replace("\\", "/")
    assert f"{host}:/workspace" in mounts
    assert f"{host}/.git:/workspace/.git:ro" in mounts  # protected paths are read-only inside
    assert "--privileged" not in argv and "-p" not in argv


def test_docker_read_only_network_volumes_and_env(tmp_path):
    sb = _docker(tmp_path, volumes={"deps": "/workspace/node_modules"}, env={"CI": "1"}, user="1000:1000",
                 memory="512m", cpus="0.5", pids=64)
    argv = sb.run_argv(readonly=True, network=True)
    mounts = [argv[i + 1] for i, a in enumerate(argv) if a == "-v"]
    assert any(m.endswith(":/workspace:ro") for m in mounts)
    assert "adk-test-deps:/workspace/node_modules:ro" in mounts
    joined = " ".join(argv)
    assert "--network bridge" in joined and "-e CI=1" in joined and "--user 1000:1000" in joined
    assert "--memory 512m" in joined and "--cpus 0.5" in joined and "--pids-limit 64" in joined


def test_docker_exec_argv_kills_inside_the_container(tmp_path):
    argv = _docker(tmp_path).exec_argv("pytest -q", timeout=90)
    assert argv[:5] == ["docker", "exec", "-w", "/workspace", "adk-test"]
    assert argv[5:9] == ["timeout", "-k", "5", "90"]
    assert argv[-1] == "pytest -q" and argv[-2] == "adk"  # the command is one argument, never parsed by a host shell


@pytest.mark.parametrize("bad", [{"image": "-v /:/host"}, {"image": "a b"}, {"image": "x", "memory": "lots"},
                                 {"image": "x", "cpus": "1; rm"}, {"image": "x", "volumes": {"v": "rel"}},
                                 {"image": "x", "env": {"A B": "1"}}, {"image": "x", "pids": 0}])
def test_docker_config_refuses_bad_values(bad):
    with pytest.raises(ValueError):
        DockerConfig(**bad)


def test_docker_name_is_checked(tmp_path):
    with pytest.raises(ValueError):
        DockerSandbox("--rm", tmp_path, DockerConfig(image="x"))


class FakeCli:
    """Answers `docker ...` calls by their first argument."""

    def __init__(self, others=(), image_present=True):
        self.calls = []
        self.others = list(others)
        self.image_present = image_present

    def __call__(self, *args, timeout=120):
        self.calls.append(args)
        out, code = "", 0
        if args[0] == "ps":
            out = "\n".join(self.others + ["adk-test"])
        elif args[0] == "image":
            code = 0 if self.image_present else 1
        elif args[0] == "inspect":
            out = "true"
        return subprocess.CompletedProcess(args, code, out, "")


def test_docker_ensure_replaces_only_its_own_container(tmp_path):
    sb = _docker(tmp_path)
    cli = sb._docker = FakeCli(others=["someone-else"], image_present=False)
    sb.ensure()
    kinds = [c[0] for c in cli.calls]
    assert ("rm", "-f", "adk-test") in cli.calls
    assert not any(c[0] == "rm" and "someone-else" in c for c in cli.calls)
    assert "pull" in kinds and "run" in kinds and "build" not in kinds
    assert sb.running
    sb.ensure()  # flags unchanged and alive: nothing new is started
    assert [c[0] for c in cli.calls].count("run") == 1
    sb.ensure(network=True)  # a changed flag restarts it with network
    assert [c[0] for c in cli.calls].count("run") == 2 and sb.network


def test_docker_refuses_above_the_cap(tmp_path):
    sb = _docker(tmp_path, max_containers=2)
    sb._docker = FakeCli(others=["a", "b"])
    with pytest.raises(SandboxRefused, match="cap is 2"):
        sb.ensure()


def test_docker_mount_points_are_made_on_the_host_and_links_refused(tmp_path):
    sb = _docker(tmp_path, volumes={"deps": "/workspace/node_modules"})
    sb.prepare_mount_points()
    assert (tmp_path / "w" / "node_modules").is_dir()
    (tmp_path / "w" / "node_modules").rmdir()
    (tmp_path / "w" / "node_modules").write_text("not a folder")
    with pytest.raises(SandboxError):
        sb.prepare_mount_points()


def test_docker_files_go_through_the_workspace_rules(tmp_path):
    sb = _docker(tmp_path)
    sb.write_file("/src/a.py", b"x = 1")
    assert sb.read_file("src/a.py") == b"x = 1"
    assert [e["name"] for e in sb.list_files("/")] == ["src"]
    with pytest.raises(PathRefused):
        sb.read_file("../outside")
    with pytest.raises(PathRefused, match="protected"):
        sb.write_file("/.git/config", b"evil")
    sb.readonly = True
    with pytest.raises(PathRefused, match="read-only"):
        sb.write_file("/src/b.py", b"y")


def test_no_container_cli_is_a_clear_error(tmp_path):
    sb = DockerSandbox("adk-test", tmp_path, DockerConfig(image="x", docker=str(tmp_path / "no-such-docker")))
    with pytest.raises(SandboxError, match="No container CLI"):
        sb.ensure()


# ---- http: the REST contract, against a fake service on a real socket -------------------------------------------------
class FakeService:
    def __init__(self):
        self.requests = []
        self.files = {"src/a.py": b"print(1)\n"}
        self.refuse = False
        self.lease = None
        self.killed = []

    def handler(self):
        svc = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def log_message(self, *a):
                pass

            def _body(self):
                n = int(self.headers.get("Content-Length") or 0)
                return self.rfile.read(n) if n else b""

            def _json(self, code, data):
                raw = json.dumps(data).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _handle(self):
                url = urlsplit(self.path)
                q = {k: v[0] for k, v in parse_qs(url.query).items()}
                body = self._body()
                svc.requests.append({"method": self.command, "path": url.path, "query": q, "body": body,
                                     "auth": self.headers.get("Authorization"), "act_as": self.headers.get("X-CS-Act-As")})
                base = "/api/v1/sandboxes/r1"
                if self.command == "PUT" and url.path == base:
                    if svc.refuse:
                        return self._json(429, {"detail": "limit reached"})
                    svc.lease = json.loads(body)
                    return self._json(200, {"ref": "r1", "status": "running", "created": True})
                if self.command == "POST" and url.path == base + "/exec":
                    item = json.loads(body)
                    self.send_response(200)
                    self.send_header("Content-Type", "application/x-ndjson")
                    self.end_headers()
                    for line in ({"type": "started", "tag": item["tag"]}, {"type": "output", "data": "line one\n"},
                                 {"type": "output", "data": "line two\n"}, {"type": "exit", "code": 3}):
                        self.wfile.write((json.dumps(line) + "\n").encode())
                        self.wfile.flush()
                    return None
                if self.command == "POST" and url.path == base + "/kill":
                    svc.killed.append(json.loads(body)["tag"])
                    return self._json(200, {"killed": True})
                if self.command == "POST" and url.path == base + "/touch":
                    return self._json(200, {"live": True})
                if self.command == "DELETE" and url.path == base:
                    self.send_response(204)
                    self.end_headers()
                    return None
                if url.path == base + "/files/list":
                    return self._json(200, {"path": q.get("path", ""), "truncated": False, "entries": [
                        {"name": "src", "type": "dir", "size": 0, "mtime": 0, "mode": 0},
                        {"name": "evil", "type": "symlink", "size": 0, "mtime": 0, "mode": 0, "target": "/etc"}]})
                if url.path == base + "/files/content" and self.command == "GET":
                    data = svc.files.get(q["path"])
                    if data is None:
                        return self._json(404, {"detail": "not found"})
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return None
                if url.path == base + "/files/content" and self.command == "PUT":
                    svc.files[q["path"]] = body
                    return self._json(200, {"path": q["path"], "bytes": len(body)})
                return self._json(404, {"detail": "no route"})

            do_GET = do_PUT = do_POST = do_DELETE = _handle

        return H


@pytest.fixture
def service():
    svc = FakeService()
    server = ThreadingHTTPServer(("127.0.0.1", 0), svc.handler())
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    svc.url = f"http://127.0.0.1:{server.server_address[1]}"
    yield svc
    server.shutdown()
    server.server_close()


KEY = "client-key-0123456789abcdef"


def test_http_lease_exec_files_and_stop(service):
    sb = HttpSandbox(service.url, "r1", "/workspaces/r1", key=KEY, act_as="person-7", image="img:1", idle_seconds=120)
    seen = []
    result = sb.exec("pytest -q", timeout=30, on_output=seen.append)
    assert result.code == 3 and result.output == "line one\nline two\n" and seen == ["line one\n", "line two\n"]
    put, ex = service.requests[0], service.requests[1]
    assert put["method"] == "PUT" and service.lease == {"workspace": "/workspaces/r1", "image": "img:1", "idle_seconds": 120}
    assert put["auth"] == f"Bearer {KEY}" and put["act_as"] == "person-7"
    sent = json.loads(ex["body"])
    assert sent["cwd"] == "/workspaces/r1" and sent["tag"].startswith("adk-")
    assert sent["command"].startswith("timeout -k 5 30 sh -c ") and sent["command"].endswith("'pytest -q'")
    assert sb.read_file("/src/a.py") == b"print(1)\n"
    sb.write_file("/src/b.py", b"x")
    assert service.files["src/b.py"] == b"x"
    assert sb.list_files("/") == [{"name": "src", "type": "dir", "size": 0}, {"name": "evil", "type": "link", "size": 0}]
    with pytest.raises(FileNotFoundError):
        sb.read_file("/nope.py")
    with pytest.raises(PathRefused):
        sb.read_file("/../etc/passwd")
    assert sb.touch() is True and sb.kill("adk-x") is True
    sb.close()
    assert service.requests[-1]["method"] == "DELETE" and sb.lease is None
    assert sum(r["method"] == "PUT" and r["path"].endswith("/r1") for r in service.requests) == 1  # one lease


def test_http_refusals_and_flags(service):
    service.refuse = True
    sb = HttpSandbox(service.url, "r1", "/workspaces/r1", key=KEY)
    with pytest.raises(SandboxRefused, match="429"):
        sb.ensure()
    with pytest.raises(SandboxRefused, match="network"):
        sb.ensure(network=True)
    ro = HttpSandbox(service.url, "r1", "/workspaces/r1", key=KEY, read_only=True)
    with pytest.raises(PathRefused, match="read-only"):
        ro.write_file("/a", b"x")
    assert KEY not in repr(sb)
    assert HttpSandbox.network_switch is False


@pytest.mark.parametrize("bad", [dict(base_url="ftp://x"), dict(ref="../x"), dict(workspace="rel"), dict(key="")])
def test_http_refuses_bad_settings(bad):
    args = {"base_url": "http://127.0.0.1:1", "ref": "r1", "workspace": "/w", "key": KEY, **bad}
    with pytest.raises(ValueError):
        HttpSandbox(args.pop("base_url"), args.pop("ref"), args.pop("workspace"), **args)


def test_http_key_is_masked(service):
    from adk.redaction import redact_text

    HttpSandbox(service.url, "r1", "/w", key=KEY)
    assert KEY not in redact_text(f"leaked {KEY}")


# ---- wiring into an agent -----------------------------------------------------------------------------------------------
def test_execute_runs_in_the_sandbox_with_events(make_agent, tmp_path, recorder, monkeypatch):
    monkeypatch.setenv("SOME_API_TOKEN", "tok-very-secret-value-123")
    (tmp_path / "work").mkdir()
    fake = FakeSandbox({"cat .env": (0, "SOME_API_TOKEN=tok-very-secret-value-123\n"), "false": (1, "failed\n")})
    model = ScriptedModel(script=[call("execute", "c1", command="cat .env"), call("execute", "c2", command="false",
                                                                                  timeout=5), "done"])
    agent = make_agent(model=model, sandbox=fake, workspace="work", permissions=EXEC_PERMS, sinks=[recorder])
    run = agent.run("go")
    assert run.status == "done"
    results = _results(model)
    assert "tok-very-secret" not in results["c1"]
    assert "exit code 1" in results["c2"].lower() or "exit code: 1" in results["c2"].lower()
    assert fake.commands == [("cat .env", 600), ("false", 5)]
    starts, ends = recorder.of("exec.start"), recorder.of("exec.end")
    assert len(starts) == 2 and starts[0]["data"]["command"] == "cat .env" and starts[0]["data"]["timeout_s"] == 600
    assert [e["data"]["exit_code"] for e in ends] == [0, 1] and all("duration_ms" in e["data"] for e in ends)
    outputs = recorder.of("exec.output")
    assert outputs and all("tok-very-secret" not in json.dumps(e) for e in [*outputs, *ends])
    assert "sandbox" in str(model.prompts[0][0].content).lower()  # the model is told where commands run
    assert isinstance(agent.authorizer.tools["execute"].requires, list)


def test_timeout_is_capped(make_agent, tmp_path):
    (tmp_path / "work").mkdir()
    fake = FakeSandbox()
    model = ScriptedModel(script=[call("execute", "c1", command="sleep 1", timeout=3000), "done"])
    make_agent(model=model, sandbox=fake, workspace="work", permissions=EXEC_PERMS,
               ).run("go")
    # deepagents refuses above its own 3600 s; ours caps at sandbox.max_timeout (1800 by default)
    assert fake.commands == [("sleep 1", 1800)]


def test_exec_needs_the_permission(make_agent, tmp_path):
    (tmp_path / "work").mkdir()
    fake = FakeSandbox()
    model = ScriptedModel(script=[call("execute", "c1", command="ls"), "done"])
    run = make_agent(model=model, sandbox=fake, workspace="work").run("go")
    assert run.status == "done" and fake.commands == []
    assert "Permission denied" in _results(model)["c1"]


def test_exec_can_wait_for_a_person(make_agent, tmp_path):
    (tmp_path / "work").mkdir()
    fake = FakeSandbox()
    model = ScriptedModel(script=[call("execute", "c1", command="make deploy"), "done"])
    agent = make_agent(model=model, sandbox=fake, workspace="work", permissions=EXEC_PERMS,
                       approvals=["sandbox:exec"])
    run = agent.run("go")
    assert run.status == "waiting_approval" and run.approvals[0].permissions == ["sandbox:exec"]
    assert fake.commands == []
    assert agent.approve(run.id, "c1").status == "done"
    assert fake.commands == [("make deploy", 600)]


def test_network_needs_net_allow_and_a_yes(make_agent, tmp_path):
    (tmp_path / "work").mkdir()
    fake = FakeSandbox()
    model = ScriptedModel(script=[call("sandbox_network", "c1", reason="pip install"), "done"])
    agent = make_agent(model=model, sandbox=fake, workspace="work", permissions=[*EXEC_PERMS, "net:allow"])
    run = agent.run("go")
    assert run.status == "waiting_approval" and fake.network is False
    run = agent.approve(run.id, "c1")
    assert run.status == "done" and fake.network is True


def test_network_without_net_allow_is_refused_before_anyone_is_asked(make_agent, tmp_path):
    (tmp_path / "work").mkdir()
    fake = FakeSandbox()
    model = ScriptedModel(script=[call("sandbox_network", "c1", reason="x"), "done"])
    run = make_agent(model=model, sandbox=fake, workspace="work", permissions=EXEC_PERMS).run("go")
    assert run.status == "done" and fake.network is False
    assert "Permission denied" in _results(model)["c1"]


def test_no_network_tool_when_the_backend_decides(make_agent, tmp_path, service):
    sb = HttpSandbox(service.url, "r1", "/workspaces/r1", key=KEY)
    agent = make_agent(sandbox=sb, permissions=EXEC_PERMS)
    assert agent.sandbox_tools == [] and "sandbox_network" not in agent.authorizer.tools


def test_remote_files_use_the_sandbox_file_calls(make_agent):
    fake = FakeSandbox()
    fake.files["/src/a.py"] = b"print('remote')\n"
    model = ScriptedModel(script=[call("read_file", "c1", file_path="/src/a.py"),
                                  call("write_file", "c2", file_path="/src/b.py", content="b = 2\n"),
                                  call("edit_file", "c3", file_path="/src/b.py", old_string="2", new_string="3"),
                                  call("ls", "c4", path="/src"),
                                  call("write_file", "c5", file_path="/.git/config", content="evil"), "done"])
    run = make_agent(model=model, sandbox=fake, permissions=EXEC_PERMS).run("go")
    assert run.status == "done"
    results = _results(model)
    assert "remote" in results["c1"] and fake.files["/src/b.py"] == b"b = 3\n"
    assert "a.py" in results["c4"] and "protected" in results["c5"] and "/.git/config" not in fake.files


def test_backend_choice(tmp_path):
    from adk.compile import _backend
    from adk.sandbox.backend import workspace_backend
    from adk.spec import AgentSpec

    (tmp_path / "w").mkdir()
    spec = AgentSpec.build({"name": "a", "prompt": "p", "workspace": "w"})
    spec._sandbox = FakeSandbox()
    ctx = type("Ctx", (), {"spec": spec, "telemetry": None, "capture": "preview"})()
    backend, note = workspace_backend(ctx, _backend(spec, tmp_path)[0], tmp_path)
    assert isinstance(backend.default, SandboxedWorkspace) and "sandbox" in note and "no network" in note
    spec2 = AgentSpec.build({"name": "a", "prompt": "p"})
    spec2._sandbox = FakeSandbox()
    backend2, _ = workspace_backend(type("Ctx", (), {"spec": spec2})(), _backend(spec2, tmp_path)[0], tmp_path)
    assert isinstance(backend2.default, RemoteFiles)
    spec3 = AgentSpec.build({"name": "a", "prompt": "p"})
    plain = _backend(spec3, tmp_path)[0]
    assert workspace_backend(type("Ctx", (), {"spec": spec3})(), plain, tmp_path) == (plain, "")


def test_close_stops_the_sandbox(make_agent):
    fake = FakeSandbox()
    make_agent(sandbox=fake).close()
    assert fake.closed


# ---- the spec ---------------------------------------------------------------------------------------------------------
def test_spec_docker_needs_an_image_and_a_workspace(tmp_path):
    from adk import Agent, AgentSpec

    with pytest.raises(ConfigError, match="image"):
        AgentSpec.build({"name": "a", "prompt": "p", "sandbox": {"backend": "docker"}})
    with pytest.raises(ConfigError, match="workspace"):
        Agent({"name": "a", "prompt": "p", "sandbox": {"backend": "docker", "image": "python:3.12-slim"}},
              state_dir=tmp_path / "s", base_dir=tmp_path)


def test_spec_docker_builds_the_sandbox(tmp_path):
    from adk import Agent

    (tmp_path / "w").mkdir()
    agent = Agent({"name": "coder", "prompt": "p", "workspace": {"path": "w", "protect": [".git", "secrets"]},
                   "sandbox": {"backend": "docker", "image": "python:3.12-slim", "memory": "512m", "network": False}},
                  state_dir=tmp_path / "s", base_dir=tmp_path)
    sb = agent.sandbox
    assert isinstance(sb, DockerSandbox) and sb.name == "adk-coder" and sb.cfg.memory == "512m"
    assert sb.cfg.protect == [".git", "secrets"] and sb.workspace == tmp_path / "w"
    assert agent.spec.bound_sandbox() is sb and "sandbox_network" in agent.authorizer.tools
    assert agent.authorizer.tools["execute"].requires == ["sandbox:exec"]


def test_spec_http(tmp_path, monkeypatch):
    from adk import Agent, AgentSpec

    base = {"name": "a", "prompt": "p"}
    for bad, match in (({"backend": "http", "key_env": "K", "remote_workspace": "/w"}, "url"),
                       ({"backend": "http", "url": "http://x", "remote_workspace": "/w"}, "key_env"),
                       ({"backend": "http", "url": "http://x", "key_env": "K"}, "remote_workspace"),
                       ({"backend": "docker", "image": "i", "timeout": 100, "max_timeout": 10}, "max_timeout")):
        with pytest.raises(ConfigError, match=match):
            AgentSpec.build({**base, "sandbox": bad})
    spec = {**base, "sandbox": {"backend": "http", "url": "http://127.0.0.1:1", "key_env": "ADK_TEST_SANDBOX_KEY",
                                "remote_workspace": "/workspaces/a", "act_as_env": "ADK_TEST_ACT_AS"}}
    monkeypatch.delenv("ADK_TEST_SANDBOX_KEY", raising=False)
    with pytest.raises(ConfigError, match="ADK_TEST_SANDBOX_KEY"):
        Agent(spec, state_dir=tmp_path / "s", base_dir=tmp_path)
    monkeypatch.setenv("ADK_TEST_SANDBOX_KEY", KEY)
    monkeypatch.setenv("ADK_TEST_ACT_AS", "person-1")
    agent = Agent(spec, state_dir=tmp_path / "s", base_dir=tmp_path)
    assert isinstance(agent.sandbox, HttpSandbox) and agent.sandbox.ref == "adk-a"
    assert agent.sandbox._headers["X-CS-Act-As"] == "person-1"


def test_a_non_sandbox_object_is_refused(make_agent):
    with pytest.raises(ConfigError, match="Sandbox"):
        make_agent(sandbox=object())


def test_spec_without_workspace_or_sandbox_is_unchanged():
    from adk import AgentSpec

    spec = AgentSpec.build({"name": "a", "prompt": "p"})
    assert spec.workspace is None and spec.sandbox is None and spec.bound_sandbox() is None
    assert AgentSpec.build({"name": "a", "prompt": "p", "workspace": "dir"}).workspace.path == "dir"


def test_docs_cover_the_workspace_and_sandbox_settings():
    from pathlib import Path

    from adk import spec as s

    docs = Path(__file__).parent.parent / "docs"
    text = (docs / "spec.md").read_text(encoding="utf-8")
    for model in (s.WorkspaceSpec, s.SandboxSpec):
        for field in model.model_fields:
            assert f"`{field}`" in text, f"{model.__name__}.{field} is not documented in docs/spec.md"
    assert (docs / "sandbox.md").is_file() and (docs / "workspace.md").is_file()


def test_a_read_only_sandbox_makes_the_file_tools_read_only(make_agent, tmp_path):
    (tmp_path / "work").mkdir()
    fake = FakeSandbox()
    fake.readonly = True
    model = ScriptedModel(script=[call("write_file", "c1", file_path="/a.txt", content="x"), "done"])
    run = make_agent(model=model, sandbox=fake, workspace="work", permissions=EXEC_PERMS).run("go")
    assert run.status == "done" and "read-only" in _results(model)["c1"]
    assert not (tmp_path / "work" / "a.txt").exists()
    assert "read-only" in str(model.prompts[0][0].content)


@pytest.mark.skipif(__import__("sys").platform != "win32", reason="Windows name aliasing")
def test_docker_protects_git_by_its_real_name_and_its_aliases(tmp_path):
    sb = _docker(tmp_path, protect=[])
    (tmp_path / "w" / ".GIT").mkdir()
    mounts = [m for host, m in sb.protected_mounts()]
    assert mounts == ["/workspace/.GIT"]  # the name on disk, and .git even with an empty protect list
    for alias in (".git/config", ".GIT/config", ".git./config", ".git /config"):
        with pytest.raises(PathRefused):
            sb.write_file(alias, b"evil")
    with pytest.raises(PathRefused):
        sb.write_file("a.txt:evil", b"x")
