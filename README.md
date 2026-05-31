# System Observer

**Time-Series AI System Observer** — an intelligent observability platform that ingests system metrics into TimescaleDB and exposes an AI-powered diagnostic agent via FastAPI and the Model Context Protocol (MCP).

## Overview

System Observer bridges time-series databases with LLM-based diagnostic reasoning. It ingests metrics (CPU, memory, disk, network) into a TimescaleDB hypertable, provides statistical analysis through typed MCP tools (`calculate_moving_average`, `detect_outliers`, `trend_analysis`), and orchestrates diagnostics through a LangGraph supervisor agent.

## Key Features

- **📊 Time-Series Ingestion** — Batch-ingest metrics into a TimescaleDB hypertable with automatic compression policies.
- **🔍 AI Diagnostics** — LangGraph agent classifies natural-language queries, invokes MCP tools, and returns structured diagnostic reports.
- **📈 Advanced SQL Analytics** — Uses TimescaleDB `time_bucket`, `PERCENTILE_CONT`, `regr_slope`/`regr_r2` for windowed aggregations, outlier detection, and trend analysis.
- **⚡ Redis Caching & Throttling** — Identical queries within the same time window are cached; excessive duplicate requests are rate-limited (HTTP 429).
- **🐳 Production-Grade** — Multi-stage Docker build, Kubernetes manifest (ArgoCD-ready), CI with Ruff + Pyright.

## Technology Stack

| Layer | Technology |
|-------|-----------|
| **Language** | Python 3.12 |
| **API** | FastAPI, Pydantic v2 |
| **Database** | TimescaleDB (PostgreSQL 17 + pg_later) |
| **ORM** | SQLAlchemy 2.0 (fully async) |
| **Agent** | LangGraph, FastMCP, Anthropic Claude |
| **Cache** | Redis 7 (async) |
| **Quality** | Ruff, Pyright, Pytest |
| **DevOps** | Docker, Kubernetes, ArgoCD |

## Architecture

```
┌──────────────┐     ┌──────────────────┐     ┌───────────────────┐
│   Client     │────▶│  FastAPI Server   │────▶│  LangGraph Agent  │
│ (curl / app) │     │  (app/main.py)    │     │  (agent/)         │
└──────────────┘     └──────────────────┘     └───────────────────┘
                              │                         │
                              ▼                         ▼
                     ┌────────────────┐      ┌──────────────────┐
                     │  Redis Cache    │      │  FastMCP Server   │
                     │  (app/cache.py) │      │  (mcp/server.py)  │
                     └────────────────┘      └──────────────────┘
                                                      │
                                                      ▼
                                             ┌──────────────────┐
                                             │  MCP Queries      │
                                             │  (mcp/queries.py) │
                                             └──────────────────┘
                                                      │
                                                      ▼
                                             ┌──────────────────┐
                                             │  TimescaleDB      │
                                             │  (system_metrics  │
                                             │   hypertable)     │
                                             └──────────────────┘
```

### Agent Workflow

```
[INTAKE] → [CLASSIFY] → [MCP TOOLS] → [ANALYZE] → [RESPOND]
                 ↑                           │
                 └── retry/refine ────────────┘
```

## Getting Started

### Prerequisites

- Docker & Docker Compose v3.9+
- Python 3.12 (for local development)

### Local Development (Docker Compose)

```bash
# Start all services
docker compose up -d

# Wait for dependencies to become healthy, then seed sample metrics
uv run python scripts/seed_metrics.py

# Verify the API is running
http://localhost:8000/docs
```

### Ingest Metrics

```bash
curl -X POST http://localhost:8000/api/v1/ingest \
  -H "Content-Type: application/json" \
  -d '{
    "metrics": [
      {
        "timestamp": "2025-06-01T12:00:00Z",
        "metric_name": "cpu_usage",
        "value": 78.5,
        "dimensions": {"host": "web-001", "region": "us-east-1"}
      }
    ]
  }'
```

### Run Diagnostics

```bash
curl -X POST http://localhost:8000/api/v1/analyze \
  -H "Content-Type: application/json" \
  -d '{
    "query": "Analyse CPU usage trends and detect outliers over the last hour"
  }'
```

### Health Check

```bash
curl http://localhost:8000/health
curl http://localhost:8000/readiness
```

## API Endpoints

| Method | Path | Description |
|--------|------|-------------|
| GET | `/health` | Liveness probe |
| GET | `/readiness` | Readiness probe (checks DB + Redis) |
| POST | `/api/v1/ingest` | Batch-ingest metrics |
| GET | `/api/v1/metrics` | List distinct metric names |
| POST | `/api/v1/analyze` | Run AI-powered diagnostics |

## MCP Tools (FastMCP)

Available via the LangGraph agent tool-calling mechanism:

| Tool | Description |
|------|-------------|
| `calculate_moving_average` | Time-bucketed window aggregation (avg, stddev, median, min, max) |
| `detect_outliers` | Z-score based anomaly detection |
| `trend_analysis` | Linear regression over time-buckets (slope, R², direction) |
| `get_metrics_list` | Discover available metric names |

## Deployment

### Kubernetes (ArgoCD)

```bash
# Apply the manifest
kubectl apply -f deployment.yaml

# Or point ArgoCD at this repo and let it sync
```

The manifest includes:
- `Deployment` with 2 replicas (HPA scaling 2-8)
- `Service` (ClusterIP)
- `ConfigMap` & `Secret` for configuration
- Liveness + readiness probes
- Resource requests/limits

### Environment Variables

All prefixed with `OBS_`:

| Variable | Default | Description |
|----------|---------|-------------|
| `OBS_DATABASE_URL` | `postgresql+asyncpg://...` | TimescaleDB connection string |
| `OBS_REDIS_URL` | `redis://localhost:6379/0` | Redis connection string |
| `OBS_CACHE_TTL_SECONDS` | `300` | Cache TTL |
| `OBS_CACHE_MAX_REQUESTS` | `10` | Max identical requests per TTL |
| `OBS_LOG_LEVEL` | `info` | Log level |
| `OBS_AGENT_MODEL_NAME` | `claude-sonnet-4-6` | LangGraph LLM model |

## Development

```bash
# Install dependencies
uv sync --all-extras

# Lint
uv run ruff check app/
uv run ruff format app/
uv run pyright app/

# Test
uv run pytest tests/ -v --cov=app

# Run locally (requires TimescaleDB + Redis on localhost)
uv run uvicorn app.main:app --reload
```

## License

MIT