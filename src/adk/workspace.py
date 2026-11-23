"""A real folder on disk as the agent's files: `workspace = "<dir>"` in the spec, or `Agent(workspace=...)`.

The built-in file tools (ls, read_file, write_file, edit_file, glob, grep) then work on that folder through virtual
paths: `/src/app.py` is `<dir>/src/app.py`. Anything the agent writes there can be run by a sandbox, and anything a
sandbox writes there can be read back, so every path is checked as hostile:

* no `..`, no `~`, no NUL, no drive letter: a path never leaves the folder;
* EVERY component is `lstat`-ed and a symlink or a Windows reparse point (junction, mount point) anywhere on the
  path is refused, never followed, and links are left out of listings, glob and grep;
* the resolved path must still be inside the folder;
* files over `max_file_bytes` are neither read nor written;
* `protect` paths (default `.git`) and, with `read_only`, everything, are never written. They are compared the way
  the filesystem compares names (`.GIT`, `.git.`, `.git ` and 8.3 short names such as `GIT~1` are `.git` on Windows),
  and a `.git` component is never written unless `allow_git`;
* `:` (alternate data streams) and reserved device names (`CON`, `NUL`, `COM1`...) are refused in any name.

The same checks are used by host code that reads a sandbox's files (`check`, `read_bytes`, `write_bytes`, `list_dir`).
What deepagents offloads (big tool results, old history) stays in the graph's state under `/.adk_scratch/`, never in
the folder. Check-then-open is not atomic: a process that races the agent inside the folder could still swap a
component between the check and the open; run untrusted code in a sandbox, not beside the agent.
"""

from __future__ import annotations

import fnmatch
import os
import stat
import sys
from pathlib import Path, PurePosixPath
from typing import Any, Iterable

from deepagents.backends import FilesystemBackend
from deepagents.backends.protocol import (DeleteResult, EditResult, FileDownloadResponse, FileUploadResponse,
                                          GlobResult, GrepResult, LsResult, ReadResult, WriteResult)

from .errors import ConfigError

#: What deepagents offloads goes here, in graph state (a route of its own), never into the folder.
SCRATCH = "/.adk_scratch/"
MAX_FILE_BYTES = 2_000_000
REPARSE = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)


class PathRefused(PermissionError):
    """A workspace path that is not followed, read or written."""


def is_link(st: os.stat_result) -> bool:
    """A symlink, or on Windows any reparse point (junction, mount point, symlink)."""
    return stat.S_ISLNK(st.st_mode) or bool(getattr(st, "st_file_attributes", 0) & REPARSE)


#: Windows reserved device names: a file named like this (any extension) is the device, not a file.
DEVICES = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$", *(f"COM{i}" for i in range(10)),
           *(f"LPT{i}" for i in range(10)), "COM\u00b9", "COM\u00b2", "COM\u00b3", "LPT\u00b9", "LPT\u00b2", "LPT\u00b3"}
#: Filesystems that fold case and drop trailing dots and spaces (Windows, and macOS by default).
CASE_INSENSITIVE = sys.platform in ("win32", "darwin")
#: Always protected from writes and deletes, whatever `protect` says, unless a workspace allows it explicitly.
ALWAYS_PROTECTED = (".git",)


def canon(part: str) -> str:
    """One component as the filesystem compares it: trailing dots and spaces dropped and case folded where the
    filesystem does that, so `.GIT`, `.git.` and `.git ` all are `.git`."""
    if CASE_INSENSITIVE:
        return part.rstrip(" .").casefold() or part
    return part


def parts_of(path: str) -> tuple[str, ...]:
    """The components of a virtual or relative path, after the refusals that need no disk."""
    text = str(path or "")
    if "\x00" in text:
        raise PathRefused(f"not a valid path: {path!r}")
    text = text.replace("\\", "/")
    if text.startswith("~") or (len(text) > 1 and text[1] == ":") or text.startswith("//"):
        raise PathRefused(f"not a path inside the workspace: {path!r}")
    parts = tuple(p for p in PurePosixPath("/" + text.lstrip("/")).parts[1:] if p not in ("", "."))
    if any(p.strip(" .") == "" for p in parts):  # "..", "...", ". .": dots and spaces only
        raise PathRefused(f"'..' is not allowed: {path!r}")
    for part in parts:
        if ":" in part:  # an alternate data stream (file:stream) on Windows; never a plain name anywhere
            raise PathRefused(f"':' is not allowed in a name (alternate data stream): {path!r}")
        if part.rstrip(" .").split(".")[0].strip().upper() in DEVICES:
            raise PathRefused(f"reserved device name: {path!r}")
    return parts


def check(root: str | Path, path: str, *, must_exist: bool = False) -> Path:
    """The absolute path of `path` (virtual `/a/b` or relative `a/b`) inside `root`, or `PathRefused`.

    Every existing component is `lstat`-ed: a link anywhere is refused. With `must_exist` a missing component is a
    `FileNotFoundError`; otherwise the missing tail is allowed (a file about to be created)."""
    base = Path(root)
    cur = base
    parts = parts_of(path)
    for i, part in enumerate(parts):
        cur = cur / part
        try:
            st = os.lstat(cur)
        except FileNotFoundError:
            if must_exist:
                raise FileNotFoundError(f"no such file or folder: /{'/'.join(parts)}") from None
            break
        except NotADirectoryError:
            raise PathRefused(f"not a folder: /{'/'.join(parts[:i])}") from None
        if is_link(st):
            raise PathRefused(f"link /{'/'.join(parts[: i + 1])} is not followed")
    full = base.joinpath(*parts)
    real_base = base.resolve()
    existing = full
    while not existing.exists() and existing != base:
        existing = existing.parent
    probe = existing.resolve()
    if probe != real_base and real_base not in probe.parents:
        raise PathRefused(f"outside the workspace: {path!r}")
    return full


def read_bytes(root: str | Path, path: str, *, limit: int = MAX_FILE_BYTES) -> bytes:
    """A regular file's bytes, after `check`; over `limit` bytes is refused."""
    full = check(root, path, must_exist=True)
    st = os.lstat(full)
    if not stat.S_ISREG(st.st_mode):
        raise PathRefused(f"not a regular file: {path}")
    if limit and st.st_size > limit:
        raise PathRefused(f"too big ({st.st_size} bytes, the cap is {limit}): {path}")
    fd = os.open(full, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
    with os.fdopen(fd, "rb") as f:
        return f.read(limit + 1 if limit else -1)


def write_bytes(root: str | Path, path: str, data: bytes, *, limit: int = MAX_FILE_BYTES, parents: bool = True) -> Path:
    """Write a file after `check` (its folders are created when `parents`); over `limit` bytes is refused."""
    if limit and len(data) > limit:
        raise PathRefused(f"too big ({len(data)} bytes, the cap is {limit}): {path}")
    full = check(root, path)
    if not parts_of(path):
        raise PathRefused("the workspace itself is not a file")
    if parents:
        full.parent.mkdir(parents=True, exist_ok=True)
        check(root, path)  # the folders just made, or found, are still no links
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    fd = os.open(full, flags, 0o644)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    return full


def list_dir(root: str | Path, path: str = "") -> list[dict[str, Any]]:
    """A folder's entries: `{name, type (file, dir, link, other), size}`. Links are listed as links, never followed."""
    full = check(root, path, must_exist=True)
    out = []
    with os.scandir(full) as it:
        for entry in it:
            st = entry.stat(follow_symlinks=False)
            kind = ("link" if is_link(st) else "dir" if stat.S_ISDIR(st.st_mode)
                    else "file" if stat.S_ISREG(st.st_mode) else "other")
            out.append({"name": entry.name, "type": kind, "size": st.st_size if kind == "file" else 0})
    return sorted(out, key=lambda e: e["name"])


def _real(path: Path) -> str:
    """The real, normalised location of `path`: its deepest existing ancestor through realpath (which expands 8.3 short
    names such as GIT~1 and fixes case on Windows), plus the missing tail in canonical form."""
    tail: list[str] = []
    cur = path
    while not os.path.lexists(cur) and cur.parent != cur:
        tail.append(canon(cur.name))
        cur = cur.parent
    real = os.path.normcase(os.path.realpath(cur))
    return os.path.join(real, *reversed(tail)) if tail else real


def protected(path: str, patterns: Iterable[str], root: str | Path | None = None, *, allow_git: bool = False) -> bool:
    """True when `path` must not be written. Compared by components in canonical form (`canon`): `.git` protects
    `/.git` and everything under it, also written `.GIT`, `.git.` or `.git `; glob patterns (`*.lock`, `secrets/**`)
    match the canonical relative path. A component that is `.git` is always protected unless `allow_git`. With `root`,
    the target's real location (8.3 names expanded) is also compared with each protected entry's real location."""
    parts = [canon(p) for p in parts_of(path)]
    if not allow_git and any(p in ALWAYS_PROTECTED for p in parts):
        return True
    rel = "/".join(parts)
    literal: list[tuple[str, ...]] = []
    for pattern in [*patterns, *(() if allow_git else ALWAYS_PROTECTED)]:
        try:
            pat_parts = tuple(canon(p) for p in parts_of(pattern.replace("\\", "/").strip("/")))
        except PathRefused:
            continue
        if not pat_parts:
            continue
        if tuple(parts[:len(pat_parts)]) == pat_parts:
            return True
        if any(c in "*?[" for c in pattern):
            if fnmatch.fnmatchcase(rel, "/".join(pat_parts)):
                return True
        else:
            literal.append(pat_parts)
    if root is not None and literal:
        base = Path(root)
        target = _real(base.joinpath(*parts_of(path)))
        for pat_parts in literal:
            entry = base.joinpath(*pat_parts)
            if not os.path.lexists(entry):
                continue
            real = _real(entry)
            if target == real or target.startswith(real.rstrip(os.sep) + os.sep):
                return True
    return False


def resolve_root(path: str | Path, base: Path | None = None) -> Path:
    """The workspace folder as an absolute path: it must exist, be a folder, and not be a link itself."""
    p = Path(path)
    if not p.is_absolute() and base is not None:
        p = base / p
    p = Path(os.path.abspath(p))
    try:
        st = os.lstat(p)
    except FileNotFoundError:
        raise ConfigError(f"workspace folder not found: {p}") from None
    if is_link(st):
        raise ConfigError(f"workspace folder is a link, give the real folder: {p}")
    if not stat.S_ISDIR(st.st_mode):
        raise ConfigError(f"workspace is not a folder: {p}")
    return p


class WorkspaceBackend(FilesystemBackend):
    """deepagents' `FilesystemBackend` in virtual mode, with the checks above on every path it touches."""

    def __init__(self, root: str | Path, *, read_only: bool = False, protect: Iterable[str] = (".git",),
                 max_file_bytes: int = MAX_FILE_BYTES, allow_git: bool = False) -> None:
        root = resolve_root(root)
        super().__init__(root_dir=root, virtual_mode=True, max_file_size_mb=max(1, -(-max_file_bytes // 1_048_576)))
        self.root = root
        self.read_only = read_only
        self.protect = [p for p in protect if p]
        self.allow_git = allow_git
        self.max_file_bytes = max_file_bytes

    # ---- the checks ------------------------------------------------------------------------------------
    def _resolve_path(self, key: str) -> Path:
        check(self.cwd, key)
        return super()._resolve_path(key)

    def _safe(self, vpath: str) -> bool:
        try:
            check(self.cwd, vpath)
            return True
        except (PathRefused, OSError, ValueError):
            return False

    def _write_refusal(self, path: str) -> str | None:
        try:
            parts_of(path)
        except PathRefused as e:
            return str(e)
        if self.read_only:
            return f"the workspace is read-only: {path} was not written"
        if protected(path, self.protect, self.cwd, allow_git=self.allow_git):
            return f"{path} is protected and is never written"
        return None

    def _too_big(self, path: str) -> str | None:
        try:
            full = check(self.cwd, path, must_exist=True)
            size = os.lstat(full).st_size
        except (OSError, ValueError):
            return None  # the normal path reports it
        if self.max_file_bytes and size > self.max_file_bytes and full.is_file():
            return f"{path} is too big ({size} bytes, the cap is {self.max_file_bytes})"
        return None

    # ---- reads -----------------------------------------------------------------------------------------
    def read(self, file_path: str, offset: int = 0, limit: int = 2000) -> ReadResult:
        too_big = self._too_big(file_path)
        return ReadResult(error=too_big) if too_big else super().read(file_path, offset, limit)

    def download_files(self, paths: list[str]) -> list[FileDownloadResponse]:
        out = []
        for path in paths:
            if self._too_big(path):
                out.append(FileDownloadResponse(path=path, content=None, error="permission_denied"))
            else:
                out.extend(super().download_files([path]))
        return out

    def ls(self, path: str) -> LsResult:
        result = super().ls(path)
        if result.entries:
            result.entries = [e for e in result.entries if self._safe(e["path"])]
        return result

    def glob(self, pattern: str, path: str | None = None) -> GlobResult:
        result = super().glob(pattern, path)
        if result.matches:
            result.matches = [m for m in result.matches if self._safe(m["path"])]
        return result

    def grep(self, pattern: str, path: str | None = None, glob: str | None = None, **kwargs: Any) -> GrepResult:
        result = super().grep(pattern, path, glob, **kwargs)
        if result.matches:
            result.matches = [m for m in result.matches if self._safe(m["path"])]
        return result

    # ---- writes ----------------------------------------------------------------------------------------
    def write(self, file_path: str, content: str) -> WriteResult:
        refused = self._write_refusal(file_path)
        if refused is None and self.max_file_bytes and len(content.encode("utf-8")) > self.max_file_bytes:
            refused = f"{file_path} would be too big (the cap is {self.max_file_bytes} bytes)"
        return WriteResult(error=refused) if refused else super().write(file_path, content)

    def edit(self, file_path: str, old_string: str, new_string: str, replace_all: bool = False) -> EditResult:
        refused = self._write_refusal(file_path) or self._too_big(file_path)
        return EditResult(error=refused) if refused else super().edit(file_path, old_string, new_string, replace_all)

    def delete(self, file_path: str) -> DeleteResult:
        refused = self._write_refusal(file_path)
        if refused is None and not parts_of(file_path):
            refused = "the workspace itself is never deleted"
        return DeleteResult(error=refused) if refused else super().delete(file_path)

    def upload_files(self, files: list[tuple[str, bytes]]) -> list[FileUploadResponse]:
        out = []
        for path, data in files:
            if self._write_refusal(path) or (self.max_file_bytes and len(data) > self.max_file_bytes):
                out.append(FileUploadResponse(path=path, error="permission_denied"))
            else:
                out.extend(super().upload_files([(path, data)]))
        return out
