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
# volumes: results/ + logs/ persist
# session state and audit trail across container restarts.

set -euo pipefail

REMOTE_DIR="${REMOTE_DIR:-/home/platform/svr/agent-skill-platform}"
CONTAINER_NAME="${CONTAINER_NAME:-agent-skill-platform}"
IMAGE_TAG="${IMAGE_TAG:-agent-skill-platform:latest}"
TAR_FILE="${TAR_FILE:-agent-skill-platform.tar.gz}"
PORT="${PORT:-8000}"
# Graceful-shutdown budget (seconds). ``podman stop -t`` sends SIGTERM, waits
# this long for uvicorn to run its ASGI lifespan shutdown (cancel periodic
# tasks + ``shutdown_pool`` cleanly disconnects the ``claude`` CLI children so
# they don't orphan), then SIGKILL. Also baked into ``podman run
# --stop-timeout`` so a bare ``podman stop`` / host shutdown honours the same
# budget. Was effectively 0 before (redeploy used ``rm -f -t 0`` = immediate
# SIGKILL → orphaned CLI subprocesses + no lifespan cleanup; see docs/91
# §16.5 / docs/99). Raise when in-flight-turn drain logic lands and needs more
# room. NOTE: the rootlessport host-port release is NOT covered by this — the
# explicit port-free poll loop after ``rm`` handles that race.
APP_STOP_TIMEOUT="${APP_STOP_TIMEOUT:-30}"

# --- Egress proxy (squid) configuration -------------------------------------
# Architecture: app container has only an --internal network (no default
# route to internet); squid is dual-homed (--internal + podman default
# bridge) and gates all outbound traffic against deploy/squid.conf.
#
# SKIP_EGRESS_PROXY=1 reverts to the pre-squid topology (app on default
# podman network, direct egress) — kept as an escape hatch for the first
# few production cycles in case the proxy path misbehaves.
EGRESS_NETWORK="${EGRESS_NETWORK:-skill-app-net}"
SQUID_NAME="${SQUID_NAME:-skill-squid}"
# Pinned to a manifest list digest (multi-arch — podman on the linux/amd64
# server auto-resolves to the right per-platform manifest underneath).
# Pinning by digest defends against an attacker compromising the
# ``ubuntu/squid`` Docker Hub tag and silently shipping a tampered image.
# To upgrade: ``docker pull ubuntu/squid:latest``, copy the "Digest:" line
# from the output (or ``docker inspect ubuntu/squid:latest \
# --format '{{ index .RepoDigests 0 }}'``), replace the digest below,
# redeploy. CVE / patch cadence is now an ops-driven decision rather than
# whatever Docker Hub's ``:latest`` happens to point at on deploy day.
SQUID_IMAGE="${SQUID_IMAGE:-docker.io/ubuntu/squid@sha256:6a097f68bae708cedbabd6188d68c7e2e7a38cedd05a176e1cc0ba29e3bbe029}"
SKIP_EGRESS_PROXY="${SKIP_EGRESS_PROXY:-0}"

# --- LiteLLM protocol gateway (auto-detected) -------------------------------
# When enabled, a litellm sidecar translates the platform's Anthropic
# /v1/messages into OpenAI /chat/completions for an OpenAI-compatible upstream
# (e.g. qwen on DashScope). The app points ANTHROPIC_BASE_URL at
# http://${LITELLM_NAME}:${LITELLM_PORT}; litellm itself egresses THROUGH squid
# (HTTP(S)_PROXY=squid) so the upstream call stays on the gated path. This is
# NOT an egress firewall — squid's role is unchanged. Requires the egress proxy
# (incompatible with SKIP_EGRESS_PROXY=1). Enablement is auto-detected from
# deploy/litellm.env (present = on); set USE_LITELLM=1/0 to force on/off.
#
# Upstream is configured via deploy/litellm.env (see deploy/litellm.env.example)
# and deploy/litellm.config.yaml. The :4000 port is NOT published to the host —
# only skill-app-net peers (the app) can reach it.
# Gating is auto-detected: start the gateway when deploy/litellm.env exists
# (its presence means the operator configured an upstream key — i.e. intends to
# use litellm). USE_LITELLM overrides the auto-detect: 1=force on, 0=force off,
# unset/other=auto. Auto-detect removes the footgun of forgetting a flag while a
# project routes to the gateway (the app would then point at a dead :4000).
USE_LITELLM="${USE_LITELLM:-auto}"
LITELLM_NAME="${LITELLM_NAME:-skill-litellm}"
LITELLM_PORT="${LITELLM_PORT:-4000}"
# Pin by digest in production — same rationale as SQUID_IMAGE. To get it:
# ``podman pull ghcr.io/berriai/litellm:v1.86.1`` then copy the "Digest:" line
# (or ``podman inspect ... --format '{{ index .RepoDigests 0 }}'``).
LITELLM_IMAGE="${LITELLM_IMAGE:-ghcr.io/berriai/litellm:v1.86.1}"
case "$USE_LITELLM" in
  1) LITELLM_ENABLED=yes ;;
  0) LITELLM_ENABLED=no ;;
  *) if [ -f "$REMOTE_DIR/deploy/litellm.env" ]; then LITELLM_ENABLED=yes; else LITELLM_ENABLED=no; fi ;;
esac
echo "LiteLLM gateway:     ${LITELLM_ENABLED} (USE_LITELLM=${USE_LITELLM}; deploy/litellm.env $([ -f "$REMOTE_DIR/deploy/litellm.env" ] && echo present || echo absent))"

if [ "$LITELLM_ENABLED" = 'yes' ] && [ "$SKIP_EGRESS_PROXY" = '1' ]; then
  echo 'FAIL: litellm gateway requires the egress proxy (incompatible with SKIP_EGRESS_PROXY=1).'
  echo '      The litellm sidecar reaches its upstream only through squid.'
  exit 1
fi

cd "$REMOTE_DIR"

if [ "$SKIP_EGRESS_PROXY" != '1' ]; then
  SQUID_CONF="$REMOTE_DIR/deploy/squid.conf"
  if [ ! -f "$SQUID_CONF" ]; then
    echo "FAIL: ${SQUID_CONF} missing (uploaded by local_build_upload.sh)"
    exit 1
  fi

  # Internal network: app has no second NIC → no default route → cannot
  # reach internet except via squid. Re-creating an existing network errors,
  # so guard with ``network exists``.
  podman network exists "$EGRESS_NETWORK" \
    || podman network create --internal "$EGRESS_NETWORK"

  # Restart squid only when its config actually changed — using a content
  # hash label avoids needless interruptions to in-flight LLM streams that
  # would survive an app restart but die if squid bounces underneath them.
  CONF_HASH=$(sha256sum "$SQUID_CONF" | awk '{print $1}')
  RUNNING_HASH=$(podman inspect "$SQUID_NAME" \
    --format '{{ index .Config.Labels "conf_hash" }}' 2>/dev/null || true)

  if [ "$CONF_HASH" != "$RUNNING_HASH" ]; then
    echo "=== (Re)start squid (conf hash changed) ==="
    podman rm -f -t 0 "$SQUID_NAME" 2>/dev/null || true
    # Squid is dual-homed:
    #   - $EGRESS_NETWORK : where the app reaches it (port 3128)
    #   - ``podman``      : default bridge, gives squid a default route to
    #                       the internet AND auto-injects
    #                       ``host.containers.internal`` pointing at the
    #                       real host IP so squid can forward app's
    #                       :9000 requests there.
    # Hardening flags — squid is the single trust boundary for outbound
    # traffic, so a CVE in it would pivot directly to host:9000 + the
    # public whitelist. Mitigations:
    #   --user proxy / UID 13      run as the proxy user from process #1
    #                              (no setuid step → no CAP_SETUID needed)
    #   --read-only                root FS immutable; combine with tmpfs
    #                              for the dirs squid genuinely writes
    #   --tmpfs ...:uid=13,gid=13  PID file (/var/run), spool dir
    #                              (/var/spool/squid), log dir (we
    #                              redirect to stdio but the dir must
    #                              still exist), and /tmp
    #   --cap-drop=ALL             squid binds 3128 (>1024, no CAP_NET_BIND
    #                              needed) and we disabled the ICMP pinger
    #                              in squid.conf (pinger_enable off), so
    #                              no capability is required at runtime
    #   --security-opt no-new-privileges
    #                              hard cap against setuid binaries
    #                              regaining privs
    # ``--tmpfs <path>`` in rootless podman 4.x defaults to mode=755 owned
    # by the rootless user (the platform user's uid mapped to container 0).
    # squid runs as uid 13 (proxy) and can't write — pin mode=1777 (sticky
    # + world-writable) so any in-container user can drop files there.
    # ``:uid=13,gid=13`` would be tighter but was only added to podman's
    # --tmpfs parser in 4.7+; we target 4.6.2. On 4.7+ swap to
    # ``mode=0700,uid=13,gid=13`` once available.
    # /run is squid 6.x's default pid_filename location in ubuntu/squid
    # (not /var/run — they're separate dirs in this image, not symlinked).
    SQUID_TMPFS_DIRS=(/run /var/run /var/spool/squid /var/log/squid /tmp)
    SQUID_TMPFS_ARGS=()
    for d in "${SQUID_TMPFS_DIRS[@]}"; do
      SQUID_TMPFS_ARGS+=(--tmpfs "${d}:mode=1777")
    done

    # No ``--add-host`` for ``host.containers.internal``: podman 4.x netavark
    # auto-injects it pointing at the real host IP (which falls inside RFC
    # 1918 on cloud VPCs, e.g. 172.25.x). The legacy override
    # ``host.containers.internal:10.88.0.1`` was a CNI 3.4.4-era hardcode
    # that pointed at the rootful bridge gateway — under rootless 4.x the
    # bridge lives in a rootless netns and connecting to 10.88.0.1 from the
    # container does NOT reach the host's PID-namespace processes (it
    # would refuse the TCP). squid.conf's host_internal ACL matches by
    # hostname (the auto-injected /etc/hosts entry) precisely so we don't
    # have to predict the host IP at deploy time.
    podman run -d --name "$SQUID_NAME" \
      --network "$EGRESS_NETWORK" \
      --network podman \
      --user proxy \
      --read-only \
      "${SQUID_TMPFS_ARGS[@]}" \
      --cap-drop=ALL \
      --security-opt no-new-privileges \
      --label "conf_hash=$CONF_HASH" \
      --restart unless-stopped \
      -v "$SQUID_CONF:/etc/squid/squid.conf:ro,Z" \
      "$SQUID_IMAGE"
    # squid takes ~1s to bind 3128 after the process starts — give it a
    # short head-start before the app gets pointed at it.
    sleep 2
  else
    echo "=== Squid: conf unchanged, reusing running container ==="
  fi
fi

# --- LiteLLM protocol gateway container (opt-in) ----------------------------
# Same conf-hash dance as squid: restart ONLY when an input changes
# (config.yaml / litellm.env / cache_logger.py / image tag). Recycling a
# running litellm kills every in-flight LLM HTTP/SSE stream — the app
# survives because Anthropic SDK retries, but the user-visible latency
# spike is real, so the cheap "did anything actually change" check is worth
# it. On skill-app-net only; its egress to the LLM upstream goes through
# squid via HTTP(S)_PROXY. NO_PROXY covers loopback + the squid host so
# litellm's own health checks don't bounce through the proxy.
if [ "$LITELLM_ENABLED" = 'yes' ]; then
  LITELLM_CONF="$REMOTE_DIR/deploy/litellm.config.yaml"
  LITELLM_ENV="$REMOTE_DIR/deploy/litellm.env"
  # Cache-audit callback (config.yaml's `callbacks: cache_logger.handler` loads
  # it as a module from litellm's /app cwd). Shipped from repo like the config.
  LITELLM_LOGGER="$REMOTE_DIR/deploy/cache_logger.py"
  for f in "$LITELLM_CONF" "$LITELLM_ENV" "$LITELLM_LOGGER"; do
    if [ ! -f "$f" ]; then
      echo "FAIL: ${f} missing (config from repo; env from deploy/litellm.env.example)"
      exit 1
    fi
  done

  # Hash the four inputs that, if any change, mandate a restart. The image
  # tag is included so bumping ``LITELLM_IMAGE`` (or its pinned digest)
  # triggers a recycle even when files are untouched. ``litellm.env`` carries
  # upstream API keys — a key rotation MUST restart so the new key is
  # actually loaded.
  # ``sha256sum file1 file2 file3`` prints one ``<hash>  <path>`` line per file,
  # which has unambiguous boundaries (vs ``cat`` which concatenates raw bytes
  # with no separator — content that crosses a missing-trailing-newline could
  # collide). Pipe through a second sha256sum so the final value is one hash.
  LITELLM_CONF_HASH=$( ( sha256sum "$LITELLM_CONF" "$LITELLM_ENV" "$LITELLM_LOGGER" \
    && printf 'image %s\n' "$LITELLM_IMAGE" ) | sha256sum | awk '{print $1}')
  RUNNING_HASH=$(podman inspect "$LITELLM_NAME" \
    --format '{{ index .Config.Labels "conf_hash" }}' 2>/dev/null || true)
  RUNNING_STATUS=$(podman inspect "$LITELLM_NAME" \
    --format '{{.State.Status}}' 2>/dev/null || echo missing)

  if [ "$LITELLM_CONF_HASH" = "$RUNNING_HASH" ] && [ "$RUNNING_STATUS" = 'running' ]; then
    echo "=== LiteLLM gateway: conf+image unchanged, reusing running container ==="
  else
    echo "=== (Re)start LiteLLM gateway (${LITELLM_NAME}) ==="
    if podman container exists "$LITELLM_NAME"; then
      podman rm -f -t 0 "$LITELLM_NAME"
    fi
    podman run -d --name "$LITELLM_NAME" \
      --network "$EGRESS_NETWORK" \
      -e "HTTP_PROXY=http://${SQUID_NAME}:3128" \
      -e "HTTPS_PROXY=http://${SQUID_NAME}:3128" \
      -e "NO_PROXY=localhost,127.0.0.1,${SQUID_NAME},${LITELLM_NAME}" \
      --env-file "$LITELLM_ENV" \
      --read-only \
      --tmpfs /tmp \
      --cap-drop=ALL \
      --security-opt no-new-privileges \
      --restart unless-stopped \
      --label "conf_hash=$LITELLM_CONF_HASH" \
      -v "$LITELLM_CONF:/app/config.yaml:ro,Z" \
      -v "$LITELLM_LOGGER:/app/cache_logger.py:ro,Z" \
      "$LITELLM_IMAGE" \
      --config /app/config.yaml --port "$LITELLM_PORT" --host 0.0.0.0
  fi

  # Verify litellm actually came up before pointing the app at it. A fixed
  # sleep is racy (litellm's import is heavy) and a startup crash (bad
  # config.yaml / missing os.environ key) would otherwise surface LATER as a
  # misleading "cannot reach upstream" in the egress self-check. Poll the
  # container status (catch crash) + its own /health/liveliness from INSIDE the
  # container — :${LITELLM_PORT} is not published to the host, only on
  # skill-app-net. Fail loud with logs.
  LITELLM_HEALTH_TIMEOUT_SECS="${LITELLM_HEALTH_TIMEOUT_SECS:-30}"
  litellm_up=0
  for _ in $(seq 1 "$LITELLM_HEALTH_TIMEOUT_SECS"); do
    st=$(podman inspect --format '{{.State.Status}}' "$LITELLM_NAME" 2>/dev/null || echo missing)
    if [ "$st" != 'running' ]; then
      echo "FAIL: litellm container status='${st}' (crashed on startup — check config.yaml / deploy/litellm.env keys)"
      podman logs --tail 40 "$LITELLM_NAME" 2>/dev/null || true
      exit 1
    fi
    if podman exec "$LITELLM_NAME" python3 -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://localhost:${LITELLM_PORT}/health/liveliness',timeout=3).status==200 else 1)" 2>/dev/null; then
      echo "LiteLLM gateway:     PASS (healthy) after polling"
      litellm_up=1
      break
    fi
    sleep 1
  done
  if [ "$litellm_up" != '1' ]; then
    echo "FAIL: litellm did not become healthy within ${LITELLM_HEALTH_TIMEOUT_SECS}s"
    podman logs --tail 40 "$LITELLM_NAME" 2>/dev/null || true
    exit 1
  fi
fi

echo "=== Load image from ${TAR_FILE} ==="
podman load < "$TAR_FILE"

# Write ${REMOTE_DIR}/VERSION from the OCI labels we baked into the image
# (Dockerfile ARG VERSION/REVISION/CREATED → LABEL …). One ``cat`` answers
# "what's deployed?" with no ``podman inspect`` ceremony.
#
# Labels (not /app/VERSION) are the source of truth here: they're already
# in image metadata, so we avoid spinning up a throwaway container per
# deploy just to extract a file that holds the same three values. The
# image's own /app/VERSION still exists as an in-container shortcut
# (``podman exec <ctr> cat /app/VERSION``).
VERSION_OUT="${REMOTE_DIR}/VERSION"
_v=$(podman inspect --format '{{ index .Config.Labels "org.opencontainers.image.version" }}' "$IMAGE_TAG" 2>/dev/null || echo unknown)
_r=$(podman inspect --format '{{ index .Config.Labels "org.opencontainers.image.revision" }}' "$IMAGE_TAG" 2>/dev/null || echo unknown)
_c=$(podman inspect --format '{{ index .Config.Labels "org.opencontainers.image.created" }}' "$IMAGE_TAG" 2>/dev/null || echo unknown)
printf 'version: %s\ncommit:  %s\nbuilt:   %s\n' "$_v" "$_r" "$_c" > "$VERSION_OUT"
echo "=== Image version: ${_v} ==="

echo "=== Stop and replace container ==="
# Graceful stop FIRST: ``podman stop -t $APP_STOP_TIMEOUT`` sends SIGTERM and
# gives uvicorn up to that many seconds to run its ASGI lifespan shutdown
# (cancel periodic tasks + ``shutdown_pool`` disconnects the ``claude`` CLI
# children cleanly so they don't orphan), then podman SIGKILLs. Previously this
# was a single ``rm -f -t 0`` = immediate SIGKILL, which never let uvicorn run
# any cleanup and left orphaned CLI subprocesses (docs/91 §16.5 / docs/99).
# ``|| true`` so a missing/already-stopped container doesn't abort the deploy.
#
# Then ``rm -f -t 0`` removes it (already stopped → the -t 0 is a no-op fast
# path). The ``-t`` flag on ``rm`` requires podman >= 4.0 — Ubuntu 22.04
# default (3.4.4) rejects it.
#
# The rootlessport host-port race (``rm`` returns before the port is released,
# so the next ``podman run`` hits "address already in use") is handled by the
# explicit port-free poll loop below, NOT by skipping graceful stop.
#
# Guard with ``container exists`` so the teardown only runs when there's
# something to remove — that way any failure (storage lock, permission, etc.)
# is a real error and we let it surface instead of swallowing stderr with
# ``2>/dev/null || true``, which has bitten us before by hiding the cause
# of "name already in use" errors from the next ``podman run``.
if podman container exists "$CONTAINER_NAME"; then
  podman stop -t "$APP_STOP_TIMEOUT" "$CONTAINER_NAME" || true
  podman rm -f -t 0 "$CONTAINER_NAME"
fi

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
# compliance / forensics. claude-projects/ holds Claude Code CLI's
# per-conversation jsonl files (mounted at /root/.claude/projects) — without
# this the SDK's stored ``sdk_session_id`` in our SQLite outlives the jsonl
# file it points at across container replacement, causing ``claude --resume``
# to exit 1 with "No conversation found with session ID: ...". Only mount
# the ``projects/`` subdir, NOT the whole ``.claude/`` — settings.json,
# todos/, shell-snapshots/, and any future credentials file should stay
# inside the container so a redeploy doesn't carry over operator-local
# state or sensitive artifacts.
mkdir -p "$REMOTE_DIR/results" "$REMOTE_DIR/logs" "$REMOTE_DIR/claude-projects"

# Build podman run args based on egress-proxy mode:
#   - default (SKIP_EGRESS_PROXY!=1) : only --internal network, all egress
#     forced through squid via HTTP_PROXY/HTTPS_PROXY. NO_PROXY only covers
#     loopback + the squid hostname itself; host.containers.internal is NOT
#     in NO_PROXY because we want host:9000 traffic to also pass squid.
#   - escape hatch (SKIP_EGRESS_PROXY=1) : pre-squid topology, app on the
#     default ``podman`` network. podman 4.x netavark auto-injects
#     ``host.containers.internal`` pointing at the real host IP — no
#     ``--add-host`` override needed (the CNI 3.4.4-era ``10.88.0.1``
#     pin was wrong under rootless 4.x anyway, see squid run block above).
APP_NET_ARGS=()
if [ "$SKIP_EGRESS_PROXY" = '1' ]; then
  : # no extra args; podman default network + auto host.containers.internal
else
  APP_NET_ARGS+=(--network "$EGRESS_NETWORK")
  APP_NET_ARGS+=(-e "HTTP_PROXY=http://${SQUID_NAME}:3128")
  APP_NET_ARGS+=(-e "HTTPS_PROXY=http://${SQUID_NAME}:3128")
  # When the litellm gateway is in play, the app→litellm hop must bypass squid
  # (squid would deny the un-whitelisted internal :4000). litellm's OWN egress
  # to the LLM upstream still goes through squid (set in its container above).
  APP_NO_PROXY="localhost,127.0.0.1,${SQUID_NAME}"
  [ "$LITELLM_ENABLED" = 'yes' ] && APP_NO_PROXY="${APP_NO_PROXY},${LITELLM_NAME}"
  APP_NET_ARGS+=(-e "NO_PROXY=${APP_NO_PROXY}")
fi

# Per-caller token registry: mount the tokens file into the container when it
# exists so a ``.env`` ``API_AUTH_TOKENS_FILE=/app/tokens.toml`` can resolve it.
# Absent → no-op: single-``API_AUTH_TOKEN`` mode is unaffected. When both are set
# the loader keeps API_AUTH_TOKEN as the "default" caller (file has no [default]).
TOKENS_MOUNT=()
[ -f "$REMOTE_DIR/tokens.toml" ] && TOKENS_MOUNT+=(-v "$REMOTE_DIR/tokens.toml:/app/tokens.toml:ro,Z")

podman run -d \
  --name "$CONTAINER_NAME" \
  "${APP_NET_ARGS[@]}" \
  -p "$PORT:8000" \
  -v "$REMOTE_DIR/results:/app/results" \
  -v "$REMOTE_DIR/logs:/app/logs" \
  -v "$REMOTE_DIR/claude-projects:/root/.claude/projects" \
  "${TOKENS_MOUNT[@]}" \
  --env-file "$REMOTE_DIR/.env" \
  --restart unless-stopped \
  --stop-timeout "$APP_STOP_TIMEOUT" \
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
HEALTH_PASS=0
for i in $(seq 1 "$HEALTH_TIMEOUT_SECS"); do
  HTTP=$(curl -s -o /dev/null -w '%{http_code}' "http://localhost:${PORT}/health" || true)
  if [ "$HTTP" = '200' ]; then
    echo "Health check:        PASS (HTTP 200) after ${i}s"
    HEALTH_PASS=1
    break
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

if [ "$HEALTH_PASS" != '1' ]; then
  echo 'FAIL: health loop exited without success'
  exit 1
fi

# --- Egress proxy self-check (skip when proxy bypass is opted in) -----------
# Confirms two invariants on every deploy:
#   1. The *actually configured* LLM upstream is reachable through squid
#      (non-000 response).  Reads ANTHROPIC_BASE_URL from .env so when the
#      operator switches model providers (e.g. anthropic → kimi → minimax)
#      this probe automatically follows — earlier versions hardcoded
#      ``api.anthropic.com`` and gave a false PASS when the new host was
#      missing from deploy/squid.conf.
#   2. Non-whitelisted public domains are denied (squid returns 403).
# Catches the silent-bypass class of bugs where HTTPS_PROXY isn't honored
# by some HTTP client in the stack — without this probe a regression would
# go unnoticed until a real exfil attempt.
if [ "$SKIP_EGRESS_PROXY" != '1' ]; then
  echo ''
  echo '=== Egress proxy self-check ==='

  # Pull the configured LLM upstream from .env. Falls back to the public
  # Anthropic endpoint when unset — matches the SDK's own default and
  # preserves behavior for deploys that don't override ANTHROPIC_BASE_URL.
  # Strip surrounding quotes and trailing slash so URL composition below
  # stays consistent regardless of how the operator wrote the .env line.
  CONFIGURED_BASE_URL=$(grep -E '^[[:space:]]*ANTHROPIC_BASE_URL=' "$REMOTE_DIR/.env" 2>/dev/null \
    | tail -1 | cut -d'=' -f2- | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//' -e 's/^["'\'']//' -e 's/["'\'']$//' -e 's:/*$::')
  WHITELIST_PROBE_URL="${CONFIGURED_BASE_URL:-https://api.anthropic.com}/v1/"

  # HTTPS via proxy uses CONNECT — when squid denies CONNECT, the probe
  # reports 000 (no HTTP transaction completed) even though squid returned
  # 403. To get a stable 403 readout for the deny case, probe with plain
  # http:// — squid then returns 403 in-band. The whitelist probe still
  # uses https:// because we want to confirm CONNECT tunneling end-to-end,
  # not just GET via proxy.
  #
  # The app image is python:3.12-slim and doesn't ship curl, so we drive
  # the probe from inside the container via stdlib urllib.request — it
  # honors HTTP_PROXY/HTTPS_PROXY env exactly like curl does. urllib
  # raises HTTPError for non-2xx responses, which we map back to the
  # status code; any other exception (connection refused, CONNECT tunnel
  # denied, DNS failure) prints 000.
  PROBE_PY='import urllib.request, urllib.error, sys
url = sys.argv[1]
try:
    r = urllib.request.urlopen(url, timeout=12)
    print(r.status)
except urllib.error.HTTPError as e:
    print(e.code)
except Exception:
    print("000")
'
  # Retry the whitelist probe — right after image swap the first podman-DNS
  # lookup of `skill-squid` plus squid's cold CONNECT/TLS path can exceed
  # urllib's timeout, producing a false-negative 000. The deny probe never
  # hits this (plain http:// returns 403 in-band before any TLS), so retry
  # only the whitelist arm.
  ALLOWED='000'
  for attempt in 1 2 3; do
    ALLOWED=$(podman exec "$CONTAINER_NAME" \
      python3 -c "$PROBE_PY" "$WHITELIST_PROBE_URL" 2>/dev/null || echo '000')
    [ "$ALLOWED" != '000' ] && break
    sleep 2
  done
  BLOCKED=$(podman exec "$CONTAINER_NAME" \
    python3 -c "$PROBE_PY" "http://example.com/" 2>/dev/null || echo '000')

  echo "  whitelist (${WHITELIST_PROBE_URL}): HTTP ${ALLOWED}  (expect non-000)"
  echo "  blocked   (http://example.com):        HTTP ${BLOCKED}  (expect 403)"

  if [ "$ALLOWED" = '000' ] || [ "$BLOCKED" != '403' ]; then
    echo 'FAIL: egress proxy not enforcing expected policy'
    if [ "$ALLOWED" = '000' ]; then
      echo "       ${WHITELIST_PROBE_URL} unreachable — check deploy/squid.conf"
      echo "       public_whitelist for the host derived from ANTHROPIC_BASE_URL."
    fi
    echo '--- squid logs (tail) ---'
    podman logs --tail 30 "$SQUID_NAME" 2>/dev/null || true
    exit 1
  fi

  # With the litellm gateway, the whitelist probe above only proved app→litellm
  # (that hop bypasses squid by design). The real public egress is
  # litellm→upstream. Multi-upstream: one api_base per model_name in
  # litellm.config.yaml — pull them from the gateway's own mounted config
  # (litellm ships pyyaml) and probe EACH through squid from the litellm
  # container (same urllib PROBE_PY + HTTPS_PROXY env as the app probe).
  if [ "$LITELLM_ENABLED" = 'yes' ]; then
    mapfile -t UPSTREAMS < <(podman exec "$LITELLM_NAME" python3 -c "
import yaml
d = yaml.safe_load(open('/app/config.yaml'))
seen = set()
for m in d.get('model_list', []):
    b = (m.get('litellm_params') or {}).get('api_base')
    if b and b not in seen:
        seen.add(b); print(b.rstrip('/'))
" 2>/dev/null)
    if [ "${#UPSTREAMS[@]}" -eq 0 ]; then
      echo 'FAIL: no api_base found in deploy/litellm.config.yaml model_list'
      podman logs --tail 30 "$LITELLM_NAME" 2>/dev/null || true
      exit 1
    fi
    for up in "${UPSTREAMS[@]}"; do
      GW_UP='000'
      for attempt in 1 2 3; do
        GW_UP=$(podman exec "$LITELLM_NAME" python3 -c "$PROBE_PY" "${up}/models" 2>/dev/null || echo '000')
        [ "$GW_UP" != '000' ] && break
        sleep 2
      done
      echo "  litellm→upstream (${up}/models via squid): HTTP ${GW_UP}  (expect non-000)"
      if [ "$GW_UP" = '000' ]; then
        echo "FAIL: litellm cannot reach upstream ${up} through squid"
        echo '       add its host to deploy/squid.conf public_whitelist (§1.2).'
        podman logs --tail 30 "$SQUID_NAME" 2>/dev/null || true
        podman logs --tail 30 "$LITELLM_NAME" 2>/dev/null || true
        exit 1
      fi
    done
  fi

  echo 'Egress proxy:        PASS'
fi

exit 0
