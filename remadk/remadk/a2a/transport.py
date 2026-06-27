"""A2A transports — how a client reaches a server.

Two are provided: :class:`InProcessTransport` (zero network — calls the server
object directly, used for tests and same-process peers) and :class:`HTTPTransport`
(opt-in, needs the ``a2a`` extra). Both expose the same async ``send(method,
params) -> result`` so the client and ``RemoteAgent`` are transport-blind.
"""

from __future__ import annotations

import asyncio
from typing import Any, Dict


def run_sync(coro: Any) -> Any:
    """Run a coroutine from sync code, even when a loop is already running.

    The delegation path is synchronous but executes *inside* the master's running
    event loop (graph ``astream``). ``asyncio.run`` would raise there, so when a
    loop is live we drive the coroutine on a worker thread with its own loop.
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)

    import threading

    box: Dict[str, Any] = {}

    def _worker() -> None:
        box["v"] = asyncio.run(coro)

    t = threading.Thread(target=_worker)
    t.start()
    t.join()
    if "err" in box:
        raise box["err"]
    return box["v"]


class InProcessTransport:
    """Calls an :class:`~remadk.a2a.server.A2AServer` directly — no serialization."""

    def __init__(self, server: Any) -> None:
        self.server = server

    async def send(self, method: str, params: Dict[str, Any]) -> dict:
        return await self.server.handle(method, params)


class HTTPTransport:
    """JSON-RPC over HTTP. Needs ``httpx`` (``uv add 'remadk[a2a]'``)."""

    def __init__(self, base_url: str) -> None:
        try:
            import httpx  # noqa: F401
        except ImportError as exc:  # pragma: no cover - exercised only without extra
            raise ImportError(
                "HTTPTransport needs the 'a2a' extra. Install with: uv add 'remadk[a2a]'"
            ) from exc
        self.base_url = base_url.rstrip("/")
        self._rpc_id = 0

    async def send(self, method: str, params: Dict[str, Any]) -> dict:
        import httpx

        self._rpc_id += 1
        payload = {"jsonrpc": "2.0", "id": self._rpc_id, "method": method, "params": params}
        async with httpx.AsyncClient() as client:
            resp = await client.post(self.base_url + "/", json=payload, timeout=120.0)
            resp.raise_for_status()
            body = resp.json()
        if "error" in body and body["error"]:
            err = body["error"]
            raise RuntimeError(f"A2A error {err.get('code')}: {err.get('message')}")
        return body.get("result", {})
