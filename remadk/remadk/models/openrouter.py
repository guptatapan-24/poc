"""OpenRouter preset — 200+ models via one key + base_url (openai-compatible path).

A single switch turns any RemADK credentials into an OpenRouter setup. No special
client: OpenRouter speaks the OpenAI API, so this rides the same factory path.
"""

from __future__ import annotations

from ..config.models import CredentialsConfig

OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"


def openrouter_credentials(
    api_key: str,
    *,
    model: str | None = None,
    model_high: str | None = None,
    model_mid: str | None = None,
    model_low: str | None = None,
) -> CredentialsConfig:
    """Build a :class:`CredentialsConfig` pointed at OpenRouter."""
    return CredentialsConfig(
        provider="openrouter",
        engine="openai_compatible",
        api_key=api_key,
        base_url=OPENROUTER_BASE_URL,
        model=model,
        model_high=model_high,
        model_mid=model_mid,
        model_low=model_low,
    )
