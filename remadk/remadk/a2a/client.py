"""A2A client + ``RemoteAgent`` — consume a remote A2A peer.

:class:`A2AClient` is the thin async caller (card / send / get / cancel) over any
transport. :class:`RemoteAgent` adapts a remote peer into a local
:class:`~remadk.agent.base.Agent`, so a Master can register it as a sub-agent and
delegate to it through the **same** ``delegate_to_<name>`` path as an in-process
sub-agent — the Master never knows the worker is remote.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from ..agent.base import Agent
from ..tools.base import ToolContext
from .transport import InProcessTransport, run_sync


class A2AClient:
    def __init__(self, transport: Any) -> None:
        self.transport = transport

    @classmethod
    def in_process(cls, server: Any) -> "A2AClient":
        return cls(InProcessTransport(server))

    async def agent_card(self) -> dict:
        return await self.transport.send("agent/card", {})

    async def send_task(self, text: str, *, task_id: str = "", inline: bool = True) -> dict:
        params: Dict[str, Any] = {
            "message": {"role": "user", "parts": [{"kind": "text", "text": text}]},
            "inlineArtifacts": inline,
        }
        if task_id:
            params["taskId"] = task_id
        return await self.transport.send("message/send", params)

    async def get_task(self, task_id: str) -> dict:
        return await self.transport.send("tasks/get", {"id": task_id})

    async def cancel_task(self, task_id: str) -> dict:
        return await self.transport.send("tasks/cancel", {"id": task_id})


class RemoteAgent(Agent):
    """A remote A2A peer dressed as a sub-agent.

    Overrides ``invoke``/``ainvoke`` to round-trip a Task to the peer instead of
    running a local graph; the returned dict carries ``final_summary`` so
    ``result_text`` (and thus the delegation fold-back) reads it transparently.
    """

    def __init__(self, name: str, client: A2AClient, *, card: Optional[dict] = None) -> None:
        super().__init__(name)
        self.client = client
        self.card = card

    @classmethod
    def from_server(cls, name: str, server: Any) -> "RemoteAgent":
        return cls(name, A2AClient.in_process(server))

    def _state_from_task(self, task: dict) -> dict:
        return {
            "final_summary": task.get("result", ""),
            "messages": [],
            "steps": task.get("steps", 0),
            "a2a_task": task,
            "finished": task.get("state") == "completed",
        }

    async def ainvoke(self, user_input: Any, **kw: Any) -> dict:  # type: ignore[override]
        text = self._goal_of(user_input)
        task = await self.client.send_task(text)
        self._emit(kw.get("ctx"), task)
        return self._state_from_task(task)

    def invoke(self, user_input: Any, **kw: Any) -> dict:  # type: ignore[override]
        text = self._goal_of(user_input)
        task = run_sync(self.client.send_task(text))
        self._emit(kw.get("ctx"), task)
        return self._state_from_task(task)

    def _emit(self, ctx: Optional[ToolContext], task: dict) -> None:
        if ctx is not None:
            ctx.emit({"type": "a2a_task", "agent": self.name, "state": task.get("state")})
