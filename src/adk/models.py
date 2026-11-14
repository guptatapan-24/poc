"""A spec's `model` to a chat model. Tiers (high, mid, low) or ids, through any compatible gateway, by env only."""

from __future__ import annotations

import os
from typing import Any

from langchain.chat_models import init_chat_model

from .auth import is_production
from .errors import ConfigError
from .testing import ScriptedModel

TIERS = ("high", "mid", "low")
#: Used only when no ADK_MODEL* variable is set. Override them to pin what you pay for.
DEFAULT_TIERS = {
    "anthropic": {"high": "claude-opus-5-5", "mid": "claude-sonnet-5-5", "low": "claude-haiku-5-5"},
    "openai": {"high": "gpt-5.5", "mid": "gpt-5.4", "low": "gpt-5.4-mini"},
}
KEY_ENV = {"anthropic": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY"}
HELP = ("No model is configured. Set ANTHROPIC_API_KEY or OPENAI_API_KEY, or set ADK_MODEL to a model id such as "
        "openai:some-model. Add OPENAI_BASE_URL or ANTHROPIC_BASE_URL to go through a gateway.")


def _provider_with_key() -> str | None:
    return next((p for p, env in KEY_ENV.items() if os.environ.get(env)), None)


def resolve_id(name: str) -> str:
    """A tier or id to `provider:model`, env first: ADK_MODEL_<TIER>, then ADK_MODEL, then the default table."""
    if name in TIERS:
        chosen = os.environ.get(f"ADK_MODEL_{name.upper()}") or os.environ.get("ADK_MODEL")
        if chosen:
            return resolve_id(chosen)
        provider = _provider_with_key()
        if not provider:
            raise ConfigError(HELP)
        return f"{provider}:{DEFAULT_TIERS[provider][name]}"
    if ":" in name:
        return name
    return f"{_provider_with_key() or 'openai'}:{name}"


def resolve_model(name: str, overrides: dict[str, Any] | None = None) -> Any:
    """`overrides` wins, by the spec's string: how tests and hosts inject a model object."""
    if overrides and name in overrides:
        return overrides[name]
    model_id = resolve_id(name)
    provider, _, model = model_id.partition(":")
    if provider == "scripted":  # the offline model: `scripted:first reply|second reply`, so a CLI run needs no key
        if is_production():
            raise ConfigError("The scripted model is for tests. ADK_ENV=production does not allow it.")
        return ScriptedModel(script=model.split("|"))
    kwargs: dict[str, Any] = {"max_retries": 0}  # self-heal retries; the SDK's own would multiply them
    if provider == "openai":
        base = os.environ.get("OPENAI_BASE_URL")
        if base:  # gateways speak chat completions, and may report the cost in a header
            kwargs |= {"base_url": base, "use_responses_api": False, "include_response_headers": True}
    elif provider == "anthropic" and os.environ.get("ANTHROPIC_BASE_URL"):
        kwargs["base_url"] = os.environ["ANTHROPIC_BASE_URL"]
    env = KEY_ENV.get(provider)
    if env and not os.environ.get(env):
        raise ConfigError(f"Model {model_id} needs the env var {env}. {HELP}")
    try:
        return init_chat_model(model_id, **kwargs)
    except (ImportError, ValueError) as e:
        raise ConfigError(f"Cannot build model {model_id}: {e}") from e
