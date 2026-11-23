"""One real container, only when a container engine answers and the image is already on the machine (never pulled,
never built). Image: ADK_TEST_DOCKER_IMAGE, default alpine:3.20. Small caps; removed at the end."""

import os
import subprocess
import uuid

import pytest

from adk.sandbox import DockerConfig, DockerSandbox
from adk.sandbox.docker import docker_binary

pytestmark = pytest.mark.docker
IMAGE = os.environ.get("ADK_TEST_DOCKER_IMAGE", "alpine:3.20")


def _engine_with_image() -> bool:
    docker = docker_binary()
    try:
        if subprocess.run([docker, "version", "--format", "{{.Server.Version}}"], capture_output=True, timeout=20).returncode:
            return False
        return subprocess.run([docker, "image", "inspect", IMAGE], capture_output=True, timeout=20).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


@pytest.mark.timeout(180)
@pytest.mark.skipif(not _engine_with_image(), reason=f"no container engine, or {IMAGE} is not pulled")
def test_a_real_locked_down_container(tmp_path):
    root = tmp_path / "w"
    (root / ".git").mkdir(parents=True)
    (root / "hello.txt").write_text("hello from the host\n")
    sb = DockerSandbox(f"adk-pytest-{uuid.uuid4().hex[:8]}", root,
                       DockerConfig(image=IMAGE, memory="512m", cpus="1", pids=64, pull=False))
    try:
        res = sb.exec("cat hello.txt && echo home=$HOME && pwd", timeout=60)
        assert res.code == 0, res.output
        assert "hello from the host" in res.output and "home=/tmp" in res.output and "/workspace" in res.output

        assert sb.exec("echo made-inside > out.txt", timeout=60).code == 0
        assert (root / "out.txt").read_text().strip() == "made-inside"  # the workspace is a bind mount

        assert sb.exec("touch .git/planted", timeout=60).code != 0  # protected: read-only inside
        assert not (root / ".git" / "planted").exists()

        net = sb.exec("wget -q -T 3 -O /dev/null http://1.1.1.1 && echo HAS_NET || echo NO_NET", timeout=60)
        assert "NO_NET" in net.output  # --network none

        slow = sb.exec("sleep 30", timeout=2)
        assert slow.timed_out and slow.seconds < 25

        caps = sb.exec("grep CapEff /proc/self/status", timeout=60)
        assert caps.output.split()[-1].strip("0") == ""  # every capability dropped
    finally:
        sb.close()
    gone = subprocess.run([sb.cfg.docker, "ps", "-a", "--filter", f"name={sb.name}", "--format", "{{.Names}}"],
                          capture_output=True, text=True, timeout=30)
    assert sb.name not in gone.stdout
