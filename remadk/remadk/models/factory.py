"""Build a LangChain chat client from a :class:`ResolvedModel`.

The loop is built ON LangGraph, so a "model" here is a LangChain
``BaseChatModel`` that supports ``bind_tools`` (which normalises tool-call
syntax across providers for free — no per-model parsers needed). Provider
clients are imported lazily so the core install stays light; a missing extra
yields a clear install hint rather than an ImportError deep in a run.
"""

from __future__ import annotations

from typing import Any, List, Optional

from .resolver import ResolvedModel

_INSTALL_HINT = {
    "anthropic": "uv add 'remadk[anthropic]'  (langchain-anthropic)",
    "openai": "uv add 'remadk[openai]'  (langchain-openai)",
    "openai_compatible": "uv add 'remadk[openai]'  (langchain-openai)",
    "vllm": "uv add 'remadk[openai]'  (langchain-openai)",
    "google": "uv add 'remadk[google]'  (langchain-google-genai)",
    "groq": "uv add 'remadk[groq]'  (langchain-groq)",
}


def _require(engine: str, module: str):
    try:
        return __import__(module, fromlist=["*"])
    except ImportError as exc:  # pragma: no cover - env-dependent
        hint = _INSTALL_HINT.get(engine, f"install {module}")
        raise ImportError(f"Provider '{engine}' needs an extra: {hint}") from exc


def build_chat_model(resolved: ResolvedModel) -> Any:
    """Return a LangChain ``BaseChatModel`` for ``resolved``."""
    engine = resolved.engine
    # Only send temperature when explicitly set — modern models reject it.
    common: dict[str, Any] = {"streaming": resolved.streaming}
    if resolved.temperature is not None:
        common["temperature"] = resolved.temperature

    if engine in ("openai_compatible", "vllm", "openai"):
        mod = _require(engine, "langchain_openai")
        kwargs: dict[str, Any] = {"model": resolved.model, **common}
        if resolved.api_key:
            kwargs["api_key"] = resolved.api_key
        if resolved.base_url:
            kwargs["base_url"] = resolved.base_url
        return mod.ChatOpenAI(**kwargs)

    if engine == "anthropic":
        mod = _require(engine, "langchain_anthropic")
        kwargs = {"model": resolved.model, **common}
        if resolved.api_key:
            kwargs["api_key"] = resolved.api_key
        return mod.ChatAnthropic(**kwargs)

    if engine == "google":
        mod = _require(engine, "langchain_google_genai")
        kwargs = {"model": resolved.model}
        if resolved.temperature is not None:
            kwargs["temperature"] = resolved.temperature
        if resolved.api_key:
            kwargs["google_api_key"] = resolved.api_key
        return mod.ChatGoogleGenerativeAI(**kwargs)

    if engine == "groq":
        mod = _require(engine, "langchain_groq")
        kwargs = {"model": resolved.model, **common}
        if resolved.api_key:
            kwargs["api_key"] = resolved.api_key
        return mod.ChatGroq(**kwargs)

    raise ValueError(f"Unknown engine: {engine!r}")


# ---------------------------------------------------------------------------
# Fake model — a real BaseChatModel for offline tests (no network, no keys).
# ---------------------------------------------------------------------------
def make_fake_chat_model(script: List[Any]) -> Any:
    """Build a scripted ``BaseChatModel`` returning ``script`` turns in order.

    Each ``script`` item is an ``AIMessage`` (optionally with ``tool_calls``).
    After the script is exhausted, the last message repeats. ``bind_tools`` is a
    no-op that returns self, so it drops straight into a LangGraph ToolNode loop.
    """
    from langchain_core.language_models.chat_models import BaseChatModel
    from langchain_core.messages import AIMessage
    from langchain_core.outputs import ChatGeneration, ChatResult

    class FakeChatModel(BaseChatModel):
        responses: List[Any] = script
        i: int = 0

        @property
        def _llm_type(self) -> str:
            return "remadk-fake"

        def bind_tools(self, tools, **kwargs):  # noqa: ANN001
            return self

        def _generate(self, messages, stop=None, run_manager=None, **kwargs):  # noqa: ANN001
            idx = min(self.i, len(self.responses) - 1)
            msg = self.responses[idx]
            if isinstance(msg, str):
                msg = AIMessage(content=msg)
            self.i += 1
            return ChatResult(generations=[ChatGeneration(message=msg)])

    return FakeChatModel()
