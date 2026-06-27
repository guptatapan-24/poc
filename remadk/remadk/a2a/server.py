"""A2A server — expose a Master as a remote A2A peer.

Transport-agnostic core: :meth:`A2AServer.handle` dispatches A2A JSON-RPC methods
(``agent/card``, ``message/send``, ``tasks/get``, ``tasks/cancel``) and drives the
task lifecycle. The same Master runtime that runs in-process runs here — A2A only
wraps it. An optional pure-ASGI adapter (:mod:`remadk.a2a.asgi`) puts it on HTTP
with no web-framework dependency.
"""

from __future__ import annotations

from typing import Any, Dict

from ..runner import run_master_result
from .card import build_agent_card
from .task import Artifact, Task, TaskState, TaskStore


class A2AError(Exception):
    """JSON-RPC-style error with a numeric code."""

    def __init__(self, message: str, code: int = -32600) -> None:
        super().__init__(message)
        self.code = code


def _message_text(params: Dict[str, Any]) -> str:
    """Extract plain text from an A2A message param (``kind`` or legacy ``type``)."""
    msg = params.get("message") or {}
    parts = msg.get("parts") or []
    texts = [
        p.get("text", "")
        for p in parts
        if isinstance(p, dict) and (p.get("kind") == "text" or p.get("type") == "text")
    ]
    return " ".join(t for t in texts if t).strip()


class A2AServer:
    def __init__(self, master: Any, *, url: str = "", version: str = "0.1.0") -> None:
        self.master = master
        self.card = build_agent_card(master, url=url, version=version)
        self.tasks = TaskStore()

    # --- discovery ---------------------------------------------------------
    def agent_card(self) -> dict:
        return self.card.to_dict()

    # --- JSON-RPC dispatch -------------------------------------------------
    async def handle(self, method: str, params: Dict[str, Any]) -> dict:
        if method in ("agent/card", "agent/authenticatedExtendedCard"):
            return self.agent_card()
        if method in ("message/send", "tasks/send"):
            return await self._send(params)
        if method == "tasks/get":
            return self._get(params)
        if method == "tasks/cancel":
            return self._cancel(params)
        raise A2AError(f"method not found: {method}", code=-32601)

    # --- handlers ----------------------------------------------------------
    async def _send(self, params: Dict[str, Any]) -> dict:
        text = _message_text(params)
        if not text:
            raise A2AError("message has no text part", code=-32602)
        inline = bool(params.get("inlineArtifacts", True))
        task = self.tasks.create(params.get("taskId", ""))
        task.transition(TaskState.WORKING)
        try:
            res = await run_master_result(self.master, text, thread_id=task.id)
        except Exception as exc:  # noqa: BLE001 — surface as a failed task, not a crash
            task.error = str(exc)
            task.transition(TaskState.FAILED)
            return task.to_dict(inline_artifacts=inline)
        task.steps = int((res.get("state") or {}).get("steps", 0))
        task.add_artifact(Artifact.text("result", res.get("text", "")))
        task.transition(TaskState.COMPLETED)
        return task.to_dict(inline_artifacts=inline)

    def _get(self, params: Dict[str, Any]) -> dict:
        task = self._require_task(params)
        return task.to_dict(inline_artifacts=True)

    def _cancel(self, params: Dict[str, Any]) -> dict:
        task = self._require_task(params)
        if task.state not in (TaskState.SUBMITTED, TaskState.WORKING):
            return task.to_dict()  # already terminal — cancel is a no-op
        task.transition(TaskState.CANCELED)
        return task.to_dict()

    def _require_task(self, params: Dict[str, Any]) -> Task:
        tid = params.get("id") or params.get("taskId") or ""
        task = self.tasks.get(tid)
        if task is None:
            raise A2AError(f"task not found: {tid}", code=-32001)
        return task
