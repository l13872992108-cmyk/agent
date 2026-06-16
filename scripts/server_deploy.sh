#!/usr/bin/env bash
# GHCR-pull deploy path (the production happy path).
#
# Pulls a tagged image from ghcr.io that was published by
# .github/workflows/docker-release.yml on a ``v*.*.*`` tag push, replaces
# the running container, and verifies /health + egress proxy policy.
#
# Usage:
#   VERSION=v1.2.3 bash server_deploy.sh    # specific tag
#   VERSION=latest bash server_deploy.sh    # latest tag (set by docker-release.yml)
#   bash server_deploy.sh                   # default: latest
#
# Required prep (one-time):
# - ``podman login ghcr.io`` with a GHCR-read PAT.
# - ``.env`` populated in REMOTE_DIR (see .env.example).
# - ``deploy/squid.conf`` placed under REMOTE_DIR/deploy/ — the squid
#   container reads it as the egress whitelist. The first deploy can copy
#   it from the repo via: ``scp deploy/squid.conf <host>:<REMOTE_DIR>/deploy/``.
#   Subsequent deploys reuse the file in place; pass SKIP_EGRESS_PROXY=1
#   to bypass squid for emergency rollbacks.

set -euo pipefail

VERSION="${VERSION:-latest}"
GHCR_REPO="${GHCR_REPO:-ghcr.io/ys-insight/agent-skill-platform}"   # adjust to your org/repo
IMAGE="${IMAGE:-${GHCR_REPO}:${VERSION}}"
CONTAINER_NAME="${CONTAINER_NAME:-agent-skill-platform}"
REMOTE_DIR="${REMOTE_DIR:-/home/platform/svr/agent-skill-platform}"
PORT="${PORT:-8000}"
# Graceful-shutdown budget (seconds) for ``podman stop`` / ``--stop-timeout``.
# See the same knob in server_load_and_run.sh for the full rationale (lets
# uvicorn run its ASGI lifespan shutdown so the ``claude`` CLI children don't
# orphan; was effectively 0 via ``rm -f -t 0``). docs/91 §16.5 / docs/99.
APP_STOP_TIMEOUT="${APP_STOP_TIMEOUT:-30}"

# --- Egress proxy (squid) configuration -------------------------------------
# Architecture: app container has only an --internal network (no default
# route to internet); squid is dual-homed (--internal + podman default
# bridge) and gates all outbound traffic against deploy/squid.conf.
#
# SKIP_EGRESS_PROXY=1 reverts to the pre-squid topology (app on default
# podman network, direct egress) — kept as an escape hatch for emergency
# rollbacks in case the proxy path misbehaves.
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

cd "$REMOTE_DIR"

if [ "$SKIP_EGRESS_PROXY" != '1' ]; then
  SQUID_CONF="$REMOTE_DIR/deploy/squid.conf"
  if [ ! -f "$SQUID_CONF" ]; then
    echo "FAIL: ${SQUID_CONF} missing"
    echo "      Place deploy/squid.conf under \$REMOTE_DIR/deploy/ before deploying,"
    echo "      or set SKIP_EGRESS_PROXY=1 to bypass (NOT for production)."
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

echo "=== Pull image: ${IMAGE} ==="
podman pull "${IMAGE}"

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
  APP_NET_ARGS+=(-e "NO_PROXY=localhost,127.0.0.1,${SQUID_NAME}")
fi

# Per-caller token registry: mount the tokens file into the container when it
# exists so a ``.env`` ``API_AUTH_TOKENS_FILE=/app/tokens.toml`` can resolve it.
# Absent → no-op (single-``API_AUTH_TOKEN`` mode unaffected). Must mirror the
# same mount in server_load_and_run.sh — both are independent ``podman run``
# sites; whichever deploy path runs must mount the file or the loader fail-loud
# crashes on startup when API_AUTH_TOKENS_FILE is set in .env.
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
  "${IMAGE}"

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
echo "Image:               ${IMAGE}"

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
  echo 'Egress proxy:        PASS'
fi

exit 0
