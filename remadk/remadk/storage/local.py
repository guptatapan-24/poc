"""Local storage — the default backend (SQLite + filesystem + in-memory).

Zero external services: long-term KV is a durable JSON file (:class:`FileKV`), the
skill library loads/saves markdown under a directory, and episodic/activity/
event-replay use the bounded in-memory providers. The checkpointer defaults to
``memory`` (async-safe for ``run_master``); pass ``checkpoint="sqlite"`` for a
durable single-file saver on the sync ``invoke`` path. Everything lives under one
``path`` directory so a project's whole state is self-contained and portable.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any, Dict, Optional

from ..activity.records import ActivityLog
from ..memory.base import KVProvider
from ..memory.providers import InMemoryEpisodicStore
from ..persistence.checkpoint import make_checkpointer
from ..skills.registry import SkillRegistry
from ..streaming.events import EventSink, InMemorySink


class FileKV:
    """Durable key-value store backed by a single JSON file (write-through)."""

    def __init__(self, path: str | Path) -> None:
        self._path = Path(path)
        self._lock = threading.Lock()
        self._d: Dict[str, Any] = {}
        if self._path.exists():
            try:
                self._d = json.loads(self._path.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001 — corrupt file -> start empty, don't crash
                self._d = {}

    def _flush(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._path.write_text(json.dumps(self._d, default=str, indent=2), encoding="utf-8")

    def get(self, key: str) -> Optional[Any]:
        with self._lock:
            return self._d.get(key)

    def set(self, key: str, value: Any) -> None:
        with self._lock:
            self._d[key] = value
            self._flush()

    def items(self) -> Dict[str, Any]:
        with self._lock:
            return dict(self._d)


class DirSkillRegistry(SkillRegistry):
    """A skill library persisted as ``*.md`` files under a directory."""

    def __init__(self, directory: str | Path) -> None:
        super().__init__()
        self._dir = Path(directory)
        if self._dir.exists():
            self.load_dir(self._dir)

    def register(self, skill: Any) -> None:  # type: ignore[override]
        super().register(skill)
        # Persist to disk so the library survives restarts.
        from ..skills.agentskills import export_agentskill

        self._dir.mkdir(parents=True, exist_ok=True)
        (self._dir / f"{skill.name}.md").write_text(export_agentskill(skill), encoding="utf-8")


class LocalStorage:
    """Default :class:`StorageProvider`: SQLite + filesystem + in-memory."""

    name = "local"

    def __init__(
        self,
        path: str | Path = ".remadk",
        *,
        checkpoint: str = "memory",
        checkpoint_path: Optional[str] = None,
    ) -> None:
        self._root = Path(path)
        self._checkpoint = checkpoint
        # sqlite file lives under the root unless an explicit path is given
        self._checkpoint_path = checkpoint_path
        if checkpoint == "sqlite" and checkpoint_path is None:
            self._root.mkdir(parents=True, exist_ok=True)
            self._checkpoint_path = str(self._root / "checkpoints.sqlite")

    def checkpointer(self) -> Any:
        return make_checkpointer(self._checkpoint, path=self._checkpoint_path)

    def kv(self) -> KVProvider:
        return FileKV(self._root / "kv.json")

    def episodic(self, *, embedder: Any = None, max_size: int = 500) -> InMemoryEpisodicStore:
        return InMemoryEpisodicStore(embedder=embedder, max_size=max_size)

    def activity_log(self) -> ActivityLog:
        return ActivityLog()

    def event_sink(self) -> EventSink:
        return InMemorySink()

    def skills(self) -> SkillRegistry:
        return DirSkillRegistry(self._root / "skills")
