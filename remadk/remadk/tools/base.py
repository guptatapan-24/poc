"""Tool contract — generic, provider-neutral.

A :class:`RemTool` is self-describing (name + description + JSON-schema params)
and runs against a shared :class:`ToolContext`. The model sees the schema
(exported in OpenAI function-call shape, which ``bind_tools`` normalises across
providers); the loop executes the tool and feeds the :class:`ToolResult` back as
an observation.

The ``@tool`` decorator infers a JSON schema from the function signature/type
hints so most tools are a one-liner.
"""

from __future__ import annotations

import inspect
import logging
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, get_args, get_origin

logger = logging.getLogger("remadk.tools")


@dataclass
class ToolContext:
    """Shared state handed to every tool invocation in a run.

    Generic by design (no sandbox/Django coupling). ``runtime`` is a free-form
    scratch dict shared between tools for one run; the control flags
    (``finished``/``pending_question``) let tools steer the loop.
    """

    emit: Callable[[Dict[str, Any]], None] = lambda ev: None
    runtime: Dict[str, Any] = field(default_factory=dict)
    # Optional bindings a host may attach (sandbox, project id, skills, …).
    extras: Dict[str, Any] = field(default_factory=dict)
    # Loop control, set by builtin tools.
    pending_question: Optional[Dict[str, Any]] = None
    finished: bool = False
    final_summary: str = ""


@dataclass
class ToolResult:
    ok: bool
    content: str  # observation text returned to the model
    meta: Dict[str, Any] = field(default_factory=dict)

    @classmethod
    def success(cls, content: str, **meta: Any) -> "ToolResult":
        return cls(True, content, meta)

    @classmethod
    def error(cls, content: str, **meta: Any) -> "ToolResult":
        return cls(False, content, meta)


_PY_TO_JSON = {
    str: "string",
    int: "integer",
    float: "number",
    bool: "boolean",
    list: "array",
    dict: "object",
}


def _json_type(annotation: Any) -> Dict[str, Any]:
    """Map a Python annotation to a (loose) JSON-schema fragment."""
    if annotation is inspect.Parameter.empty:
        return {"type": "string"}
    origin = get_origin(annotation)
    if origin in (list, List):
        args = get_args(annotation)
        item = _json_type(args[0]) if args else {"type": "string"}
        return {"type": "array", "items": item}
    if origin in (dict, Dict):
        return {"type": "object"}
    # Optional[X] / Union -> first concrete arg
    if origin is not None and get_args(annotation):
        for arg in get_args(annotation):
            if arg is not type(None):  # noqa: E721
                return _json_type(arg)
    return {"type": _PY_TO_JSON.get(annotation, "string")}


def _infer_schema(func: Callable) -> Dict[str, Any]:
    """Build a JSON-schema object from a function signature (skips ``ctx``)."""
    sig = inspect.signature(func)
    props: Dict[str, Any] = {}
    required: List[str] = []
    for name, param in sig.parameters.items():
        if name in ("ctx", "self") or param.kind in (
            inspect.Parameter.VAR_POSITIONAL,
            inspect.Parameter.VAR_KEYWORD,
        ):
            continue
        props[name] = _json_type(param.annotation)
        if param.default is inspect.Parameter.empty:
            required.append(name)
    schema: Dict[str, Any] = {"type": "object", "properties": props}
    if required:
        schema["required"] = required
    return schema


class RemTool:
    """A callable tool with a name, description and JSON-schema parameters."""

    def __init__(
        self,
        func: Callable[..., Any],
        *,
        name: str,
        description: str,
        parameters: Dict[str, Any],
        takes_ctx: bool,
    ) -> None:
        self.func = func
        self.name = name
        self.description = description
        self.parameters = parameters
        self._takes_ctx = takes_ctx

    def to_openai_schema(self) -> Dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }

    def invoke(self, ctx: ToolContext, args: Dict[str, Any]) -> ToolResult:
        """Run the tool. Any error becomes an observation, never a crash."""
        try:
            call_args = dict(args or {})
            result = self.func(ctx, **call_args) if self._takes_ctx else self.func(**call_args)
        except TypeError as exc:
            return ToolResult.error(f"Bad arguments for {self.name}: {exc}")
        except Exception as exc:  # noqa: BLE001 — a tool error must not kill the loop
            logger.exception("Tool %s failed", self.name)
            return ToolResult.error(f"{self.name} failed: {exc}")
        if isinstance(result, ToolResult):
            return result
        return ToolResult.success("" if result is None else str(result))


def tool(
    _func: Optional[Callable] = None,
    *,
    name: Optional[str] = None,
    description: Optional[str] = None,
    parameters: Optional[Dict[str, Any]] = None,
) -> Any:
    """Decorator turning a function into a :class:`RemTool`.

    The first parameter may be ``ctx: ToolContext`` (auto-detected and injected);
    remaining params become the tool schema. Usage::

        @tool
        def add(ctx, a: int, b: int) -> str:
            return str(a + b)
    """

    def wrap(func: Callable) -> RemTool:
        sig = inspect.signature(func)
        first = next(iter(sig.parameters), None)
        takes_ctx = first == "ctx"
        return RemTool(
            func,
            name=name or func.__name__,
            description=description or (inspect.getdoc(func) or "").split("\n")[0],
            parameters=parameters or _infer_schema(func),
            takes_ctx=takes_ctx,
        )

    return wrap if _func is None else wrap(_func)
