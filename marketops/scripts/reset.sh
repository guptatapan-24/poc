#!/usr/bin/env bash
# Drop all MarketOps state (database schema and ADK checkpoints) and recreate the schema.
set -euo pipefail
cd "$(dirname "$0")/../backend"
uv run python -c "
import asyncio
from sqlalchemy import text
from app.database.session import get_engine
async def main():
    async with get_engine().begin() as c:
        await c.execute(text('drop schema public cascade')); await c.execute(text('create schema public'))
asyncio.run(main())"
rm -rf .adk-state
uv run alembic upgrade head
echo "reset done (Kafka topics are kept; consumers skip already-processed events)"
