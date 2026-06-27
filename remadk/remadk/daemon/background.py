"""Background daemon — off-hot-path post-work jobs (default OFF).

Some post-run work (chiefly auto-skill-gen — distilling a reusable skill from a
successful complex run) doesn't need to block the response. When
``allow_background`` is enabled, the daemon runs those jobs off the request path;
when it is **OFF (the default)**, :meth:`submit` is a no-op so nothing runs in the
background unless the operator opted in.

It is a thin async work queue with zero external deps:

- ``submit(job)`` — enqueue a coroutine factory (skipped when disabled).
- ``submit_skillgen(episode, autogen, registry)`` — convenience for the common
  auto-skill-gen job.
- ``await drain()`` — run everything currently queued (deterministic; tests).
- ``start()`` / ``await stop()`` — background worker draining continuously.

Jobs are fail-open: one job raising never kills the worker or other jobs (matches
the inline-autogen contract — distillation never breaks a run). Because each job
runs a Master via the normal entrypoints, checkpoint/durable-resume applies
unchanged.
"""

from __future__ import annotations

import asyncio
from typing import Any, Awaitable, Callable, List, Optional

from ..memory.base import Episode
from ..skills.autogen import SkillAutogen
from ..skills.registry import Skill, SkillRegistry

# A job is a zero-arg coroutine factory so it is only started when the worker
# picks it up (not at submit time).
Job = Callable[[], Awaitable[Any]]


class BackgroundDaemon:
    """Default-OFF background runtime for post-work jobs."""

    def __init__(self, *, enabled: bool = False) -> None:
        self.enabled = enabled
        self._queue: "asyncio.Queue[Job]" = asyncio.Queue()
        self._worker: Optional[asyncio.Task[None]] = None
        self._running = False

    def submit(self, job: Job) -> bool:
        """Enqueue a post-work job. No-op (returns False) when disabled."""
        if not self.enabled:
            return False
        self._queue.put_nowait(job)
        return True

    def submit_skillgen(
        self, episode: Episode, autogen: SkillAutogen, registry: SkillRegistry
    ) -> bool:
        """Queue an auto-skill-gen job: distil + register a skill from ``episode``."""

        async def _job() -> Optional[Skill]:
            # autogen is sync (model.invoke); offload so a slow model can't block
            # the worker's event loop on the only thread.
            return await asyncio.to_thread(autogen.maybe_generate, episode, registry)

        return self.submit(_job)

    async def drain(self) -> List[Any]:
        """Run every job currently queued, in order. Fail-open per job."""
        results: List[Any] = []
        while not self._queue.empty():
            job = self._queue.get_nowait()
            try:
                results.append(await job())
            except Exception:  # noqa: BLE001 — a post-work job never breaks others
                results.append(None)
            finally:
                self._queue.task_done()
        return results

    def start(self) -> None:
        """Spawn the continuous worker (no-op when disabled or already running)."""
        if not self.enabled or self._running:
            return
        self._running = True
        self._worker = asyncio.ensure_future(self._run())

    async def _run(self) -> None:
        while self._running:
            job = await self._queue.get()
            try:
                await job()
            except Exception:  # noqa: BLE001 — fail-open
                pass
            finally:
                self._queue.task_done()

    async def stop(self) -> None:
        """Stop the worker after the queue is drained."""
        if self._worker is None:
            return
        await self._queue.join()
        self._running = False
        self._worker.cancel()
        try:
            await self._worker
        except (asyncio.CancelledError, Exception):  # noqa: BLE001
            pass
        self._worker = None

    @property
    def pending(self) -> int:
        return self._queue.qsize()
