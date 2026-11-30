"""Run one MarketOps service: `python -m app.workers <service>`.

Services: simulator, market-agent, risk-agent, execution-agent, incident-coordinator, action-service, all
("all" runs every worker in one process for local development; docker compose runs each in its own container).
"""

from __future__ import annotations

import asyncio
import sys

from app.workers.runner import SERVICES, main

if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in [*SERVICES, "all"]:
        print(f"usage: python -m app.workers <{'|'.join([*SERVICES, 'all'])}>")
        sys.exit(2)
    asyncio.run(main(sys.argv[1]))
