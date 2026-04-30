# =============================================================================
# Stage 1 — Dependencies
# =============================================================================
FROM python:3.12-slim AS deps

WORKDIR /app
RUN pip install uv

COPY pyproject.toml uv.lock* ./
RUN uv sync --frozen --no-install-project

# =============================================================================
# Stage 2 — Build
# =============================================================================
FROM deps AS build

COPY src/ ./src/
COPY skills_lib/ ./skills_lib/
COPY external/ ./external/

# =============================================================================
# Stage 3 — Runtime
# =============================================================================
FROM python:3.12-slim AS runtime

# Security: run as non-root
RUN useradd --create-home --shell /bin/bash appuser

WORKDIR /app

# Install only runtime deps
COPY --from=deps /app/.venv /app/.venv
ENV PATH="/app/.venv/bin:$PATH"

# Copy source (omit tests, docs, etc.)
COPY --from=build /app/src/ ./src/
COPY --from=build /app/skills_lib/ ./skills_lib/
COPY --from=build /app/external/ ./external/
COPY --chown=appuser:appuser .env.example ./

# Prepare writable directories for the app user
RUN mkdir -p /app/logs /app/results && \
    chown -R appuser:appuser /app/logs /app/results

USER appuser

EXPOSE 8000

# Health check
HEALTHCHECK --interval=30s --timeout=10s --start-period=5s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/health')" || exit 1

# Default: production mode (UVICORN_RELOAD must be explicitly false)
ENV UVICORN_RELOAD=false
ENTRYPOINT ["uvicorn", "api.main:app", "--host", "0.0.0.0", "--port", "8000"]
