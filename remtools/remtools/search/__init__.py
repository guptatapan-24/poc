"""Search toolkit — ``grep`` / ``find_files``, sandbox-confined, stdlib only.

Pure reads over the agent's sandbox dir: ``grep`` scans text-file contents for a
regex, ``find_files`` matches paths by glob. No external deps; binary files and
unreadable paths are skipped, results are bounded so observations stay small.
"""

from __future__ import annotations

import fnmatch
import re
from pathlib import Path
from typing import List

from remadk.tools.base import RemTool, ToolContext, ToolResult, tool

from .._sandbox import SandboxFS

__all__ = ["search_tools"]

_MAX_HITS = 200  # cap matches fed back to the model
_MAX_SCAN_BYTES = 1_000_000  # skip files larger than this (likely binary/generated)
_SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build", ".next"}


def _walk(root: Path):
    for p in root.rglob("*"):
        if p.is_file() and not any(part in _SKIP_DIRS for part in p.relative_to(root).parts):
            yield p


def search_tools(sandbox: str) -> List[RemTool]:
    fs = SandboxFS(sandbox)

    @tool(
        name="grep",
        description="Search text-file contents under the sandbox for a regular expression. "
        "Returns 'path:line: text' hits. Optional glob narrows which files are scanned.",
    )
    def grep(ctx: ToolContext, pattern: str, glob: str = "*") -> ToolResult:
        try:
            rx = re.compile(pattern)
        except re.error as exc:
            return ToolResult.error(f"bad regex: {exc}")
        hits: List[str] = []
        for p in _walk(fs.root):
            if glob != "*" and not fnmatch.fnmatch(p.name, glob):
                continue
            try:
                if p.stat().st_size > _MAX_SCAN_BYTES:
                    continue
                text = p.read_text(encoding="utf-8", errors="strict")
            except (OSError, UnicodeDecodeError):
                continue  # unreadable or binary — skip
            rel = p.relative_to(fs.root).as_posix()
            for i, line in enumerate(text.splitlines(), 1):
                if rx.search(line):
                    hits.append(f"{rel}:{i}: {line.strip()[:200]}")
                    if len(hits) >= _MAX_HITS:
                        return ToolResult.success(
                            "\n".join(hits) + f"\n… (capped at {_MAX_HITS} hits)"
                        )
        return ToolResult.success("\n".join(hits) if hits else "(no matches)")

    @tool(
        name="find_files",
        description="Find files under the sandbox whose path matches a glob "
        "(e.g. '*.py', 'src/**/*.ts'). Returns sandbox-relative paths.",
    )
    def find_files(ctx: ToolContext, glob: str) -> ToolResult:
        matches: List[str] = []
        for p in _walk(fs.root):
            rel = p.relative_to(fs.root).as_posix()
            if fnmatch.fnmatch(rel, glob) or fnmatch.fnmatch(p.name, glob):
                matches.append(rel)
                if len(matches) >= _MAX_HITS:
                    matches.append(f"… (capped at {_MAX_HITS})")
                    break
        return ToolResult.success("\n".join(sorted(matches)) if matches else "(no files match)")

    return [grep, find_files]
