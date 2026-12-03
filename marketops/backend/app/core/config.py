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
    sim_symbols: str = Field("RELIANCE,TCS,INFY,HDFCBANK,ICICIBANK,SBIN,WIPRO,ITC,LT,BHARTIARTL,HINDUNILVR,AXISBANK,"
                             "KOTAKBANK,MARUTI,SUNPHARMA,ASIANPAINT,NTPC", alias="SIM_SYMBOLS")
    sim_autostart: bool = Field(True, alias="SIM_AUTOSTART")

    # Detection thresholds (deterministic)
    anomaly_window_seconds: int = Field(600, alias="ANOMALY_WINDOW_SECONDS")       # "within 10 minutes"
    anomaly_cooldown_seconds: int = Field(120, alias="ANOMALY_COOLDOWN_SECONDS")
    execution_delay_seconds: int = Field(45, alias="EXECUTION_DELAY_SECONDS")       # 15 min in production; short for the demo
    risk_eval_seconds: float = Field(3.0, alias="RISK_EVAL_SECONDS")
    correlation_window_seconds: int = Field(600, alias="CORRELATION_WINDOW_SECONDS")
    investigation_settle_seconds: float = Field(4.0, alias="INVESTIGATION_SETTLE_SECONDS")
    approval_ttl_minutes: int = Field(60, alias="APPROVAL_TTL_MINUTES")
    compliance_gate_enabled: bool = Field(True, alias="COMPLIANCE_GATE_ENABLED")  # orders wait for compliance clearance
    rebalance_review_seconds: int = Field(600, alias="REBALANCE_REVIEW_SECONDS")   # scheduled portfolio review
    rebalance_phase_timeout_ticks: int = Field(90, alias="REBALANCE_PHASE_TIMEOUT_TICKS")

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

    @property
    def llm_provider(self) -> str:
        if self.resolved_llm_mode == "offline":
            return "offline-policy"
        if os.environ.get("OPENAI_BASE_URL", "").startswith(GROQ_BASE_URL):
            return "groq"
        return "anthropic" if os.environ.get("ANTHROPIC_API_KEY") else "openai-compatible"


GROQ_BASE_URL = "https://api.groq.com/openai/v1"
#: Groq models per ADK tier. The coordinator ("high") gets the larger model; the frequent market, risk and execution
#: runs ("mid", "low") the fast one, which also has a much larger daily token allowance on Groq's free tier.
GROQ_DEFAULT_TIERS = {"HIGH": "llama-3.3-70b-versatile", "MID": "llama-3.1-8b-instant", "LOW": "llama-3.1-8b-instant"}


def load_environment() -> None:
    """Make the LLM configuration visible to the ADK, which reads os.environ (not our Settings).

    1. Variables from `.env` files are copied into os.environ (real environment variables win).
    2. GROQ_API_KEY: Groq speaks the OpenAI API, so it is mapped onto the ADK's OpenAI-compatible provider
       (OPENAI_API_KEY + OPENAI_BASE_URL + ADK_MODEL_<TIER>), unless an OpenAI/Anthropic key or ADK_MODEL is set
       explicitly. GROQ_MODEL_HIGH / _MID / _LOW override the models. Application-level mapping; the ADK is unchanged.
    """
    from dotenv import dotenv_values

    for candidate in (Path.cwd() / ".env", Path.cwd().parent / ".env", BACKEND_DIR.parent / ".env"):
        if candidate.is_file():
            for key, value in dotenv_values(candidate).items():
                if value is not None and key not in os.environ:
                    os.environ[key] = value
    groq = os.environ.get("GROQ_API_KEY")
    explicit = any(os.environ.get(k) for k in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "ADK_MODEL"))
    if groq and not explicit:
        os.environ["OPENAI_API_KEY"] = groq
        os.environ.setdefault("OPENAI_BASE_URL", GROQ_BASE_URL)
        for tier, model in GROQ_DEFAULT_TIERS.items():
            chosen = os.environ.get(f"GROQ_MODEL_{tier}") or model
            os.environ.setdefault(f"ADK_MODEL_{tier}", f"openai:{chosen}")


@lru_cache
def get_settings() -> Settings:
    load_environment()
    return Settings()
