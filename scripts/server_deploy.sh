#!/usr/bin/env bash
# GHCR-pull deploy path (the production happy path).
#
# Pulls a tagged image from ghcr.io that was published by
# .github/workflows/docker-release.yml on a ``v*.*.*`` tag push, replaces
# the running container, and verifies /health.
#
# Usage:
#   VERSION=v1.2.3 bash server_deploy.sh    # specific tag
#   VERSION=latest bash server_deploy.sh    # latest tag (set by docker-release.yml)
#   bash server_deploy.sh                   # default: latest
#
# Required prep (one-time):
# - ``podman login ghcr.io`` with a GHCR-read PAT, or pass IMAGE directly
#   if your registry is unauthenticated.
# - ``.env`` populated in REMOTE_DIR (see .env.example).

set -euo pipefail

VERSION="${VERSION:-latest}"
GHCR_REPO="${GHCR_REPO:-ghcr.io/ys-insight/agent-skill-platform}"   # adjust to your org/repo
IMAGE="${IMAGE:-${GHCR_REPO}:${VERSION}}"
CONTAINER_NAME="${CONTAINER_NAME:-agent-skill-platform}"
REMOTE_DIR="${REMOTE_DIR:-/home/platform/svr/agent-skill-platform}"
PORT="${PORT:-8000}"

echo "=== Pull image: ${IMAGE} ==="
podman pull "${IMAGE}"

echo "=== Stop and replace container ==="
podman stop "${CONTAINER_NAME}" 2>/dev/null || true
podman rm "${CONTAINER_NAME}" 2>/dev/null || true

mkdir -p "${REMOTE_DIR}/results" "${REMOTE_DIR}/logs"

podman run -d \
  --name "${CONTAINER_NAME}" \
  -p "${PORT}:8000" \
  -v "${REMOTE_DIR}/results:/app/results" \
  -v "${REMOTE_DIR}/logs:/app/logs" \
  --env-file "${REMOTE_DIR}/.env" \
  --restart unless-stopped \
  "${IMAGE}"

echo ''
echo '=== Verification ==='

# Lifespan startup (regenerate_all + DB init + frontmatter validation)
# can take several seconds before uvicorn accepts connections. Wait long
# enough that a slow boot doesn't fail the deploy.
STARTUP_SLEEP="${STARTUP_SLEEP:-5}"
HEALTH_TIMEOUT_SECS="${HEALTH_TIMEOUT_SECS:-30}"

sleep "$STARTUP_SLEEP"

STATUS=$(podman inspect --format='{{.State.Status}}' "${CONTAINER_NAME}" 2>/dev/null || echo 'missing')
if [ "${STATUS}" != 'running' ]; then
  echo "FAIL: container status is '${STATUS}' (expected running)"
  podman logs --tail 50 "${CONTAINER_NAME}" 2>/dev/null || true
  exit 1
fi
echo "Container status:    running"
echo "Image:               ${IMAGE}"

for i in $(seq 1 "$HEALTH_TIMEOUT_SECS"); do
  HTTP=$(curl -s -o /dev/null -w '%{http_code}' "http://localhost:${PORT}/health" || true)
  if [ "${HTTP}" = '200' ]; then
    echo "Health check:        PASS (HTTP 200) after ${i}s"
    exit 0
  fi
  if [ $((i % 5)) -eq 0 ]; then
    echo "  ...still booting (${i}/${HEALTH_TIMEOUT_SECS}s, last HTTP=${HTTP:-none})"
  fi
  if [ "${i}" -eq "$HEALTH_TIMEOUT_SECS" ]; then
    echo "Health check:        FAIL after ${HEALTH_TIMEOUT_SECS}s (last HTTP code: ${HTTP})"
    podman logs --tail 80 "${CONTAINER_NAME}" 2>/dev/null || true
    exit 1
  fi
  sleep 1
done
