"""Test configuration.

- Pure unit tests need nothing.
- Tests marked by the `db` fixture use a separate PostgreSQL database (TEST_DATABASE_URL, default marketops_test);
  they are skipped when it is unreachable. Each test starts from an empty, freshly seeded schema.
- Agents run in offline mode: the real ADK graph driven by the rule-based policy model. No API key, no paid call.
- Tests marked `kafka` need a broker at KAFKA_BOOTSTRAP_SERVERS and are skipped otherwise.
"""

from __future__ import annotations

import asyncio
import os
import socket
import tempfile

TEST_DB = os.environ.get("TEST_DATABASE_URL", "postgresql+asyncpg://marketops:marketops@localhost:5432/marketops_test")
os.environ["DATABASE_URL"] = TEST_DB
os.environ["MARKETOPS_LLM_MODE"] = "offline"
os.environ["MARKETOPS_ADK_STATE_DIR"] = tempfile.mkdtemp(prefix="marketops-adk-test-")
os.environ.setdefault("CONSUMER_BACKOFF_SECONDS", "0.01")
os.environ.setdefault("INVESTIGATION_SETTLE_SECONDS", "0")
for key in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "ADK_MODEL"):
    os.environ.pop(key, None)

import pytest  # noqa: E402
from sqlalchemy import text  # noqa: E402

from app.core.config import get_settings  # noqa: E402
from app.database.seed import seed  # noqa: E402
from app.database.session import Base, get_engine, session_factory  # noqa: E402
from app.producers.producer import MemoryPublisher  # noqa: E402

_schema_ready = False


@pytest.fixture(scope="session")
def settings():
    get_settings.cache_clear()
    return get_settings()


@pytest.fixture
async def db(settings):
    """A clean, seeded database. Skips the test when PostgreSQL is not reachable."""
    global _schema_ready
    try:
        engine = get_engine()
        async with engine.begin() as c:
            if not _schema_ready:
                await c.run_sync(Base.metadata.drop_all)
                await c.run_sync(Base.metadata.create_all)
                _schema_ready = True
            tables = ", ".join(t.name for t in Base.metadata.sorted_tables)
            await c.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
    except (OSError, ConnectionError) as e:
        pytest.skip(f"PostgreSQL not reachable for tests: {e}")
    sessions = session_factory()
    await seed(sessions, settings.symbols)
    return sessions


@pytest.fixture
def publisher():
    return MemoryPublisher()


def kafka_available(bootstrap: str) -> bool:
    host, _, port = bootstrap.partition(":")
    try:
        with socket.create_connection((host, int(port or 9092)), timeout=1):
            return True
    except OSError:
        return False


@pytest.fixture
def kafka(settings):
    if not kafka_available(settings.kafka_bootstrap):
        pytest.skip(f"no Kafka broker at {settings.kafka_bootstrap}")
    return settings.kafka_bootstrap


async def eventually(check, timeout: float = 10.0, interval: float = 0.1):
    """Poll an async predicate until it returns a truthy value."""
    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        value = await check()
        if value:
            return value
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("condition not met in time")
        await asyncio.sleep(interval)
