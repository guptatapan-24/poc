import pytest

from remadk.config.models import CredentialsConfig
from remadk.models import ConfigResolver, deduce_engine, openrouter_credentials
from remadk.models.resolver import DEFAULT_TIER_MODELS


def test_tier_fallback_high_to_low():
    r = ConfigResolver(CredentialsConfig(provider="anthropic", model_low="c-low")).resolve("high")
    assert r.model == "c-low"
    assert r.engine == "anthropic"


def test_provider_defaults_when_unset():
    r = ConfigResolver(CredentialsConfig(provider="openai")).resolve("mid")
    assert r.model == DEFAULT_TIER_MODELS["openai"]["mid"]


def test_pinned_model_overrides_tiers():
    r = ConfigResolver(CredentialsConfig(model="pin", model_high="h")).resolve("high")
    assert r.model == "pin"


def test_engine_deduction():
    assert deduce_engine("anthropic", None, None) == "anthropic"
    assert deduce_engine("anthropic", "http://x", None) == "openai_compatible"
    assert deduce_engine("ollama", None, None) == "openai_compatible"
    assert deduce_engine("anything", None, "vllm") == "vllm"  # explicit wins


def test_openrouter_preset():
    creds = openrouter_credentials("sk", model_mid="openai/gpt-4o-mini")
    r = ConfigResolver(creds).resolve("mid")
    assert r.engine == "openai_compatible"
    assert r.base_url.endswith("openrouter.ai/api/v1")
    assert r.model == "openai/gpt-4o-mini"


def test_no_model_configured_raises():
    with pytest.raises(ValueError):
        ConfigResolver(CredentialsConfig(provider="unknown-x")).resolve("mid")
