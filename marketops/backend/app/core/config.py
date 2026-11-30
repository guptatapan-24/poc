"""Application settings, read from the environment (and an optional .env file). No secrets live in code."""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=(".env", "../.env", "../../.env"), env_prefix="", extra="ignore")

    environment: str = Field("development", alias="MARKETOPS_ENV")
    database_url: str = Field("postgresql+asyncpg://marketops:marketops@localhost:5432/marketops", alias="DATABASE_URL")
    kafka_bootstrap: str = Field("localhost:19092", alias="KAFKA_BOOTSTRAP_SERVERS")
    topic_partitions: int = Field(3, alias="KAFKA_TOPIC_PARTITIONS")

    # LLM: "live" uses the model the ADK resolves from ADK_MODEL / ANTHROPIC_API_KEY / OPENAI_API_KEY;
    # "offline" plugs a deterministic rule-based chat model into the same ADK graph; "auto" picks live when a key is set.
    llm_mode: str = Field("auto", alias="MARKETOPS_LLM_MODE")
    adk_state_dir: Path = Field(BACKEND_DIR / ".adk-state", alias="MARKETOPS_ADK_STATE_DIR")

    # Simulator
    sim_seed: int | None = Field(42, alias="SIM_SEED")
    sim_tick_seconds: float = Field(1.0, alias="SIM_TICK_SECONDS")
    sim_symbols: str = Field("RELIANCE,TCS,INFY,HDFCBANK,ICICIBANK,SBIN,WIPRO,ITC", alias="SIM_SYMBOLS")
    sim_autostart: bool = Field(True, alias="SIM_AUTOSTART")

    # Detection thresholds (deterministic)
    anomaly_window_seconds: int = Field(600, alias="ANOMALY_WINDOW_SECONDS")       # "within 10 minutes"
    anomaly_cooldown_seconds: int = Field(120, alias="ANOMALY_COOLDOWN_SECONDS")
    execution_delay_seconds: int = Field(45, alias="EXECUTION_DELAY_SECONDS")       # 15 min in production; short for the demo
    risk_eval_seconds: float = Field(3.0, alias="RISK_EVAL_SECONDS")
    correlation_window_seconds: int = Field(600, alias="CORRELATION_WINDOW_SECONDS")
    investigation_settle_seconds: float = Field(4.0, alias="INVESTIGATION_SETTLE_SECONDS")
    approval_ttl_minutes: int = Field(60, alias="APPROVAL_TTL_MINUTES")

    # Consumers
    consumer_max_attempts: int = Field(3, alias="CONSUMER_MAX_ATTEMPTS")
    consumer_backoff_seconds: float = Field(0.5, alias="CONSUMER_BACKOFF_SECONDS")

    cors_origins: str = Field("http://localhost:5173,http://127.0.0.1:5173", alias="CORS_ORIGINS")

    @property
    def symbols(self) -> list[str]:
        return [s.strip().upper() for s in self.sim_symbols.split(",") if s.strip()]

    @property
    def resolved_llm_mode(self) -> str:
        if self.llm_mode in ("live", "offline"):
            return self.llm_mode
        live = any(os.environ.get(k) for k in ("ADK_MODEL", "ANTHROPIC_API_KEY", "OPENAI_API_KEY"))
        return "live" if live else "offline"


@lru_cache
def get_settings() -> Settings:
    return Settings()
