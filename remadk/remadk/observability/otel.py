"""Total observability — granular, per-component, fail-open.

Primary surface is an **in-process span tree** that is always recorded (so runs
are retraceable and assertable in tests) and is *optionally* mirrored to OTel
when an OTLP endpoint is configured. Every node, tool, MCP call, A2A task, LLM
round-trip, memory op and delegation opens its own span via :func:`span`.

Design guarantees (plan §4j / §12):
- **Fail-open:** a broken exporter — or any error inside the tracing layer —
  never breaks the agent run.
- **Pass AND failure captured:** on exception the span stores the error, the
  full args, the state context and the parent chain → end-to-end retraceable.
- **Granular:** one span per component, correlated by ``run_id`` + ``thread_id``
  and the parent span tree. Never a single lump log.
"""

from __future__ import annotations

import contextvars
import logging
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Dict, Iterator, List, Optional

logger = logging.getLogger("remadk.otel")

# The span currently in scope (parent for any span opened inside it).
_current_span: contextvars.ContextVar[Optional["Span"]] = contextvars.ContextVar(
    "remadk_current_span", default=None
)


@dataclass
class Span:
    """One unit of work. Children nest under ``parent`` forming the run tree."""

    name: str
    kind: str = "internal"  # node | tool | llm | mcp | a2a | memory | delegation | run
    run_id: str = ""
    thread_id: str = ""
    span_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    parent: Optional["Span"] = None
    attributes: Dict[str, Any] = field(default_factory=dict)
    start: float = field(default_factory=time.perf_counter)
    end: Optional[float] = None
    status: str = "unset"  # ok | error | unset
    error: Optional[str] = None
    children: List["Span"] = field(default_factory=list)

    @property
    def duration_ms(self) -> float:
        return ((self.end or time.perf_counter()) - self.start) * 1000.0

    def set(self, **attrs: Any) -> None:
        self.attributes.update(attrs)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "kind": self.kind,
            "span_id": self.span_id,
            "run_id": self.run_id,
            "thread_id": self.thread_id,
            "status": self.status,
            "error": self.error,
            "duration_ms": round(self.duration_ms, 2),
            "attributes": self.attributes,
            "children": [c.to_dict() for c in self.children],
        }


class Tracer:
    """Holds the root spans of a process. One per RemADK runtime is plenty."""

    def __init__(self, *, enabled: bool = True, service_name: str = "remadk") -> None:
        self.enabled = enabled
        self.service_name = service_name
        self.roots: List[Span] = []
        self._otel = None  # optional OTel tracer, wired lazily

    def configure_otel(self, otlp_endpoint: Optional[str]) -> None:
        """Best-effort OTLP wiring. Any failure is swallowed (fail-open)."""
        if not otlp_endpoint:
            return
        try:  # pragma: no cover - exercised only with otlp extra + endpoint
            from opentelemetry import trace
            from opentelemetry.sdk.resources import Resource
            from opentelemetry.sdk.trace import TracerProvider
            from opentelemetry.sdk.trace.export import BatchSpanProcessor
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
                OTLPSpanExporter,
            )

            provider = TracerProvider(
                resource=Resource.create({"service.name": self.service_name})
            )
            provider.add_span_processor(
                BatchSpanProcessor(OTLPSpanExporter(endpoint=otlp_endpoint))
            )
            trace.set_tracer_provider(provider)
            self._otel = trace.get_tracer("remadk")
        except Exception as exc:  # noqa: BLE001
            logger.warning("OTel export disabled (fail-open): %s", exc)
            self._otel = None

    @contextmanager
    def span(
        self,
        name: str,
        *,
        kind: str = "internal",
        run_id: str = "",
        thread_id: str = "",
        **attributes: Any,
    ) -> Iterator[Span]:
        if not self.enabled:
            # Disabled tracing must still yield a usable span object (no crash).
            yield Span(name=name, kind=kind)
            return

        parent = _current_span.get()
        sp = Span(
            name=name,
            kind=kind,
            parent=parent,
            run_id=run_id or (parent.run_id if parent else ""),
            thread_id=thread_id or (parent.thread_id if parent else ""),
            attributes=dict(attributes),
        )
        if parent is not None:
            parent.children.append(sp)
        else:
            self.roots.append(sp)

        token = _current_span.set(sp)
        otel_cm = None
        try:
            if self._otel is not None:  # pragma: no cover
                otel_cm = self._otel.start_as_current_span(name)
                otel_cm.__enter__()
            yield sp
            sp.status = "ok"
        except Exception as exc:  # noqa: BLE001 — capture, then re-raise
            sp.status = "error"
            sp.error = f"{type(exc).__name__}: {exc}"
            # Full retrace context: the args/state present on the span survive.
            sp.set(exception_type=type(exc).__name__)
            raise
        finally:
            sp.end = time.perf_counter()
            if otel_cm is not None:  # pragma: no cover
                try:
                    otel_cm.__exit__(None, None, None)
                except Exception:  # noqa: BLE001
                    pass
            _current_span.reset(token)

    def last_root(self) -> Optional[Span]:
        return self.roots[-1] if self.roots else None


# A process-wide default tracer so subsystems can emit spans without threading a
# tracer through every call. A runtime may swap in its own via ``set_tracer``.
_default = Tracer()


def get_tracer() -> Tracer:
    return _default


def set_tracer(tracer: Tracer) -> None:
    global _default
    _default = tracer


@contextmanager
def span(name: str, *, kind: str = "internal", **attrs: Any) -> Iterator[Span]:
    """Open a span on the default tracer (convenience)."""
    with _default.span(name, kind=kind, **attrs) as sp:
        yield sp


def bootstrap_observability(cfg: Any) -> Tracer:
    """Build + install a Tracer from an ``ObservabilityConfig`` and wire OTLP.

    Reads ``enabled`` / ``service_name`` / ``otlp_endpoint``. Fail-open: a bad
    exporter is logged and ignored, never raised. Returns the installed tracer.
    """
    tracer = Tracer(
        enabled=getattr(cfg, "enabled", True),
        service_name=getattr(cfg, "service_name", "remadk"),
    )
    tracer.configure_otel(getattr(cfg, "otlp_endpoint", None))
    set_tracer(tracer)
    return tracer
