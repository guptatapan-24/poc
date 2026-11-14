"""Control-flow and configuration errors. The first three must pass through self-heal untouched."""

from __future__ import annotations


class RunStopped(Exception):
    """A person or the kill switch stopped the run."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class LimitExceeded(Exception):
    """A limit from the spec was reached. kind: limit_steps, limit_time, limit_spend, limit_spend_unpriced, limit_turns, end_date."""

    def __init__(self, kind: str, detail: str) -> None:
        super().__init__(detail)
        self.kind = kind


class RunPaused(Exception):
    """The run cannot go on until someone acts: holder removed, human token expired."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class Stalled(Exception):
    """The watchdog saw no progress for `stall_seconds`."""


class ConfigError(Exception):
    """The spec or the environment is not usable. The message is written for the person who must fix it."""


class AuthError(Exception):
    """A credential was rejected. `reason` is safe to show; details stay out of it."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason
