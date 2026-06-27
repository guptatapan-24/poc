"""Observability — fail-open span tree + optional OTLP export."""

from .otel import Span, Tracer, bootstrap_observability, get_tracer, set_tracer, span

__all__ = ["Span", "Tracer", "get_tracer", "set_tracer", "span", "bootstrap_observability"]
