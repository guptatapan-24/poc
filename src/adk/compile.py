"""The spec to `create_deep_agent`, once per turn: middleware binds to the run, and that keeps runs isolated."""

from __future__ import annotations

import contextlib
import os
import shutil
import tempfile
from pathlib import Path
from typing import Any, AsyncIterator

from deepagents import FilesystemPermission, create_deep_agent
from deepagents.backends import CompositeBackend, FilesystemBackend, StateBackend
from deepagents.middleware.subagents import GENERAL_PURPOSE_SUBAGENT
from langchain_core.tools import BaseTool, tool
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from .authz import ToolInfo, declared_approval, declared_requirements
from .context import RunContext
from .errors import ConfigError
from .mcp import Attached
from .middleware import stack
from .models import resolve_model


def as_tool(fn: Any) -> BaseTool:
    if isinstance(fn, BaseTool):
        return fn
    made = tool(fn)
    needed = declared_requirements(fn)
    if needed:
        made.metadata = {**(made.metadata or {}), "adk_requires": needed}
    if declared_approval(fn):
        made.metadata = {**(made.metadata or {}), "adk_needs_approval": True}
    return made


def tool_registry(custom: list[BaseTool], attached: list[Attached]) -> dict[str, ToolInfo]:
    out = {t.name: ToolInfo(t.name, "custom", declared_requirements(t), declared_approval(t)) for t in custom}
    for item in attached:
        for t in item.tools:
            needed = declared_requirements(t) or ([item.server.permission] if item.server.permission else None)
            out[t.name] = ToolInfo(t.name, f"mcp:{item.server.name}", needed, declared_approval(t))
    return out


def _resolve(path: str, base: Path) -> Path:
    p = Path(path)
    return p if p.is_absolute() else base / p


def _memory_copy(file: Path, target: Path) -> Path:
    """A private copy of one memory file in a directory of its own, so the mount exposes that file and nothing beside it
    (a `.env` next to an AGENTS.md must stay unreadable). Refreshed every turn, so edits to the file still apply."""
    if not file.is_file():
        raise ConfigError(f"memory file not found: {file}")
    if target.exists():
        shutil.rmtree(target)
    target.mkdir(parents=True)
    shutil.copyfile(file, target / file.name)
    return target


#: With a workspace, what deepagents offloads (big tool results, old history) goes here, in graph state, never on disk.
SCRATCH = "/.adk_scratch/"


def _backend(spec: Any, base: Path, mounts: Path | None = None,
             workspace: Path | None = None) -> tuple[Any, list[str], list[str], list[str]]:
    """Files live in the graph's own state (checkpointed, not on disk), or, with a `workspace`, in that directory on disk
    (virtual mode: no path escapes it; `/.git/` is never written). Skills, knowledge and memory are read-only mounts.

    Skills and knowledge mount whole directories, by design. Memory entries are files: each is copied alone into its own
    directory under `mounts`, never the file's parent directory."""
    routes: dict[str, Any] = {}
    skills, memory, read_only = [], [], []

    def mount(prefix: str, directory: Path, what: str) -> None:
        if not directory.is_dir():
            raise ConfigError(f"{what} directory not found: {directory}")
        routes[prefix] = FilesystemBackend(root_dir=directory, virtual_mode=True)
        read_only.append(f"{prefix}**")

    for i, path in enumerate(spec.skills):
        mount(f"/skills/{i}/", _resolve(path, base), "skills")
        skills.append(f"/skills/{i}/")
    for i, path in enumerate(spec.knowledge):
        mount(f"/knowledge/{i}/", _resolve(path, base), "knowledge")
    if spec.memory and mounts is None:
        mounts = Path(tempfile.mkdtemp(prefix="adk-mounts-"))
    for i, path in enumerate(spec.memory):
        file = _resolve(path, base)
        mount(f"/memory/{i}/", _memory_copy(file, mounts / "memory" / str(i)), "memory")  # type: ignore[operator]
        memory.append(f"/memory/{i}/{file.name}")
    if workspace is not None:
        if not Path(workspace).is_dir():
            raise ConfigError(f"workspace directory not found: {workspace}")
        routes[SCRATCH] = StateBackend()
        backend = CompositeBackend(default=FilesystemBackend(root_dir=Path(workspace), virtual_mode=True), routes=routes,
                                   artifacts_root=SCRATCH.rstrip("/"))
        return backend, skills, memory, [*read_only, "/.git", "/.git/**"]
    backend = CompositeBackend(default=StateBackend(), routes=routes) if routes else StateBackend()
    return backend, skills, memory, read_only


def build_graph(ctx: RunContext, *, tools: list[BaseTool], base_dir: Path, model: Any, models: dict[str, Any] | None,
                checkpointer: Any, extra_tools: list[BaseTool] = (), system_note: str = "",
                state_dir: Path | None = None, extensions: list[Any] = (), workspace: Path | None = None) -> Any:
    spec = ctx.spec
    main_model = model if model is not None else resolve_model(spec.model, models, spec.endpoint)
    backend, skills, memory, read_only = _backend(spec, base_dir, state_dir / "mounts" if state_dir else None, workspace)
    prompt = spec.prompt
    if spec.knowledge:
        prompt += "\n\nReference documents are under /knowledge/. Read them with your file tools when they help."
    if system_note:
        prompt += "\n\n" + system_note
    lean_prompt = None if spec.surface.builtin_prompt else prompt
    sub_stack = stack(ctx, main=False, extensions=extensions)

    # An explicit general-purpose entry: the one deepagents adds by itself would not get our middleware
    # (graph.py keeps only middleware that replaces one of its own slots), and would escape enforcement.
    subagents: list[dict[str, Any]] = [{**GENERAL_PURPOSE_SUBAGENT, "model": main_model, "tools": tools, "middleware": sub_stack,
                                        **({"skills": skills} if skills else {})}]
    by_name = {t.name: t for t in tools}
    for sub in spec.subagents:
        unknown = [n for n in sub.tools or [] if n not in by_name]
        if unknown:
            raise ConfigError(f"subagent {sub.name} lists tools that do not exist: {', '.join(unknown)}")
        entry: dict[str, Any] = {"name": sub.name, "description": sub.description, "system_prompt": sub.prompt,
                                 "middleware": sub_stack, "tools": tools if sub.tools is None else [by_name[n] for n in sub.tools]}
        entry["model"] = resolve_model(sub.model, models, spec.endpoint) if sub.model else main_model
        if sub.skills:
            entry["skills"] = skills
        subagents.append(entry)

    return create_deep_agent(
        model=main_model,
        tools=[*tools, *extra_tools],
        system_prompt=prompt,
        middleware=stack(ctx, main=True, extensions=extensions, prompt=lean_prompt),
        subagents=subagents,
        skills=skills or None,
        memory=memory or None,
        backend=backend,
        permissions=[FilesystemPermission(operations=["write"], paths=read_only, mode="deny")] if read_only else None,
        checkpointer=checkpointer,
        name=spec.name,
    )


_postgres_ready: set[str] = set()


@contextlib.asynccontextmanager
async def open_checkpointer(url: str | None, state_dir: Path) -> AsyncIterator[Any]:
    """Opened per turn, on the current event loop. Default: SQLite beside the run records.

    Postgres needs a direct connection, never a transaction pooler such as PgBouncer.
    """
    url = url or os.environ.get("ADK_CHECKPOINT")
    if url and url.startswith(("postgres://", "postgresql://")):
        try:
            from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
        except ImportError as e:
            raise ConfigError('A Postgres checkpoint needs the extra: pip install "adk[postgres]".') from e
        async with AsyncPostgresSaver.from_conn_string(url) as saver:
            if url not in _postgres_ready:
                await saver.setup()
                _postgres_ready.add(url)
            yield saver
        return
    if url and not url.startswith("sqlite:///"):
        raise ConfigError(f"checkpoint must start with sqlite:/// or postgresql://, not {url.split(':', 1)[0]}")
    path = Path(url.removeprefix("sqlite:///")) if url else state_dir / "checkpoints.sqlite"
    path.parent.mkdir(parents=True, exist_ok=True)
    async with AsyncSqliteSaver.from_conn_string(str(path)) as saver:
        yield saver
