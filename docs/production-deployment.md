# Production Deployment Guide

## Overview

The Agent Skill Platform is a Python FastAPI service that runs Claude Code agents as skills. It is stateless at the request level (SDK clients are pooled) but uses in-process memory for session tracking and local filesystem for result persistence.

---

## Prerequisites

- Docker & Docker Compose **v2+**
- Python **3.12+** (if running without Docker)
- `uv` (installed automatically in the Docker image)
- Redis **7+** (optional, only needed for distributed rate limiting across multiple replicas)

---

## Quick Start (Docker)

```bash
# 1. Copy and fill in environment variables
cp .env.example .env

# 2. Start all services (API + Redis + Nginx)
docker compose up -d

# 3. Verify health
curl http://localhost/health
```

That's it. Nginx proxies port 80 → API on 8000.

---

## Environment Variables

### Required

| Variable | Description |
|----------|-------------|
| `ANTHROPIC_API_KEY` | Anthropic API key for Claude. **Required.** |

### Optional (Authentication)

| Variable | Default | Description |
|----------|---------|-------------|
| `ANTHROPIC_AUTH_TOKEN` | — | MiniMax-compatible token |
| `ANTHROPIC_BASE_URL` | — | Custom API base URL |
| `DASHSCOPE_API_KEY` | — | Aliyun DashScope key. When set, mounts qwen-search MCP server |
| `YSINSIGHT_KNOWLEDGE_QA_TOKEN` | — | MCP service auth token |

### Optional (API Server)

| Variable | Default | Description |
|----------|---------|-------------|
| `CORS_ALLOWED_ORIGINS` | _(empty)_ | Comma-separated list of allowed origins, e.g. `https://app.example.com`. **Must not be `*`.** |
| `RATE_LIMIT_STORAGE_URL` | _(in-memory)_ | Redis URI for distributed rate limits, e.g. `redis://redis:6379`. See [Rate Limits](#rate-limits). |
| `UVICORN_RELOAD` | `false` | **Must be `false` in production.** Enables auto-reload on code changes. |

---

## Architecture

```
                         ┌─────────────────────────────────┐
                         │            nginx                │
                         │  (reverse proxy, TLS, gzip)    │
                         │        :80  /  :443            │
                         └───────────────┬─────────────────┘
                                         │
                          ┌──────────────▼──────────────────┐
                          │         api container            │
                          │  uvicorn (1 worker recommended)  │
                          │  Port 8000                       │
                          │                                  │
                          │  • Claude SDK subprocess pool   │
                          │  • Session store (in-memory)     │
                          │  • Rate limiter (slowapi)        │
                          │  • Audit log (daily rotate)      │
                          └──────────────┬──────────────────┘
                                         │
                          ┌──────────────▼──────────────────┐
                          │         redis (optional)         │
                          │  Port 6379                       │
                          │  Used for distributed rate limit  │
                          └─────────────────────────────────┘

Local filesystem volumes:
  ./results/   ← session outputs, artifacts, attachments
  ./logs/      ← app.log + agent_audit.log (daily rotated)
```

---

## Running Without Docker

```bash
# Install dependencies
uv sync

# Verify the app starts
uv run uvicorn api.main:app --host 0.0.0.0 --port 8000

# Production (no reload, 1 worker)
uv run uvicorn api.main:app --host 0.0.0.0 --port 8000 --workers 1
```

**NOTE**: Do not use `--reload` in production. The Dockerfile sets `UVICORN_RELOAD=false` by default.

---

## Rate Limits

All `/api/v1/` endpoints are protected by `slowapi`:

| Endpoint | Limit |
|----------|-------|
| `POST .../start` | 20 / minute |
| `POST .../run` | 20 / minute |
| `POST .../chat` | 60 / minute |
| All others | 100 / minute |

**Single-replica** (no Redis): rate limits reset on server restart.

**Multi-replica**: set `RATE_LIMIT_STORAGE_URL=redis://redis:6379` in `.env`. Redis is defined in `docker-compose.yml` under the `redis` service.

---

## HTTPS / TLS

1. Mount your TLS certificate and key into the nginx container:

   ```yaml
   # docker-compose.yml — nginx service
   volumes:
     - ./deploy/certs/fullchain.pem:/etc/nginx/certs/fullchain.pem:ro
     - ./deploy/certs/privkey.pem:/etc/nginx/certs/privkey.pem:ro
   ```

2. Uncomment the HTTPS server block in `deploy/nginx.conf`.

3. Restart: `docker compose up -d nginx`

---

## Health Check

```
GET /health → {"status": "ok"}
```

Returns `200` when the service is ready. Use this for:

- Kubernetes liveness/readiness probes
- Load balancer health checks
- Docker `HEALTHCHECK`

---

## Session Storage (In-Memory)

Sessions are stored in-process memory (`_sessions` dict). This means:

- **Sessions persist** across API calls (multi-turn conversations work).
- **Sessions are lost** if the API process restarts.
- **Multi-worker uvicorn is not supported** — each worker has its own session store, so sessions created in one worker are invisible to others.

**Recommendation**: Run with `--workers 1` (the default in the Dockerfile). For multi-replica, use a shared session store (not implemented yet).

---

## Result Persistence

Session outputs are written to `results/` on the host filesystem (mapped via Docker volume):

```
results/
  _registry.json         ← global resource manifest (resource_id → file path)
  {session_id}/
    workspace/           ← per-session copy of projects/{name}/ (skill cwd)
    {artifact_1}.html    ← files copied here from workspace at done=true
    {artifact_2}.csv
    ...
```

`_registry.json` lives at `results/` root (single global file), not per-session. Files inside `{session_id}/workspace/` are the live working copy used by the Claude Code subprocess; files at `{session_id}/<filename>` are the registered, downloadable artifacts.

### Retention Policy

**Automatic cleanup is built in.** The API runs an hourly background task that evicts:
- `results/{session_id}/` directories with `mtime` older than `RESULTS_TTL_HOURS` (default 168h = 7 days)
- Completed/closed sessions in memory older than `SESSION_TTL_HOURS` (default 24h)

An initial sweep also runs on startup. Both TTLs are env-var configurable:

```bash
# In .env or compose env
RESULTS_TTL_HOURS=168    # results/ directory retention
SESSION_TTL_HOURS=24     # in-memory session metadata retention
```

To force-evict on demand, restart the service (startup sweep runs immediately) or shorten `RESULTS_TTL_HOURS`. A separate cron job is not required.

---

## Log Files

| File | Rotation | Contents |
|------|----------|----------|
| `logs/app.log` | Daily | All HTTP request/response logs |
| `logs/agent_audit.log` | Daily, keeps all | All tool events (PreToolUse, PostToolUse, etc.) |

Both rotate at midnight. `agent_audit.log` keeps all historical files (`backupCount=0`).

---

## Known Limitations

| Item | Status | Workaround |
|------|--------|------------|
| In-memory session store | Will lose sessions on restart | Single-replica deployment |
| No automatic results cleanup | Disk growth over time | Cron job to `rm -rf` old dirs |
| No horizontal scaling | Single-replica only | Not recommended for multi-worker |
| No OAuth / API key auth | Open API | Deploy behind an auth proxy (e.g. AuthBoss, Kong) |

---

## CI/CD Checklist

Before deploying to production:

- [ ] `ANTHROPIC_API_KEY` set in environment
- [ ] `CORS_ALLOWED_ORIGINS` set to your frontend domain(s)
- [ ] `UVICORN_RELOAD=false` confirmed
- [ ] `docker compose up -d` succeeds
- [ ] `curl http://localhost/health` returns `{"status":"ok"}`
- [ ] A test skill run completes successfully
- [ ] `logs/agent_audit.log` is being written to
- [ ] Retention cron job scheduled for `results/`
- [ ] TLS configured (HTTPS in front of nginx)
- [ ] Monitoring/alerts set up (watch `logs/app.log` for ERRORs)
