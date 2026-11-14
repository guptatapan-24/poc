"""`adk new`, `adk run`, `adk serve`, and the few verbs a paused run needs. No Python required of the user."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from .agent import Agent
from .context import RunRecord
from .errors import AuthError, ConfigError
from .runner import Conflict
from .spec import AgentSpec

STARTER = '''# Only name and prompt are required. Everything below them is optional, with safe defaults.
name = "{name}"
prompt = "You are a helpful assistant."

# model = "mid"                  # high, mid, low, or an id like "openai:some-model". Env: ANTHROPIC_API_KEY or OPENAI_API_KEY
# permissions = ["report:write"] # what this agent may ever do
# approvals = ["report:write"]   # what needs a person's yes first
# skills = ["skills"]            # a folder of skill folders with SKILL.md
# knowledge = ["docs"]           # a folder mounted read-only

# [limits]                       # defaults: 200 steps, one hour of work
# max_steps = 200
# max_seconds = 3600
# max_spend_usd = 5              # needs a price for the model, see [pricing] in docs/spec.md

# [trigger]                      # default: runs when you start it
# every = "15m"                  # or: cron = "0 9 * * 1-5"

# [auth]                         # default: none, which is refused when ADK_ENV=production
# mode = "token"
# secret_env = "ADK_RUN_TOKEN_SECRET"

# [[mcp]]
# name = "files"
# url = "http://localhost:9000/mcp"
'''

EXIT_OK, EXIT_ERROR, EXIT_NEEDS_PERSON, EXIT_STOPPED = 0, 1, 3, 4


def _report(run: RunRecord, agent_file: str) -> int:
    if run.status == "done":
        print(run.output or "")
        return EXIT_OK
    if run.status == "waiting_approval":
        print(f"Run {run.id} needs your approval:", file=sys.stderr)
        for item in run.approvals:
            print(f"  {item.tool} {item.args_preview}", file=sys.stderr)
            print(f"  adk approve {agent_file} {run.id} {item.id}    (add --reject to say no)", file=sys.stderr)
        return EXIT_NEEDS_PERSON
    if run.status == "paused":
        print(f"Run {run.id} paused: {run.stop_reason}. To continue: adk resume {agent_file} {run.id}", file=sys.stderr)
        return EXIT_NEEDS_PERSON
    if run.status == "failed":
        print(run.stop_reason, file=sys.stderr)
        return EXIT_ERROR
    print(f"Run {run.id} {run.status}: {run.stop_reason}", file=sys.stderr)
    return EXIT_STOPPED


def _new(args: argparse.Namespace) -> int:
    path = Path(args.output)
    if path.exists():
        print(f"{path} already exists. Nothing was changed. Use -o to choose another file.", file=sys.stderr)
        return EXIT_ERROR
    AgentSpec.build({"name": args.name, "prompt": "p"}, source="that name")
    path.write_text(STARTER.format(name=args.name), encoding="utf-8")
    print(f"Wrote {path}. Set ANTHROPIC_API_KEY or OPENAI_API_KEY, then: adk run {path} \"hello\"")
    return EXIT_OK


def _run(args: argparse.Namespace) -> int:
    agent = Agent.from_file(args.file)
    text = " ".join(args.input) or (sys.stdin.read().strip() if not sys.stdin.isatty() else "") or agent.spec.trigger.input
    run = agent.run(text, user=args.token or os.environ.get("ADK_TOKEN"), thread_id=args.thread, continuous=args.continuous or None)
    return _report(run, args.file)


def _serve(args: argparse.Namespace) -> int:
    agent = Agent.from_file(args.file)
    agent.serve(host=args.host, port=args.port, log_level=args.log_level)
    return EXIT_OK


def _approve(args: argparse.Namespace) -> int:
    agent = Agent.from_file(args.file)
    return _report(agent.approve(args.run, args.approval, "reject" if args.reject else "approve", by=os.environ.get("USER") or os.environ.get("USERNAME"), note=args.note), args.file)


def _resume(args: argparse.Namespace) -> int:
    agent = Agent.from_file(args.file)
    return _report(agent.resume(args.run, user=args.token or os.environ.get("ADK_TOKEN")), args.file)


def _check(args: argparse.Namespace) -> int:
    spec = AgentSpec.from_toml(args.file)
    print(f"{args.file} is valid: agent {spec.name}, model {spec.model}, auth {spec.auth.mode}.")
    return EXIT_OK


def _schema(args: argparse.Namespace) -> int:
    print(json.dumps(AgentSpec.json_schema(), indent=2))
    return EXIT_OK


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="adk", description="Run an agent from one file.")
    commands = parser.add_subparsers(dest="command", required=True)

    p = commands.add_parser("new", help="write a starter agent.toml")
    p.add_argument("name")
    p.add_argument("-o", "--output", default="agent.toml")
    p.set_defaults(fn=_new)

    p = commands.add_parser("run", help="run the agent once and print its reply")
    p.add_argument("file")
    p.add_argument("input", nargs="*", help="the message; otherwise stdin, otherwise the trigger's input")
    p.add_argument("--thread", help="continue this conversation")
    p.add_argument("--token", help="bearer token of the person this runs for; or env ADK_TOKEN")
    p.add_argument("--continuous", action="store_true", help="keep taking turns until the goal is done or a limit")
    p.set_defaults(fn=_run)

    p = commands.add_parser("serve", help="serve the agent over HTTP, and run its schedule")
    p.add_argument("file")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8000)
    p.add_argument("--log-level", default="info")
    p.set_defaults(fn=_serve)

    p = commands.add_parser("approve", help="answer a paused run's approval")
    p.add_argument("file")
    p.add_argument("run")
    p.add_argument("approval")
    p.add_argument("--reject", action="store_true")
    p.add_argument("--note")
    p.set_defaults(fn=_approve)

    p = commands.add_parser("resume", help="continue a paused or crashed run from its checkpoint")
    p.add_argument("file")
    p.add_argument("run")
    p.add_argument("--token")
    p.set_defaults(fn=_resume)

    p = commands.add_parser("check", help="validate a spec without running anything")
    p.add_argument("file")
    p.set_defaults(fn=_check)

    p = commands.add_parser("schema", help="print the spec's JSON Schema")
    p.set_defaults(fn=_schema)

    args = parser.parse_args(argv)
    try:
        return args.fn(args)
    except (ConfigError, Conflict) as e:  # plain words, no traceback
        print(str(e), file=sys.stderr)
        return EXIT_ERROR
    except AuthError as e:
        print(f"That token was not accepted: {e.reason}", file=sys.stderr)
        return EXIT_ERROR
    except KeyError as e:
        print(f"No such run: {e.args[0]}", file=sys.stderr)
        return EXIT_ERROR
    except KeyboardInterrupt:
        print("Stopped. Any unfinished run can continue with: adk resume <file> <run id>", file=sys.stderr)
        return EXIT_NEEDS_PERSON


if __name__ == "__main__":
    sys.exit(main())
