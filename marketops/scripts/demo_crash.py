"""End-to-end demo against a running MarketOps stack (works on Windows, macOS and Linux).

    cd backend
    uv run python ../scripts/demo_crash.py

Crash -> anomaly -> risk alert -> correlated incident -> human approval -> action -> mitigated. All data is SIMULATED.
"""

from __future__ import annotations

import os
import sys
import time

import httpx

API = os.environ.get("API", "http://localhost:8000")
LEAD = {"X-User": "ops.lead"}


def step(text: str) -> None:
    print(f"\n== {text}")


def main() -> int:
    c = httpx.Client(base_url=API, timeout=15)
    step("0. Pre-flight")
    try:
        health = c.get("/api/health").json()
    except httpx.HTTPError:
        print(f"   The API is not reachable at {API}. Start it in another terminal (from backend/):")
        print("   uv run uvicorn app.main:app --port 8000")
        return 1
    print(f"   API ok, LLM mode: {health['llm_mode']}")
    agents = c.get("/api/agents").json()
    for a in agents:
        print(f"   {a['id']:<22} {a['health']}")
    if len(agents) < 5 or any(a["health"] != "HEALTHY" for a in agents):
        print("   Not every worker is healthy. Start them in another terminal (from backend/):")
        print("   uv run python -m app.workers all")
        return 1
    mr = next(s for s in c.get("/api/portfolio").json()["strategies"] if s["id"] == "STRAT-MR-01")
    if mr["status"] != "ACTIVE":
        print(f"   STRAT-MR-01 is {mr['status']} from an earlier run. Stop the services, run")
        print("   uv run python ../scripts/reset.py, start them again, wait 30 s and retry.")
        return 1

    step("1. Trigger a 5.5% crash on RELIANCE (SIMULATED)")
    r = c.post("/api/market/simulate/crash", headers=LEAD, json={"symbol": "RELIANCE"}).json()
    print(f"   correlation_id: {r['correlation_id']}")

    step("2. Waiting for the agents to detect, assess, correlate and request approval")
    approval = None
    for _ in range(60):
        pending = c.get("/api/approvals", params={"status": "PENDING"}).json()
        approval = next((a for a in pending if a["action_type"] == "PAUSE_STRATEGY"), None)
        if approval:
            break
        print("   .", end="", flush=True)
        time.sleep(2)
    print()
    if approval is None:
        print("   No approval request appeared within 2 minutes. Did the workers have ~30 s of price history?")
        return 1
    for a in c.get("/api/market/anomalies", params={"limit": 3}).json():
        print(f"   anomaly:  {a['symbol']} {a['anomaly_type']} {a['severity']}: {a['description'][:80]}")
    inc = c.get(f"/api/incidents/{approval['incident_id']}").json()
    print(f"   incident: {inc['id']} '{inc['title']}' {inc['severity']} {inc['status']} ({len(inc['alerts'])} alerts)")
    print(f"   approval: {approval['id']} {approval['action_type']} {approval['target_id']} "
          f"requested by {approval['requesting_agent']}")

    step("3. An analyst tries to approve (must be refused)")
    r = c.post(f"/api/approvals/{approval['id']}/approve", headers={"X-User": "analyst"})
    print(f"   HTTP {r.status_code}: {r.json()['detail']['detail']}")

    step("4. The operations lead approves")
    r = c.post(f"/api/approvals/{approval['id']}/approve", headers=LEAD, json={"note": "Pause and review open orders"})
    print(f"   {r.json()['id']} {r.json()['status']} by {r.json()['reviewer']}")

    step("5. Result")
    for _ in range(15):
        inc = c.get(f"/api/incidents/{approval['incident_id']}").json()
        if inc["status"] == "MITIGATED":
            break
        time.sleep(1)
    for a in inc["actions"]:
        print(f"   action:   {a['id']} {a['action_type']} {a['status']} {a['result']}")
    for s in c.get("/api/portfolio").json()["strategies"]:
        print(f"   strategy: {s['id']} {s['status']}")
    print(f"   incident: {inc['id']} {inc['status']}")
    print("   audit trail:")
    for t in inc["timeline"]:
        print(f"     {t['ts'][11:19]}  {t['actor']:<22} {t['action']}")
    return 0 if inc["status"] == "MITIGATED" else 1


if __name__ == "__main__":
    sys.exit(main())
