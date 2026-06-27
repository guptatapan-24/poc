"""Credential + LLM client layer (generic ``REM_AI_*``)."""

from .caching import cacheable_system, is_cacheable
from .discovery import list_models
from .factory import build_chat_model, make_fake_chat_model
from .openrouter import openrouter_credentials
from .resolver import (
    ConfigResolver,
    CredentialResolver,
    DEFAULT_TIER_MODELS,
    EnvResolver,
    ResolvedModel,
    deduce_engine,
)

__all__ = [
    "ResolvedModel",
    "CredentialResolver",
    "ConfigResolver",
    "EnvResolver",
    "DEFAULT_TIER_MODELS",
    "deduce_engine",
    "build_chat_model",
    "make_fake_chat_model",
    "openrouter_credentials",
    "list_models",
    "cacheable_system",
    "is_cacheable",
]
