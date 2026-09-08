#!/usr/bin/env bash
# Durability demo (ADR-001): start a run, kill the API mid-run, resume from the checkpoint.
# Needs: `make dev` running, curl, jq, docker compose.
set -euo pipefail

API="${API:-http://localhost:8000}"
COMPOSE=(docker compose -f "$(dirname "$0")/../infra/docker/compose.yml")
QUESTION="${1:-Top 5 product categories by revenue in 2024, excluding cancelled orders}"

status() { curl -sf "$API/runs/$1" | jq -r .status; }

echo "POST /runs: $QUESTION"
id=$(curl -sf -X POST "$API/runs" -H 'content-type: application/json' \
  --data "$(jq -n --arg q "$QUESTION" '{question: $q}')" | jq -r '.id // .thread_id')
echo "run id: $id"

# Let the graph get a couple of checkpoints in, then pull the plug.
sleep "${CRASH_AFTER_S:-4}"
echo "steps before crash:"
curl -sf "$API/runs/$id" | jq -r '.history[] | "  \(.step)\t\(.tool // .node)"'
echo ">>> docker compose restart api"
"${COMPOSE[@]}" restart api >/dev/null

until curl -sf "$API/healthz" >/dev/null; do sleep 1; done
echo "api back; status after restart: $(status "$id")"

echo "POST /runs/$id/resume"
curl -sf -X POST "$API/runs/$id/resume" >/dev/null

while :; do
  s=$(status "$id")
  case "$s" in
    completed) break ;;
    waiting_approval)
      echo "approval requested; approving"
      curl -sf -X POST "$API/runs/$id/approve" -H 'content-type: application/json' \
        --data '{"approved": true, "reason": "crash_demo.sh"}' >/dev/null ;;
    failed) echo "run failed" >&2; curl -sf "$API/runs/$id" | jq . >&2; exit 1 ;;
  esac
  printf '  status=%s\r' "$s"; sleep 1
done

echo; echo "completed. full history (steps before the crash are not repeated):"
curl -sf "$API/runs/$id" | jq -r '.history[] | "  \(.step)\t\(.tool // .node)\t\(.summary // "")"'
echo; echo "answer:"
curl -sf "$API/runs/$id" | jq -r .answer
