"""`AgentSpec`: the one place an agent is declared. Only `name` and `prompt` are required."""

from __future__ import annotations

import re
import tomllib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, ValidationError, field_validator, model_validator

from .cron import Cron
from .errors import ConfigError

_DURATION = re.compile(r"^(\d+(?:\.\d+)?)(s|m|h|d)$")
_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400}


def parse_duration(text: str | float) -> float:
    """'15m' -> 900.0. A bare number is seconds."""
    if isinstance(text, (int, float)):
        seconds = float(text)
    else:
        m = _DURATION.match(text.strip())
        if not m:
            raise ValueError(f"bad duration {text!r}: use a number with s, m, h or d, like '15m'")
        seconds = float(m.group(1)) * _UNITS[m.group(2)]
    if seconds <= 0:
        raise ValueError("duration must be positive")
    return seconds


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")  # a typo in agent.toml is an error, never a silently ignored limit


class Limits(_Model):
    max_steps: int | None = Field(200, gt=0, description="Model calls, sub-agents included.")
    max_seconds: float | None = Field(3600, gt=0, description="Active seconds; idle time between turns is not counted.")
    max_spend_usd: float | None = Field(None, gt=0, description="Fails closed when a model has no known price.")
    end_date: datetime | None = Field(None, description="No model call after this moment. Naive values are UTC.")
    per: Literal["run", "turn"] = Field("run", description="'turn' resets steps, seconds and spend every turn.")
    stall_seconds: float = Field(300, gt=0, description="No progress for this long means restart from checkpoint.")
    max_failures: int = Field(3, gt=0, description="Consecutive failed turns before the run pauses.")
    model_retries: int = Field(4, ge=0, description="Retries of a transient model error.")
    retry_backoff_seconds: float = Field(2, ge=0)
    retry_backoff_max_seconds: float = Field(60, gt=0, description="The longest wait between two model retries.")
    tool_output_chars: int = Field(40_000, ge=0, description="Longest tool output kept in context. 0 is no cap.")
    trim_at_tokens: int = Field(120_000, ge=0, description="Stub old tool outputs above this estimate. 0 is off.")
    max_turns: int | None = Field(None, gt=0, description="A continuous run stops after this many turns.")
    soft_seconds: float | None = Field(
        None, gt=0, description="A soft time budget: the agent is told the time used and left at 50, 80, 100 and 150 % "
                                "of it. Never a stop; max_seconds is.")
    max_parallel_tasks: int | None = Field(
        None, gt=0, description="Most sub-agent `task` calls run from one model reply; the rest are refused with a note.")

    @field_validator("end_date")
    @classmethod
    def _utc(cls, value: datetime | None) -> datetime | None:
        return value.replace(tzinfo=timezone.utc) if value and value.tzinfo is None else value


class Trigger(_Model):
    """What starts turns. `cron` and `every` exclude each other; `webhook` may be combined with either."""

    cron: str | None = None
    every: str | float | None = None
    webhook: bool = False
    secret_env: str | None = Field(None, description="Env var with the HMAC secret for webhook calls.")
    input: str = Field("Do your scheduled work now.", description="The turn's message when no person sent one.")
    continuous: bool = Field(False, description="Manual runs keep taking turns until the goal is done or a limit.")
    idle_backoff: str | float | None = Field(
        None, description="Continuous runs wait this long between turns; doubled after a turn with nothing new.")
    idle_backoff_max: str | float | None = Field(None, description="The longest wait of the idle back-off.")

    @model_validator(mode="after")
    def _check(self) -> Trigger:
        if self.cron and self.every:
            raise ValueError("use cron or every, not both")
        if self.cron:
            Cron.parse(self.cron)
        if self.every is not None:
            parse_duration(self.every)
        if self.idle_backoff is not None:
            parse_duration(self.idle_backoff)
        if self.idle_backoff_max is not None:
            if self.idle_backoff is None:
                raise ValueError("idle_backoff_max needs idle_backoff")
            if parse_duration(self.idle_backoff_max) < parse_duration(self.idle_backoff):
                raise ValueError("idle_backoff_max must not be shorter than idle_backoff")
        if self.webhook and not self.secret_env:
            raise ValueError("webhook needs secret_env (unsigned webhooks are not supported)")
        return self


class McpServer(_Model):
    name: str
    transport: Literal["stdio", "streamable_http", "sse", "websocket"] | None = None
    url: str | None = None
    command: str | None = None
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict, description="stdio only. 'env:NAME' reads NAME from the env.")
    headers: dict[str, str] = Field(default_factory=dict, description="HTTP only. 'env:NAME' reads NAME from the env.")
    use_agent_token: bool = Field(False, description="Send the agent's client_credentials token as Bearer.")
    permission: str | None = Field(None, description="The permission every tool of this server requires.")
    required: bool = Field(False, description="A failed attach aborts the run instead of being reported only.")


class Subagent(_Model):
    name: str
    description: str
    prompt: str
    model: str | None = Field(None, description="Tier or id. Defaults to the agent's model.")
    tools: list[str] | None = Field(None, description="Tool names. Defaults to all of the agent's tools.")
    skills: list[str] = Field(default_factory=list)


class AuthSpec(_Model):
    mode: Literal["none", "oidc", "token"] = "none"
    issuer: str | None = Field(None, description="oidc: the issuer URL, exact match against `iss`.")
    audience: str | None = Field(None, description="Required `aud` of incoming tokens.")
    client_id: str | None = Field(None, description="oidc: this agent's client id, compared with `act.sub`.")
    client_secret_env: str | None = Field(None, description="oidc: env var holding the client secret.")
    scope: str | None = Field(None, description="oidc: scope requested with client_credentials.")
    roles_claim: str = "roles"
    permissions_claim: str = "permissions"
    secret_env: str | None = Field(None, description="token: env var with the HS256 secret, 32 bytes or more.")
    jwks_url: str | None = Field(None, description="token: JWKS URL of the host, instead of a shared secret.")
    invoke_permission: str | None = Field(None, description="A caller must hold this to start or use runs.")

    @model_validator(mode="after")
    def _check(self) -> AuthSpec:
        if self.mode == "oidc" and not (self.issuer and self.audience and self.client_id):
            raise ValueError("oidc needs issuer, audience and client_id")
        if self.mode == "token" and not (self.secret_env or self.jwks_url):
            raise ValueError("token needs secret_env or jwks_url")
        return self


class HolderSpec(_Model):
    """The person who deployed the agent and answers for it."""

    id: str
    roles: list[str] = Field(default_factory=list)
    permissions: list[str] = Field(default_factory=list)
    denied: list[str] = Field(default_factory=list)


class PermissionMapSpec(_Model):
    roles: dict[str, list[str]] = Field(default_factory=dict, description="Permission to the roles that grant it.")
    tools: dict[str, str | list[str]] = Field(default_factory=dict, description="Tool name to required permission.")
    allowances: dict[str, list[str]] = Field(default_factory=dict, description="Identity id to direct permissions.")


class Price(_Model):
    """USD per million tokens."""

    input: float = Field(ge=0)
    output: float = Field(ge=0)
    cache_read: float | None = Field(None, ge=0)
    cache_write: float | None = Field(None, ge=0)


class PlanSpec(_Model):
    """Plan first: one cheap model call writes a plan, a person or the engine approves it, and the work starts from a
    fresh context holding only the request, the approved plan and the optional brief."""

    enabled: bool = False
    model: str | None = Field(None, description="Tier or id of the planning call. Default: the agent's model.")
    approval: Literal["auto", "person"] = Field("auto", description="'person' waits for a yes on the plan.")
    fresh_context: bool = Field(True, description="The work runs on a checkpoint thread of its own, without the "
                                                  "thread's earlier transcript.")
    max_steps: int = Field(8, gt=0, le=30, description="Most steps in a plan.")
    instructions: str = Field("", description="Added to the planner's prompt: what a good plan looks like here.")


class SurfaceSpec(_Model):
    """What the model is offered, for an agent that should cost only what it uses (a role in a team, for example).
    The defaults change nothing."""

    offered: list[str] | None = Field(
        None, description="Allow-list of the tools the model sees, deepagents' built-ins included (ls, read_file, "
                          "write_file, edit_file, delete, glob, grep, execute, write_todos, task). A tool not listed is "
                          "neither offered nor run. None: every tool.")
    builtin_prompt: bool = Field(True, description="false: the model gets this agent's prompt only, without deepagents' "
                                                   "base prompt and its todo, file and sub-agent sections. Skills and "
                                                   "memory are still added.")
    writable: list[str] | None = Field(
        None, description="Path patterns this agent may write ('/tests/**', '**/test_*.py'); every other write is "
                          "refused. None: wherever its permissions allow.")
    write_tools: list[str] = Field(default_factory=list, description="The product's own tools that write the file named "
                                                                     "by their file_path or path argument.")
    descriptions: dict[str, str] = Field(default_factory=dict, description="Shorter descriptions for offered tools, "
                                                                           "by name.")


class ModelOptions(_Model):
    """Model client settings. Unset values leave the provider's (or ADK's) default."""

    temperature: float | None = Field(None, ge=0, le=2, description="Sampling temperature; 0 for repeatable runs.")
    timeout: float | None = Field(None, gt=0, description="Seconds one model request may take.")
    max_retries: int | None = Field(None, ge=0, description="The client's own retries of a failed request (default 0: "
                                                            "ADK's limits.model_retries retries instead).")


class Endpoint(ModelOptions):
    """Where this agent's models are, instead of the process-wide OPENAI_* / ANTHROPIC_* variables. Values are env var
    names, so no secret is ever in a spec. `temperature`, `timeout` and `max_retries` apply to every model built here;
    `options` overrides them per tier or model name."""

    provider: Literal["openai", "anthropic"] = "openai"
    base_url_env: str | None = Field(None, description="Env var holding the base URL (an OpenAI-compatible gateway).")
    api_key_env: str = Field(description="Env var holding the API key.")
    tiers: dict[str, str] = Field(default_factory=dict, description="Tier (high, mid, low) to model name here.")
    options: dict[str, ModelOptions] = Field(default_factory=dict, description="Tier or model name to its own "
                                                                               "temperature / timeout / max_retries.")

    def options_for(self, *names: str) -> dict[str, Any]:
        """The client settings for a model asked for by these names (the tier, then the model name): the endpoint's,
        overridden by `options` entries of those names, the first name winning. Only set values."""
        out = {k: v for k, v in (("temperature", self.temperature), ("timeout", self.timeout),
                                 ("max_retries", self.max_retries)) if v is not None}
        for name in reversed([n for n in names if n]):
            extra = self.options.get(name)
            if extra is not None:
                out |= extra.model_dump(exclude_none=True)
        return out


class TelemetrySpec(_Model):
    capture: Literal["metadata", "preview", "full"] = Field(
        "preview", description="'full' records prompts and needs the agent to hold telemetry:capture_full.")
    jsonl: str | None = Field(None, description="Append every event to this file.")
    model_text: bool = Field(False, description="Put what the model says into `model.text` events (streamed when the "
                                                "provider streams) below capture 'full' too, cut at 4,000 characters.")
    otel: bool = True


class WorkspaceSpec(_Model):
    """A real folder as the agent's files. `workspace = "dir"` is short for `[workspace] path = "dir"`."""

    path: str = Field(description="The folder; relative to the agent file's folder. It must exist and not be a link.")
    read_only: bool = Field(False, description="Nothing in it is ever written by the file tools or the sandbox.")
    protect: list[str] = Field(default_factory=lambda: [".git"], description="Paths or globs never written (a "
                               "sandbox mounts existing ones read-only).")
    max_file_bytes: int = Field(2_000_000, gt=0, description="Larger files are neither read nor written.")
    allow_git: bool = Field(False, description="Let the agent write a `.git` folder. Off: any path through `.git` "
                                              "(in any spelling the filesystem treats as the same) is never written.")


class SandboxSpec(_Model):
    """Where the agent's commands run. See docs/sandbox.md."""

    backend: Literal["docker", "http"]
    image: str | None = Field(None, description="docker: required, pulled if missing, never built. http: optional.")
    name: str | None = Field(None, description="docker: the container name; http: the ref. Default adk-<agent name>.")
    network: bool = Field(False, description="docker: start with network. Off by default; `sandbox_network` asks.")
    read_only: bool = Field(False, description="The sandbox cannot write its workspace.")
    timeout: int = Field(600, gt=0, description="Seconds a command may run when it does not say.")
    max_timeout: int = Field(1800, gt=0, description="The longest a command may ask for.")
    memory: str = Field("1g", description="docker: memory cap, like 512m or 2g.")
    cpus: str = Field("1", description="docker: CPU cap.")
    pids: int = Field(256, gt=0, description="docker: process cap.")
    max_containers: int = Field(3, gt=0, description="docker: ADK sandboxes on this machine; above it, refused.")
    user: str | None = Field(None, description="docker: run as this uid[:gid].")
    env: dict[str, str] = Field(default_factory=dict, description="docker: plain environment for commands. No "
                                                                  "secrets: they would be visible to the agent.")
    volumes: dict[str, str] = Field(default_factory=dict, description="docker: named volume to path inside.")
    pull: bool = Field(True, description="docker: pull the image when it is not on the machine.")
    url: str | None = Field(None, description="http: the service's base URL.")
    url_env: str | None = Field(None, description="http: env var holding the base URL instead.")
    key_env: str | None = Field(None, description="http: env var holding the client key. Required.")
    act_as_env: str | None = Field(None, description="http: env var naming the person calls act for.")
    remote_workspace: str | None = Field(None, description="http: the workspace folder as the service sees it.")
    idle_seconds: int | None = Field(None, ge=60, description="http: ask the service to reap it sooner when idle.")

    @model_validator(mode="after")
    def _check(self) -> SandboxSpec:
        if self.max_timeout < self.timeout:
            raise ValueError("max_timeout must not be shorter than timeout")
        if self.backend == "docker" and not self.image:
            raise ValueError("backend 'docker' needs an image, for example image = \"python:3.12-slim\"")
        if self.backend == "http":
            if not (self.url or self.url_env):
                raise ValueError("backend 'http' needs url or url_env")
            if not self.key_env:
                raise ValueError("backend 'http' needs key_env (the env var with the client key)")
            if not (self.remote_workspace or "").startswith("/"):
                raise ValueError("backend 'http' needs remote_workspace, an absolute path on the service's side")
        return self


#: Lines kept from the middle of a long command output: test failures, errors, assertions, summaries.
DEFAULT_FAILURE_PATTERN = (r"(FAIL|Error|error:|ERROR|assert|Traceback|^E\s|\u2717|\u2716|not ok|[Ee]xpected|[Rr]eceived|"
                           r"failed|passed|passing|failing|panicked|\d+ (tests?|specs?) )")


class ExecOutputSpec(_Model):
    """How `execute` output is shaped before the model sees it: the head, the failure lines in between, the tail, and a
    character cap. The exit code is always kept. Off unless set."""

    head: int = Field(15, ge=0, description="First lines kept.")
    tail: int = Field(40, ge=0, description="Last lines kept.")
    failure_lines: int = Field(30, ge=0, description="Most lines kept from the middle that match failure_pattern. "
                                                     "0: none.")
    failure_pattern: str = Field(DEFAULT_FAILURE_PATTERN, description="Regular expression of a failure line.")
    max_chars: int = Field(3500, ge=0, description="The shaped output is cut to this many characters (head and tail "
                                                   "kept). 0: no cap.")
    line_chars: int = Field(300, ge=0, description="Longer lines are cut to this. 0: no cap.")

    @field_validator("failure_pattern")
    @classmethod
    def _regex(cls, value: str) -> str:
        try:
            re.compile(value, re.M)
        except re.error as e:
            raise ValueError(f"not a regular expression: {e}") from e
        return value


class AgentSpec(_Model):
    name: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
    prompt: str
    description: str = ""
    version: str = "0.1.0"
    model: str = Field("mid", description="A tier (high, mid, low) or a model id like 'openai:some-model'.")
    skills: list[str] = Field(default_factory=list, description="Directories that hold skill folders with SKILL.md.")
    knowledge: list[str] = Field(default_factory=list, description="Directories mounted read-only at /knowledge/.")
    memory: list[str] = Field(default_factory=list, description="AGENTS.md style files loaded into the prompt.")
    pitfalls: list[str] = Field(default_factory=list, description="Files of known pitfalls, one per line, added to the "
                                                                  "main agent's prompt.")
    mcp: list[McpServer | str] = Field(default_factory=list, description="A bare name reads ADK_MCP_<NAME>_URL.")
    permissions: list[str] = Field(default_factory=list, description="What the agent may ever do.")
    deny: list[str] = Field(default_factory=list, description="Never allowed for this agent; deny wins.")
    approvals: list[str] = Field(default_factory=list, description="Permissions or tool names that need a person's yes.")
    trigger: Trigger = Field(default_factory=Trigger)
    limits: Limits = Field(default_factory=Limits)
    subagents: list[Subagent] = Field(default_factory=list)
    plan: PlanSpec = Field(default_factory=PlanSpec)
    surface: SurfaceSpec = Field(default_factory=SurfaceSpec)
    endpoint: Endpoint | None = Field(None, description="This agent's own model endpoint (base URL and key env names).")
    telemetry: TelemetrySpec = Field(default_factory=TelemetrySpec)
    auth: AuthSpec = Field(default_factory=AuthSpec)
    holder: HolderSpec | None = None
    permission_map: PermissionMapSpec | None = None
    pricing: dict[str, Price] = Field(default_factory=dict, description="Model name to price.")
    checkpoint: str | None = Field(None, description="sqlite:///path or postgresql://... Default: SQLite in state dir.")
    workspace: WorkspaceSpec | None = Field(None, description="A folder on disk the file tools work in, instead of "
                                                                "files kept in the run's state.")
    sandbox: SandboxSpec | None = Field(None, description="Where the agent's commands run (the `execute` tool).")
    exec_output: ExecOutputSpec | None = Field(None, description="Shape `execute` output (head, failure lines, tail, "
                                                                 "a character cap) before the model sees it.")
    _sandbox: Any = PrivateAttr(None)  # the Agent's live sandbox object, read when the graph is built

    @field_validator("workspace", mode="before")
    @classmethod
    def _workspace_shorthand(cls, value: Any) -> Any:
        return {"path": str(value)} if isinstance(value, (str, Path)) else value

    def bound_sandbox(self) -> Any:
        """The sandbox object the Agent bound to this spec (from `Agent(sandbox=...)` or `[sandbox]`), or None."""
        return self._sandbox

    @field_validator("trigger", mode="before")
    @classmethod
    def _trigger_shorthand(cls, value: Any) -> Any:
        return {} if value == "manual" else value

    @classmethod
    def build(cls, data: dict[str, Any], *, source: str = "agent") -> AgentSpec:
        """Validate, turning pydantic's report into plain sentences."""
        try:
            return cls.model_validate(data)
        except ValidationError as e:
            raise ConfigError(_explain(e, source, None)) from e

    @classmethod
    def from_toml(cls, path: str | Path) -> AgentSpec:
        path = Path(path)
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as e:
            raise ConfigError(f"{path}: cannot read this file ({e.strerror}). Run `adk new <name>` to create one.") from e
        try:
            data = tomllib.loads(text)
        except tomllib.TOMLDecodeError as e:
            raise ConfigError(f"{path}: this is not valid TOML: {e}") from e
        try:
            return cls.model_validate(data)
        except ValidationError as e:
            raise ConfigError(_explain(e, str(path), text)) from e

    @classmethod
    def json_schema(cls) -> dict[str, Any]:
        return cls.model_json_schema()


def _line_of(text: str, loc: tuple[Any, ...]) -> int | None:
    """The line of a field in the TOML text: the deepest key of `loc` that can be found, inside its section if any."""
    lines = text.splitlines()
    keys = [str(k) for k in loc if isinstance(k, str)]
    for key in reversed(keys):
        pattern = re.compile(rf"(^\s*\[*\s*(?:[\w.-]+\.)?{re.escape(key)}\s*(=|\]))|([{{,]\s*{re.escape(key)}\s*=)")
        matches = [i for i, line in enumerate(lines, 1) if pattern.search(line)]
        if matches:
            parent = keys[0] if len(keys) > 1 else None
            if parent and parent != key:
                start = next((i for i, line in enumerate(lines, 1) if re.match(rf"\s*\[*\s*{re.escape(parent)}\b", line)), 0)
                matches = [m for m in matches if m >= start] or matches
            return matches[0]
    return None


def _sentence(err: dict[str, Any]) -> str:
    kind, field = err["type"], ".".join(str(k) for k in err["loc"]) or "this file"
    # a union (mcp entries) adds its branch names to the path; they mean nothing to the reader
    field = re.sub(r"\.(McpServer|str)\b", "", field)
    if kind == "missing":
        return f"`{field}` is required but missing. Add it, for example: {field.rsplit('.', 1)[-1]} = \"...\""
    if kind == "extra_forbidden":
        return f"`{field}` is not a setting ADK knows. Check the spelling, or remove the line."
    return f"`{field}`: {err['msg'].removeprefix('Value error, ')} (you wrote {err.get('input')!r})."


def _explain(e: ValidationError, source: str, text: str | None) -> str:
    out = [f"{source} needs fixing:"]
    for err in e.errors():
        line = _line_of(text, err["loc"]) if text and err["type"] != "missing" else None
        out.append(f"  line {line}: {_sentence(err)}" if line else f"  {_sentence(err)}")
    return "\n".join(out)
