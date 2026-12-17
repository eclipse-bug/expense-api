#!/usr/bin/env bash
# Walk through the Expense API against a running server and print each response.
#
#   export API_KEY=...            # same value the server was started with
#   uvicorn app.main:app          # in another terminal
#   ./scripts/demo.sh             # BASE_URL defaults to http://localhost:8000
set -euo pipefail

: "${API_KEY:?Set API_KEY to the key the server was started with}"
BASE_URL="${BASE_URL:-http://localhost:8000}"
TODAY="$(date -u +%Y-%m-%d)"
IDEMPOTENCY_KEY="demo-$(date +%s)-$$"   # unique per run, so re-running the demo works

step() { printf '\n\033[1m== %s\033[0m\n' "$1"; }

# call METHOD PATH USER [BODY] [EXTRA_HEADER]: prints the status line and the raw
# response body (unformatted, so amounts show exactly as sent: 42.50), sets $BODY.
call() {
  local method="$1" path="$2" user="$3" body="${4:-}" extra="${5:-}"
  local args=(-sS -X "$method" "$BASE_URL$path" -H "X-API-Key: $API_KEY" -H "X-User-Id: $user"
              -w $'\n%{http_code} %header{idempotent-replayed}')
  [[ -n "$body" ]] && args+=(-H "Content-Type: application/json" -d "$body")
  [[ -n "$extra" ]] && args+=(-H "$extra")
  local response status replayed
  response="$(curl "${args[@]}")"
  BODY="${response%$'\n'*}"
  read -r status replayed <<< "${response##*$'\n'}"
  STATUS="$status"
  printf '%s %s  ->  HTTP %s%s\n' "$method" "$path" "$status" "${replayed:+  (Idempotent-Replayed: $replayed)}"
  printf '%s\n' "$BODY"
}

json_field() { printf '%s' "$BODY" | python3 -c "import json,sys; print(json.load(sys.stdin)['$1'])"; }

EXPENSE='{"description": "Taxi to client office", "amount": 42.50, "currency": "EUR", "expense_date": "'"$TODAY"'"}'

step "Health check (public)"
curl -sS "$BASE_URL/health"; echo

step "1. Create an expense as alice (draft)"
call POST /expenses alice "$EXPENSE"
if [[ "$STATUS" != 201 ]]; then
  echo "Create failed (HTTP $STATUS). Is API_KEY the same value the server was started with?" >&2
  exit 1
fi
ID="$(json_field id)"

step "2. Submit it (draft -> submitted)"
call POST "/expenses/$ID/submit" alice

step "3. Approve it as bob (submitted -> approved)"
call POST "/expenses/$ID/approve" bob

step "4. Validation error: 3 decimal places, lowercase currency, unknown field"
call POST /expenses alice '{"description": "Lunch", "amount": 12.345, "currency": "eur", "expense_date": "'"$TODAY"'", "tip": 2}'

step "5. Invalid transition: approve the already approved expense again"
call POST "/expenses/$ID/approve" bob

step "6. Idempotent retry: the same request twice with one Idempotency-Key"
call POST /expenses alice "$EXPENSE" "Idempotency-Key: $IDEMPOTENCY_KEY"
FIRST_ID="$(json_field id)"
call POST /expenses alice "$EXPENSE" "Idempotency-Key: $IDEMPOTENCY_KEY"
SECOND_ID="$(json_field id)"
if [[ "$FIRST_ID" == "$SECOND_ID" ]]; then
  echo "Same id both times ($FIRST_ID): the retry replayed the original, no duplicate created."
else
  echo "Unexpected: the retry created a second expense." >&2; exit 1
fi

step "History of the approved expense"
call GET "/expenses/$ID/history" alice
