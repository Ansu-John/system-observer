# ────────────────────────────────────────────────────────────────────────────
# Stage 1 — Builder
# ────────────────────────────────────────────────────────────────────────────
FROM python:3.12-slim AS builder

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=0 \
    UV_PROJECT_ENVIRONMENT="/app/.venv" \
    PATH="/root/.local/bin:$PATH"

RUN pip install --no-cache-dir uv && uv --version

WORKDIR /app

# Install system deps required for building psycopg2 / asyncpg C extensions
RUN apt-get update && \
    apt-get install -y --no-install-recommends \
        build-essential \
        libpq-dev \
        && rm -rf /var/lib/apt/lists/*

# Install dependencies (layer is cached while pyproject.toml stays unchanged)
COPY pyproject.toml .python-version ./
RUN uv sync --frozen --no-dev

# ────────────────────────────────────────────────────────────────────────────
# Stage 2 — Runtime
# ────────────────────────────────────────────────────────────────────────────
FROM python:3.12-slim AS runtime

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app

# Runtime system deps only (libpq for asyncpg)
RUN apt-get update && \
    apt-get install -y --no-install-recommends \
        libpq5 \
        ca-certificates \
        && rm -rf /var/lib/apt/lists/*

COPY --from=builder /app/.venv ./.venv
COPY app/ ./app/

# Non-root user
RUN groupadd -r observer && useradd -r -g observer -d /app -s /sbin/nologin observer && \
    chown -R observer:observer /app
USER observer

EXPOSE 8000

HEALTHCHECK --interval=15s --timeout=5s --start-period=30s --retries=3 \
    CMD python -c "import httpx; httpx.get('http://localhost:8000/health', timeout=3)"

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "2"]