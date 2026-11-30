"""WebSocket fan-out of live events to dashboard clients."""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from fastapi import WebSocket

log = logging.getLogger("marketops.ws")


class Hub:
    def __init__(self) -> None:
        self.clients: set[WebSocket] = set()

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        self.clients.add(ws)

    def disconnect(self, ws: WebSocket) -> None:
        self.clients.discard(ws)

    async def broadcast(self, message: dict[str, Any]) -> None:
        if not self.clients:
            return
        text = json.dumps(message, default=str)
        dead = []
        results = await asyncio.gather(*(c.send_text(text) for c in list(self.clients)), return_exceptions=True)
        for client, r in zip(list(self.clients), results):
            if isinstance(r, Exception):
                dead.append(client)
        for c in dead:
            self.disconnect(c)
