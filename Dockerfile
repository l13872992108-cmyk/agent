# syntax=docker/dockerfile:1
FROM python:3.12-slim-bookworm AS builder

WORKDIR /app

# Install uv
RUN pip install --no-cache-dir uv

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-install-project --no-dev

# Node dependency stage — install pptxgenjs with the official node toolchain.
# Isolated here so the final image never needs npm or the Debian nodejs apt
# tree (~370 micro-packages, slow + mirror-flaky). pptxgenjs is pure JS.
FROM node:22-bookworm-slim AS nodedeps
RUN npm install -g --prefix /opt/node pptxgenjs

FROM python:3.12-slim-bookworm

# OCI image metadata — passed from CI (.github/workflows/docker-release.yml).
# Read with: podman inspect <img> --format '{{index .Labels "org.opencontainers.image.version"}}'
ARG VERSION=dev
ARG REVISION=unknown
ARG CREATED=
LABEL org.opencontainers.image.title="agent-skill-platform" \
      org.opencontainers.image.source="https://github.com/YS-Insight/agent-skill-platform" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.revision="${REVISION}" \
      org.opencontainers.image.created="${CREATED}"

WORKDIR /app

# Bake a self-describing VERSION file so an operator on the server reads
# the deployed identity with a single ``cat ${REMOTE_DIR}/VERSION`` (rather
# than ``podman inspect``-and-parse-labels). Three columns:
#   version: git describe output — ``<tag>`` on a clean release,
#            ``<tag>-<n>-g<sha>`` mid-tag, ``<sha>`` if no tags,
#            ``-dirty`` suffix when the working tree had uncommitted changes
#   commit:  full git SHA (auditable; first 8 chars suffice for human use)
#   built:   build timestamp in UTC ISO-8601
# Same data lives in the OCI labels above (canonical); this file is the
# human-readable shortcut. Column-padded for tidy ``cat`` output.
RUN printf 'version: %s\ncommit:  %s\nbuilt:   %s\n' \
    "${VERSION}" "${REVISION}" "${CREATED}" > /app/VERSION

# Copy virtual environment from builder
COPY --from=builder /app/.venv /app/.venv
ENV PATH="/app/.venv/bin:$PATH"

# Node.js for the pptx-generator skill (``node compile.js``; pptxgenjs is pure
# JS). Copy the node binary + pptxgenjs from the official node image instead of
# apt-installing nodejs/npm — no Debian node package tree, no npm in the runtime
# image. The base python:slim already ships libstdc++6/libgcc-s1, node's only
# extra runtime libs. NODE_PATH lets ``require('pptxgenjs')`` resolve from any
# workspace cwd.
COPY --from=node:22-bookworm-slim /usr/local/bin/node /usr/local/bin/node
COPY --from=nodedeps /opt/node/lib/node_modules /usr/local/lib/node_modules
ENV NODE_PATH=/usr/local/lib/node_modules

# Copy source code + skill assets
COPY src/ ./src/
COPY project_sources/ ./project_sources/
COPY skills/ ./skills/

# uvicorn imports ``api.main`` but the package lives under /app/src — without
# PYTHONPATH the import fails before app.py's own sys.path bootstrap can run.
ENV PYTHONPATH=/app/src
ENV TZ=Asia/Shanghai
ENV PYTHONUNBUFFERED=1
ENV UVICORN_RELOAD=false

# Lifespan's ``regenerate_all`` writes per-project workspaces here on every
# boot (diff-sync from project_sources/); ``logs/`` and ``results/`` are
# the persistent volumes (mounted at deploy time).
RUN mkdir -p /app/projects /app/logs /app/results

EXPOSE 8000

# start-period covers DB init + regenerate_all + frontmatter validation
# in lifespan. 10s is the bare minimum; our datavibe-shaped workloads
# typically finish boot in 5-10s but can spike on first run.
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
  CMD python3 -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/health')" || exit 1

# Single-process uvicorn — sufficient for async LLM-bound workloads
CMD ["uvicorn", "api.main:app", "--host", "0.0.0.0", "--port", "8000"]
