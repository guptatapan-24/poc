"""Known pitfalls: lessons from earlier runs, added to the main agent's prompt every turn.

They come from files (`pitfalls = ["pitfalls.md"]` in the spec: one per line, list markers and `#` comments ignored) and
from a host's callable (`Agent(pitfalls_from=fn)`, `fn(run) -> list[str]`, for lessons kept in a database). Whatever the
source sends, the list is capped here, so a long file cannot crowd out the real prompt. A callable that raises is
reported once as an event and the turn goes on without its items.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Iterable

from .errors import ConfigError

MAX_ITEMS = 8
MAX_ITEM_CHARS = 300
MAX_TOTAL_CHARS = 1500
HEADER = "Known pitfalls, from earlier runs. Avoid them; they do not change the request:"


def read_file(path: Path) -> list[str]:
    if not path.is_file():
        raise ConfigError(f"pitfalls file not found: {path}")
    items = []
    for line in path.read_text(encoding="utf-8").splitlines():
        text = line.strip()
        if not text or text.startswith("#"):
            continue
        items.append(text[2:] if text[:2] in ("- ", "* ") else text)
    return items


def collect(files: Iterable[Path], source: Callable[[Any], Iterable[str]] | None, run: Any,
            on_error: Callable[[str], None] = lambda _: None) -> list[str]:
    items = [item for path in files for item in read_file(path)]
    if source is not None:
        try:
            items += [str(i) for i in (source(run) or [])]
        except Exception as e:  # noqa: BLE001 - lessons are help, never a reason to fail a turn
            on_error(f"{type(e).__name__}: {e}"[:300])
    return cap(items)


def cap(items: Iterable[str]) -> list[str]:
    out: list[str] = []
    total = 0
    for item in items:
        text = " ".join(str(item or "").split())[:MAX_ITEM_CHARS]
        if not text or text in out or total + len(text) > MAX_TOTAL_CHARS:
            continue
        out.append(text)
        total += len(text)
        if len(out) >= MAX_ITEMS:
            break
    return out


def note(items: list[str]) -> str:
    return HEADER + "\n" + "\n".join(f"- {i}" for i in items) if items else ""
