#!/usr/bin/env bash
# End-to-end test that the SSE path emits the [turn-usage] log.
#
# Fires POST /api/v1/projects/<project>/conversations/<skill>/start/stream,
# drains the SSE stream, then greps logs/agent.log for the matching
# session's [turn-usage] entries to confirm stream_events.py logged usage.
#
# Prerequisites:
#   1. API server running at $API_BASE (default http://localhost:8000)
#   2. STREAM_ENDPOINT_ENABLED=true in .env — uvicorn --reload watches
#      only .py files, so a .env edit needs a full uvicorn restart.
#   3. API_AUTH_TOKEN set in .env.

set -eu

cd "$(dirname "$0")/.."

API_BASE="${API_BASE:-http://localhost:8000}"
PROJECT="${PROJECT:-agent-skill-demo}"
SKILL="${SKILL:-conversation-style}"
TOPIC="${TOPIC:-SSE turn-usage 测试}"
LOG_FILE="logs/agent.log"

TOKEN=$(grep '^API_AUTH_TOKEN=' .env 2>/dev/null | cut -d= -f2- | tr -d '"' | tr -d "'" || true)
if [ -z "${TOKEN}" ]; then
  echo "FATAL: API_AUTH_TOKEN not found in .env" >&2
  exit 1
fi

if ! grep -qE '^STREAM_ENDPOINT_ENABLED=(true|1|yes)' .env 2>/dev/null; then
  echo "ERROR: STREAM_ENDPOINT_ENABLED is not enabled in .env" >&2
  echo "       Add 'STREAM_ENDPOINT_ENABLED=true' and restart uvicorn." >&2
  echo "       (--reload doesn't pick up .env changes)" >&2
  exit 1
fi

BEFORE_LINES=$(wc -l < "$LOG_FILE")
EVENTS_FILE=$(mktemp -t sse-events.XXXXXX)
trap 'rm -f "$EVENTS_FILE"' EXIT

echo ">>> POST /${PROJECT}/conversations/${SKILL}/start/stream  topic=${TOPIC}"
HTTP_STATUS=$(curl -N -s -o "$EVENTS_FILE" -w "%{http_code}" \
  -X POST "${API_BASE}/api/v1/projects/${PROJECT}/conversations/${SKILL}/start/stream" \
  -H "Authorization: Bearer ${TOKEN}" \
  -H "Content-Type: application/json" \
  -d "{\"topic\":\"${TOPIC}\"}" \
  --max-time 120)

echo ">>> HTTP ${HTTP_STATUS}"
if [ "$HTTP_STATUS" != "200" ]; then
  echo "FATAL: non-200 response. Body:" >&2
  head -c 500 "$EVENTS_FILE" >&2 || true
  echo >&2
  exit 2
fi

SID=$(grep -E '^data:' "$EVENTS_FILE" \
  | head -1 \
  | sed -E 's/^data: *//' \
  | python3 -c 'import sys, json; print(json.loads(sys.stdin.read()).get("session_id",""))' 2>/dev/null || true)

if [ -z "$SID" ]; then
  echo "FATAL: could not extract session_id from first SSE frame" >&2
  head -5 "$EVENTS_FILE" >&2
  exit 3
fi

echo ">>> session_id=${SID}"
echo ">>> SSE event types observed:"
grep -E '^event:' "$EVENTS_FILE" | sort | uniq -c | sort -rn

sleep 1

echo
echo ">>> [turn-usage] log lines for sid=${SID}:"
TURN_USAGE_LINES=$(tail -n +"$((BEFORE_LINES+1))" "$LOG_FILE" \
  | grep "sid=${SID}" \
  | grep "\[turn-usage\]" || true)

if [ -z "$TURN_USAGE_LINES" ]; then
  echo "FAIL: no [turn-usage] log found for session ${SID}" >&2
  echo "      (sanity check — recent stream_events.py lines for sid=${SID}:)" >&2
  tail -n +"$((BEFORE_LINES+1))" "$LOG_FILE" | grep "sid=${SID}" | grep "stream_events" | head -5 >&2
  exit 4
fi

echo "$TURN_USAGE_LINES"

ORIGIN=$(echo "$TURN_USAGE_LINES" | head -1 | awk '{print $4}')
if [ "$ORIGIN" = "src.api.chat.stream_events" ]; then
  echo
  echo "PASS: [turn-usage] emitted from stream_events.py (SSE path)"
elif [ "$ORIGIN" = "src.api.chat.turn" ]; then
  echo
  echo "WARN: [turn-usage] came from turn.py (batch path), not SSE — check route plumbing" >&2
  exit 5
else
  echo
  echo "WARN: unexpected origin: ${ORIGIN}" >&2
  exit 6
fi
