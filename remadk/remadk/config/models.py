"""Typed RemADK configuration (Pydantic v2).

One typed config object covers credentials, memory, storage, observability,
loop/chain behaviour and feature flags. It is produced by ``config.loader`` from
three interchangeable sources with precedence **object > file > env** so the user
is never forced to juggle many env vars — see ``config/sources.py``.

Every subsystem reads from a ``RemADKConfig`` instance; no module reaches into
``os.environ`` directly.
"""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field

LoopMode = Literal["loop", "single_shot", "chain"]
ModelLevel = Literal["high", "mid", "low"]


class CredentialsConfig(BaseModel):
    """Generic LLM credential layer (``REM_AI_*``)."""

    provider: str = "openai_compatible"
    api_key: Optional[str] = None
    base_url: Optional[str] = None
    # Engine is normally deduced (base_url/custom -> openai_compatible). Explicit
    # override wins when set.
    engine: Optional[str] = None

    # Single model OR a cheap/strong tier split. Tiered wins when any tier is set.
    model: Optional[str] = None
    model_high: Optional[str] = None
    model_mid: Optional[str] = None
    model_low: Optional[str] = None
    default_level: ModelLevel = "mid"

    # None = don't send temperature (modern models deprecate/reject it). Set
    # REM_AI_TEMPERATURE to opt in.
    temperature: Optional[float] = None
    streaming: bool = True


class MemoryConfig(BaseModel):
    enabled: bool = True
    # short = compaction window, long = KV facts, episodic = task-record vector store
    kind: Literal["none", "short", "long", "episodic"] = "short"
    max_context_tokens: int = 24_000


class StorageConfig(BaseModel):
    # local = SQLite + filesystem + in-memory (zero external services)
    backend: Literal["local", "postgres", "memory"] = "local"
    url: Optional[str] = None
    path: str = ".remadk"


class ObservabilityConfig(BaseModel):
    enabled: bool = True
    service_name: str = "remadk"
    # OTLP endpoint; when unset, spans stay in-process (still fail-open).
    otlp_endpoint: Optional[str] = None
    usage_metrics: bool = True


class LoopConfig(BaseModel):
    mode: LoopMode = "loop"
    max_steps: int = 24
    # Hard cap on model round-trips per run regardless of mode (defence in depth).
    loop_call_cap: int = 50
    # Abort if N consecutive steps make no tool progress.
    no_progress_limit: int = 3


class FeatureFlags(BaseModel):
    vision_supported: bool = False
    image_gen: bool = False
    allow_background: bool = False
    a2a: bool = False
    reflection: bool = False


class AgentConfig(BaseModel):
    """Per-(sub)agent override surface. Fields left None inherit the root config."""

    name: str
    loop: LoopConfig = Field(default_factory=LoopConfig)
    model_level: Optional[ModelLevel] = None
    reflection: bool = False


class RemADKConfig(BaseModel):
    """The single validated config every subsystem consumes."""

    credentials: CredentialsConfig = Field(default_factory=CredentialsConfig)
    memory: MemoryConfig = Field(default_factory=MemoryConfig)
    storage: StorageConfig = Field(default_factory=StorageConfig)
    observability: ObservabilityConfig = Field(default_factory=ObservabilityConfig)
    loop: LoopConfig = Field(default_factory=LoopConfig)
    features: FeatureFlags = Field(default_factory=FeatureFlags)

    model_config = {"extra": "forbid"}
