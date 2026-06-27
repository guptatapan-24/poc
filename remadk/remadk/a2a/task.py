"""A2A task lifecycle — states, artifacts, and an in-memory task store.

A Task is the unit of remote work in A2A. It moves through a small state machine
(``submitted → working → completed | failed | canceled``) and accumulates
**Artifacts** (the structured outputs). The full transition history is kept so a
client can observe the lifecycle, and artifacts are addressable by id so they can
be returned **by reference** rather than always inlined.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, List, Optional


class TaskState(str, Enum):
    SUBMITTED = "submitted"
    WORKING = "working"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELED = "canceled"


TERMINAL = {TaskState.COMPLETED, TaskState.FAILED, TaskState.CANCELED}


@dataclass
class Artifact:
    """A structured task output. ``parts`` follow the A2A part shape."""

    artifact_id: str
    name: str
    parts: List[dict] = field(default_factory=list)

    @classmethod
    def text(cls, name: str, text: str, *, artifact_id: str = "") -> "Artifact":
        return cls(
            artifact_id=artifact_id or uuid.uuid4().hex[:12],
            name=name,
            parts=[{"kind": "text", "text": text}],
        )

    def text_value(self) -> str:
        return " ".join(p.get("text", "") for p in self.parts if p.get("kind") == "text").strip()

    def to_dict(self) -> dict:
        return {"artifactId": self.artifact_id, "name": self.name, "parts": self.parts}


@dataclass
class Task:
    id: str
    state: TaskState = TaskState.SUBMITTED
    history: List[str] = field(default_factory=list)
    artifacts: List[Artifact] = field(default_factory=list)
    error: str = ""
    steps: int = 0

    def __post_init__(self) -> None:
        if not self.history:
            self.history = [self.state.value]

    def transition(self, new: TaskState) -> "Task":
        """Move to ``new``; refuses to leave a terminal state."""
        if self.state in TERMINAL:
            raise ValueError(f"task {self.id} is terminal ({self.state.value}); cannot -> {new.value}")
        self.state = new
        self.history.append(new.value)
        return self

    def add_artifact(self, artifact: Artifact) -> Artifact:
        self.artifacts.append(artifact)
        return artifact

    def result_text(self) -> str:
        return self.artifacts[-1].text_value() if self.artifacts else ""

    def to_dict(self, *, inline_artifacts: bool = True) -> dict:
        """Serialise. With ``inline_artifacts=False`` only artifact refs are sent
        (by-ref delivery); the client fetches bodies via ``tasks/get``."""
        if inline_artifacts:
            arts = [a.to_dict() for a in self.artifacts]
        else:
            arts = [{"artifactId": a.artifact_id, "name": a.name} for a in self.artifacts]
        return {
            "id": self.id,
            "state": self.state.value,
            "history": list(self.history),
            "artifacts": arts,
            "error": self.error,
            "steps": self.steps,
            "result": self.result_text(),
        }


class TaskStore:
    """In-memory task registry (the default reference store)."""

    def __init__(self) -> None:
        self._tasks: Dict[str, Task] = {}

    def create(self, task_id: str = "") -> Task:
        tid = task_id or uuid.uuid4().hex[:12]
        task = Task(id=tid)
        self._tasks[tid] = task
        return task

    def get(self, task_id: str) -> Optional[Task]:
        return self._tasks.get(task_id)

    def __len__(self) -> int:
        return len(self._tasks)
