#!/usr/bin/env bash
# Local-build-then-ship deploy path.
#
# Builds a linux/amd64 image on this host, saves it to a gzipped tar, and
# scps the tar + docker-compose.yml to the deployment server. Then run
# scripts/server_load_and_run.sh on the server to load and start it.
#
# Account split:
# - SCP / SSH login uses ``REMOTE_HOST`` (default ``datavibe``), which is
#   a root-capable account with write access to /home/platform/.
# - The uploaded files are chowned to ``REMOTE_USER``:``REMOTE_USER``
#   (default ``platform``) so the runtime service account owns them
#   afterwards. This keeps the deploy login and the runtime owner
#   separate without having to log in as ``platform`` directly.
#
# Use this when:
# - you don't have GHCR access from the server, or
# - you want to ship a local-only build (uncommitted change, debug branch).
#
# For tagged-release deploys, prefer scripts/server_deploy.sh which pulls
# the image from GHCR (built by .github/workflows/docker-release.yml).

set -euo pipefail

REMOTE_HOST="${REMOTE_HOST:-datavibe}"
REMOTE_USER="${REMOTE_USER:-platform}"
REMOTE_DIR="${REMOTE_DIR:-/home/platform/svr/agent-skill-platform}"
IMAGE_TAG="${IMAGE_TAG:-agent-skill-platform:latest}"
TAR_FILE="agent-skill-platform.tar.gz"

echo "=== Build image (linux/amd64) ==="
docker buildx build --platform linux/amd64 -t "$IMAGE_TAG" .

echo "=== Save and compress image ==="
docker save "$IMAGE_TAG" | gzip > "$TAR_FILE"

echo "=== Upload to ${REMOTE_HOST}:${REMOTE_DIR}/ ==="
scp "$TAR_FILE" docker-compose.yml "$REMOTE_HOST:$REMOTE_DIR/"

echo "=== Chown uploaded files to ${REMOTE_USER}:${REMOTE_USER} ==="
# Only chown what we just uploaded — don't sweep the whole dir (could
# clobber pre-existing .env / logs/ ownership). Try ``sudo -n`` first so
# the script also works when ``datavibe`` is a non-root sudoer; fall back
# to plain chown when datavibe IS root (no sudo needed).
ssh "$REMOTE_HOST" "
  cd '${REMOTE_DIR}' && \
  ( sudo -n chown ${REMOTE_USER}:${REMOTE_USER} '${TAR_FILE}' docker-compose.yml 2>/dev/null \
    || chown ${REMOTE_USER}:${REMOTE_USER} '${TAR_FILE}' docker-compose.yml )
"

echo "=== Done ==="
echo "Now run on server:"
echo "  ssh ${REMOTE_HOST} bash ${REMOTE_DIR}/scripts/server_load_and_run.sh"
echo "Or copy the script first:"
echo "  scp scripts/server_load_and_run.sh ${REMOTE_HOST}:${REMOTE_DIR}/"
echo "  ssh ${REMOTE_HOST} bash ${REMOTE_DIR}/server_load_and_run.sh"
