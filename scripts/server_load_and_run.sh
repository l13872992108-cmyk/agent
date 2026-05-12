#!/usr/bin/env bash
# Server-side counterpart to scripts/local_build_upload.sh.
#
# Loads the locally-built image tar, replaces any running container, and
# verifies /health responds 200. Reads env from .env in the same dir
# (the operator must populate this before first run — see .env.example).
#
# Required env vars (set in .env on the server):
#   ANTHROPIC_API_KEY or ANTHROPIC_AUTH_TOKEN
#   DASHSCOPE_API_KEY
#   YSINSIGHT_KNOWLEDGE_QA_TOKEN
#   YSINSIGHT_KNOWLEDGE_QA_URL
#   CORS_ALLOWED_ORIGINS  (must NOT be "*"; list specific origins)
#   API_AUTH_TOKEN        (Bearer gate on /api/v1/*)
#
# Optional volumes mirror docker-compose.yml: results/ + logs/ persist
# session state and audit trail across container restarts.

set -euo pipefail

REMOTE_DIR="${REMOTE_DIR:-/home/platform/svr/agent-skill-platform}"
CONTAINER_NAME="${CONTAINER_NAME:-agent-skill-platform}"
IMAGE_TAG="${IMAGE_TAG:-agent-skill-platform:latest}"
TAR_FILE="${TAR_FILE:-agent-skill-platform.tar.gz}"
PORT="${PORT:-8000}"

cd "$REMOTE_DIR"

echo "=== Load image from ${TAR_FILE} ==="
podman load < "$TAR_FILE"

echo "=== Stop and replace container ==="
# -f -t 0: SIGKILL immediately + tear down rootlessport in one step.
# Plain stop+rm returns before rootlessport releases the host port, so the
# next ``podman run`` hits "rootlessport listen tcp 0.0.0.0:$PORT: bind:
# address already in use".
podman rm -f -t 0 "$CONTAINER_NAME" 2>/dev/null || true

# rootlessport teardown still isn't synchronous after ``podman rm -f``;
# poll until $PORT is actually free (up to 10s) before re-running.
for _ in 1 2 3 4 5 6 7 8 9 10; do
  if ! ss -tlnH "( sport = :${PORT} )" 2>/dev/null | grep -q .; then
    break
  fi
  sleep 1
done

# results/ holds session DB + per-session workspaces + artifact registry;
# losing it drops all in-flight session state. logs/ holds the rotated
# app log + audit log (365d retention) — keep across restarts for
# compliance / forensics.
mkdir -p "$REMOTE_DIR/results" "$REMOTE_DIR/logs"

# --add-host 走字面 IP 而非 host-gateway：线上 podman 较旧，不支持
# --add-host=host.containers.internal:host-gateway（用 ``podman network
# inspect podman`` 查实际网关，默认 10.88.0.1）。
podman run -d \
  --name "$CONTAINER_NAME" \
  --add-host host.containers.internal:10.88.0.1 \
  -p "$PORT:8000" \
  -v "$REMOTE_DIR/results:/app/results" \
  -v "$REMOTE_DIR/logs:/app/logs" \
  --env-file "$REMOTE_DIR/.env" \
  --restart unless-stopped \
  "localhost/$IMAGE_TAG"

echo ''
echo '=== Verification ==='

# Lifespan startup runs ``regenerate_all`` (per-project workspace symlink
# rebuild) + DB migration + skill frontmatter validation before uvicorn
# accepts connections, so /health is unreachable for the first few
# seconds even after the container is "running". Wait long enough that
# a slow boot doesn't fail the deploy.
STARTUP_SLEEP="${STARTUP_SLEEP:-5}"
HEALTH_TIMEOUT_SECS="${HEALTH_TIMEOUT_SECS:-30}"

sleep "$STARTUP_SLEEP"

STATUS=$(podman inspect --format='{{.State.Status}}' "$CONTAINER_NAME" 2>/dev/null || echo 'missing')
if [ "$STATUS" != 'running' ]; then
  echo "FAIL: container status is '${STATUS}' (expected running)"
  podman logs --tail 50 "$CONTAINER_NAME" 2>/dev/null || true
  exit 1
fi
echo "Container status:    running"

# /health bypasses auth (BearerTokenMiddleware._BYPASS_PATHS) so the probe
# works even without API_AUTH_TOKEN set in the curl call.
for i in $(seq 1 "$HEALTH_TIMEOUT_SECS"); do
  HTTP=$(curl -s -o /dev/null -w '%{http_code}' "http://localhost:${PORT}/health" || true)
  if [ "$HTTP" = '200' ]; then
    echo "Health check:        PASS (HTTP 200) after ${i}s"
    exit 0
  fi
  # Surface that we're still waiting every 5s so operators don't think
  # the script is hung.
  if [ $((i % 5)) -eq 0 ]; then
    echo "  ...still booting (${i}/${HEALTH_TIMEOUT_SECS}s, last HTTP=${HTTP:-none})"
  fi
  if [ "$i" -eq "$HEALTH_TIMEOUT_SECS" ]; then
    echo "Health check:        FAIL after ${HEALTH_TIMEOUT_SECS}s (last HTTP code: ${HTTP})"
    podman logs --tail 80 "$CONTAINER_NAME" 2>/dev/null || true
    exit 1
  fi
  sleep 1
done
