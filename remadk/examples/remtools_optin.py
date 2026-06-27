"""RemTools opt-in demo — sandboxed code execution + confined files.

Shows the opt-in contract: an Agent gets *only* the toolkits you allow, bound to a
sandbox directory. No LLM needed — we invoke the registered tools directly to keep
the demo deterministic and offline. Requires the sibling ``remtools`` package::

    cd remtools && uv pip install -e .       # or: uv run --extra dev python ../remadk/examples/remtools_optin.py
    uv run python examples/remtools_optin.py
"""

import tempfile
from pathlib import Path

from remadk import Agent
from remadk.tools.base import ToolContext

try:
    from remtools import register_remtools
except ImportError:
    raise SystemExit(
        "This demo needs the optional 'remtools' package. "
        "Install it: cd remtools && uv pip install -e ."
    )


def main() -> None:
    sandbox = Path(tempfile.mkdtemp(prefix="remtools-demo-"))
    agent = Agent("builder", model=object())  # model unused — we call tools directly

    # Opt in to exactly two toolkits, confined to the sandbox dir.
    register_remtools(agent, allow=["codeexec", "files"], sandbox=str(sandbox))
    tools = {t.name: t for t in agent.build_registry().all()}
    print("Allowed tools:", sorted(n for n in tools if n in {"run_code", "run_shell", "read_file", "write_file", "list_dir"}))

    ctx = ToolContext()

    # 1) write a file inside the sandbox
    print(tools["write_file"].invoke(ctx, {"path": "hello.py", "content": "print('hi from sandbox')"}).content)

    # 2) run it, folder-bound
    print(tools["run_code"].invoke(ctx, {"code": "exec(open('hello.py').read())"}).content)

    # 3) escape attempt is refused (never touches the real fs)
    escaped = tools["write_file"].invoke(ctx, {"path": "../escape.txt", "content": "nope"})
    print("escape attempt ->", escaped.content)

    print("\nsandbox:", sandbox)


if __name__ == "__main__":
    main()
