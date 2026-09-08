#!/usr/bin/env bash
# Happy-path demo: ask a question that needs a plot (so execute_code requires approval),
# wait for the interrupt, show the proposal, approve, print the answer and the tool history.
# Needs: `make dev` running, curl, jq.
set -euo pipefail

API="${API:-http://localhost:8000}"
QUESTION="${1:-Average order value per country for all orders, and plot it}"

poll() { # poll <id> <status regex> -> prints the run JSON once status matches
  local id=$1 want=$2 run status
  while :; do
    run=$(curl -sf "$API/runs/$id")
    status=$(jq -r .status <<<"$run")
    case "$status" in
      failed) echo "run failed:" >&2; jq . <<<"$run" >&2; exit 1 ;;
    esac
    [[ "$status" =~ ^($want)$ ]] && { echo "$run"; return; }
    printf '  status=%s\r' "$status" >&2
    sleep 1
  done
}

echo "POST /runs: $QUESTION"
id=$(curl -sf -X POST "$API/runs" -H 'content-type: application/json' \
  --data "$(jq -n --arg q "$QUESTION" '{question: $q}')" | jq -r '.id // .thread_id')
echo "run id: $id"

echo "waiting for approval request..."
run=$(poll "$id" "waiting_approval")
echo; echo "pending proposal:"
jq .pending_approval <<<"$run"

echo "approving..."
curl -sf -X POST "$API/runs/$id/approve" -H 'content-type: application/json' \
  --data '{"approved": true, "reason": "demo.sh"}' >/dev/null

run=$(poll "$id" "completed")
echo; echo "answer:"
jq -r .answer <<<"$run"
echo; echo "history (tool calls in order):"
jq -r '.history[] | "\(.step)\t\(.tool // .node)\t\(.summary // "")"' <<<"$run"
