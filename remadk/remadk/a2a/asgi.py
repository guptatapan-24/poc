"""Pure-ASGI adapter — serve an :class:`A2AServer` over HTTP, zero web deps.

``GET /.well-known/agent.json`` returns the Agent Card; ``POST /`` accepts an A2A
JSON-RPC request. It's a plain ASGI 3 callable, so it runs under any ASGI server
(uvicorn/hypercorn) **and** can be exercised directly in tests by calling it with
a scope + receive/send — no port bind, no extra dependency.
"""

from __future__ import annotations

import json
from typing import Any, Awaitable, Callable

from .card import WELL_KNOWN_PATH
from .server import A2AError, A2AServer


async def _read_body(receive: Callable[[], Awaitable[dict]]) -> bytes:
    chunks: list[bytes] = []
    while True:
        event = await receive()
        chunks.append(event.get("body", b"") or b"")
        if not event.get("more_body"):
            break
    return b"".join(chunks)


async def _send_json(send: Callable[[dict], Awaitable[None]], status: int, payload: Any) -> None:
    body = json.dumps(payload).encode("utf-8")
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [[b"content-type", b"application/json"]],
        }
    )
    await send({"type": "http.response.body", "body": body})


def make_asgi_app(server: A2AServer) -> Callable[..., Awaitable[None]]:
    async def app(scope: dict, receive: Callable, send: Callable) -> None:
        if scope.get("type") != "http":
            return
        path, method = scope.get("path", ""), scope.get("method", "GET")
        if method == "GET" and path == WELL_KNOWN_PATH:
            await _send_json(send, 200, server.agent_card())
            return
        if method == "POST":
            raw = await _read_body(receive)
            try:
                req = json.loads(raw or b"{}")
            except json.JSONDecodeError:
                await _send_json(send, 400, {"error": "invalid json"})
                return
            rid = req.get("id")
            try:
                result = await server.handle(req.get("method", ""), req.get("params") or {})
                await _send_json(send, 200, {"jsonrpc": "2.0", "id": rid, "result": result})
            except A2AError as exc:
                await _send_json(
                    send,
                    200,
                    {"jsonrpc": "2.0", "id": rid, "error": {"code": exc.code, "message": str(exc)}},
                )
            return
        await _send_json(send, 404, {"error": "not found"})

    return app
