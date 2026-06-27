"""Generic LLM credential layer (``REM_AI_*``).

Resolves a typed :class:`ResolvedModel` for a requested capability *level*
(``high``/``mid``/``low``) from a :class:`CredentialsConfig`. The engine is
deduced (base_url/custom -> ``openai_compatible``; explicit override wins) so
Ollama / vLLM / TGI / OpenRouter are all handled via the openai-compatible path
with no special casing.

A :class:`CredentialResolver` Protocol is the pluggable hook: VibeCoder later
injects its own resolver wrapping ``resolve_ai_execution`` without RemADK
depending on Django.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Protocol, runtime_checkable

from ..config.models import CredentialsConfig, ModelLevel

# Sensible per-provider tier defaults, used only when the config leaves a tier
# unset. Mirrors VibeCoder's DEFAULT_TIER_MODELS idea, provider-generic.
DEFAULT_TIER_MODELS: dict[str, dict[str, str]] = {
    "anthropic": {
        "high": "claude-opus-4-8",
        "mid": "claude-sonnet-4-6",
        "low": "claude-haiku-4-5-20251001",
    },
    "openai": {"high": "gpt-4o", "mid": "gpt-4o-mini", "low": "gpt-4o-mini"},
    "google": {
        "high": "gemini-1.5-pro",
        "mid": "gemini-1.5-flash",
        "low": "gemini-1.5-flash-8b",
    },
    "groq": {
        "high": "llama-3.3-70b-versatile",
        "mid": "llama-3.1-8b-instant",
        "low": "llama-3.1-8b-instant",
    },
}


@dataclass(frozen=True)
class ResolvedModel:
    """Everything the factory needs to build a chat client."""

    model: str
    provider: str
    engine: str
    level: ModelLevel
    api_key: Optional[str] = None
    base_url: Optional[str] = None
    temperature: Optional[float] = None  # None = omit (modern models reject it)
    streaming: bool = True


@runtime_checkable
class CredentialResolver(Protocol):
    """Pluggable hook: produce a ResolvedModel for a capability level."""

    def resolve(self, level: Optional[ModelLevel] = None) -> ResolvedModel: ...


def deduce_engine(provider: str, base_url: Optional[str], explicit: Optional[str]) -> str:
    """Pick the client engine. Explicit override wins; else deduce."""
    if explicit:
        return explicit
    provider = (provider or "").lower()
    if provider in ("vllm",):
        return "vllm"
    # A custom base_url, or the generic provider, always means openai-compatible.
    if base_url or provider in ("openai_compatible", "openrouter", "ollama", "tgi", "custom"):
        return "openai_compatible"
    if provider in ("anthropic", "openai", "google", "groq"):
        return provider
    # Unknown provider with no base_url -> safest generic path.
    return "openai_compatible"


class ConfigResolver:
    """Default resolver: reads a :class:`CredentialsConfig`.

    Tier selection: an explicit ``REM_AI_MODEL`` (``creds.model``) pins one model
    for all levels. Otherwise the requested level's tier is used, falling back
    ``low -> mid -> high`` then to :data:`DEFAULT_TIER_MODELS`.
    """

    def __init__(self, creds: CredentialsConfig) -> None:
        self._c = creds

    def _tier_model(self, level: ModelLevel) -> str:
        c = self._c
        if c.model:  # single pinned model overrides tiers
            return c.model
        tiers = {"high": c.model_high, "mid": c.model_mid, "low": c.model_low}
        # Requested level first, then graceful fallback across tiers.
        order = {
            "high": ["high", "mid", "low"],
            "mid": ["mid", "high", "low"],
            "low": ["low", "mid", "high"],
        }[level]
        for lv in order:
            if tiers[lv]:
                return tiers[lv]  # type: ignore[return-value]
        # Nothing configured — fall back to provider defaults.
        defaults = DEFAULT_TIER_MODELS.get(c.provider.lower())
        if defaults:
            return defaults.get(level) or defaults["mid"]
        raise ValueError(
            "No model configured: set REM_AI_MODEL or a tier (REM_AI_MODEL_*), "
            f"or use a known provider (have provider={c.provider!r})."
        )

    def resolve(self, level: Optional[ModelLevel] = None) -> ResolvedModel:
        c = self._c
        lvl: ModelLevel = level or c.default_level
        model = self._tier_model(lvl)
        engine = deduce_engine(c.provider, c.base_url, c.engine)
        return ResolvedModel(
            model=model,
            provider=c.provider,
            engine=engine,
            level=lvl,
            api_key=c.api_key,
            base_url=c.base_url,
            temperature=c.temperature,
            streaming=c.streaming,
        )


class EnvResolver(ConfigResolver):
    """Resolver seeded straight from the environment (``REM_AI_*``).

    Convenience for the zero-config path in the public API — equivalent to
    ``ConfigResolver(load_config().credentials)`` but importable on its own.
    """

    def __init__(self, environ: Optional[dict] = None) -> None:
        from ..config.loader import load_config

        super().__init__(load_config(environ=environ).credentials)
