"""Drop all MarketOps state (database schema, ADK checkpoints) and recreate the schema. Stop the services first.

    cd backend
    uv run python ../scripts/reset.py
"""

from __future__ import annotations

import asyncio
import shutil
import subprocess
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent / "backend"
sys.path.insert(0, str(BACKEND))

from sqlalchemy import text  # noqa: E402

from app.database.session import dispose_engine, get_engine  # noqa: E402


async def drop() -> None:
    async with get_engine().begin() as c:
        await c.execute(text("drop schema public cascade"))
        await c.execute(text("create schema public"))
    await dispose_engine()


if __name__ == "__main__":
    asyncio.run(drop())
    shutil.rmtree(BACKEND / ".adk-state", ignore_errors=True)
    subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=BACKEND, check=True)
    print("reset done (Kafka topics are kept; consumers skip events they already processed)")
