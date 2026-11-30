#!/usr/bin/env bash
# The end-to-end demo against a running stack: crash -> anomaly -> risk alert -> incident -> approval -> action.
set -euo pipefail
API=${API:-http://localhost:8000}
j() { python3 -c "import json,sys; d=json.load(sys.stdin); $1"; }

echo "== 1. Trigger a 5.5% crash on RELIANCE (SIMULATED)"
curl -s -X POST "$API/api/market/simulate/crash" -H 'X-User: ops.lead' -H 'content-type: application/json' \
  -d '{"symbol":"RELIANCE"}' | j 'print("   correlation_id:", d["correlation_id"])'

echo "== 2. Waiting for agents to detect, assess, correlate and request approval..."
for i in $(seq 1 60); do
  APPROVAL=$(curl -s "$API/api/approvals?status=PENDING" | j 'print(next((a["id"] for a in d if a["action_type"]=="PAUSE_STRATEGY"), ""))')
  [ -n "$APPROVAL" ] && break; sleep 2
done
[ -z "$APPROVAL" ] && { echo "no approval request appeared"; exit 1; }

curl -s "$API/api/market/anomalies?limit=5" | j '[print("   anomaly:", a["symbol"], a["anomaly_type"], a["severity"], a["description"][:80]) for a in d[:3]]'
curl -s "$API/api/incidents?limit=3" | j '[print("   incident:", i["id"], i["title"], i["severity"], i["status"], "alerts:", i["alert_count"]) for i in d[:1]]'
curl -s "$API/api/approvals?status=PENDING" | j '[print("   approval:", a["id"], a["action_type"], a["target_id"], "requested by", a["requesting_agent"]) for a in d[:1]]'

echo "== 3. An analyst tries to approve (must be refused)"
curl -s -X POST "$API/api/approvals/$APPROVAL/approve" -H 'X-User: analyst'; echo

echo "== 4. The operations lead approves"
curl -s -X POST "$API/api/approvals/$APPROVAL/approve" -H 'X-User: ops.lead' -H 'content-type: application/json' \
  -d '{"note":"Pause and review open orders"}' | j 'print("   approval", d["id"], d["status"], "by", d["reviewer"])'
sleep 6

echo "== 5. Result"
curl -s "$API/api/actions?limit=1" | j '[print("   action:", a["id"], a["action_type"], a["status"], a["result"]) for a in d[:1]]'
curl -s "$API/api/portfolio" | j '[print("   strategy:", s["id"], s["status"]) for s in d["strategies"]]'
INC=$(curl -s "$API/api/approvals?limit=1" | j 'print(d[0]["incident_id"])')
curl -s "$API/api/incidents/$INC" | j 'print("   incident:", d["id"], d["status"]); [print("   audit:", t["ts"][11:19], t["actor"], t["action"]) for t in d["timeline"]]'
