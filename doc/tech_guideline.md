# Technical Guideline

> Developer maintenance guide for the System Observer project.
> Target audience: engineers extending, debugging, or operating this platform.

---

## Table of Contents

1. [Project Structure](#project-structure)
2. [File-by-File Reference](#file-by-file-reference)
3. [Database Schema & TimescaleDB](#database-schema--timescaledb)
4. [MCP Query Layer](#mcp-query-layer)
5. [LangGraph Agent](#langgraph-agent)
6. [Caching & Throttling](#caching--throttling)
7. [Troubleshooting](#troubleshooting)
8. [Enhancement Guide](#enhancement-guide)
9. [Testing Strategy](#testing-strategy)
10. [Deployment Verification](#deployment-verification)

---

## Project Structure

```
system-observer/
├── app/
│   ├── __init__.py
│   ├── main.py              # FastAPI factory + lifespan orchestrator
│   ├── settings.py          # Pydantic BaseSettings (env prefix OBS_)
│   ├── models.py            # SQLAlchemy 2.0 ORM + TimescaleDB DDL
│   ├── database.py          # Async engine, sessions, context managers
│   ├── cache.py             # Redis connection pool & cache/throttle operations
│   ├── schemas.py           # Pydantic v2 request/response models
│   ├── middlewares.py       # Request-ID, response-time middlewares
│   ├── routers/
│   │   ├── health.py        # /health, /readiness probes
│   │   ├── telemetry.py     # POST /api/v1/ingest, GET /api/v1/metrics
│   │   └── analysis.py      # POST /api/v1/analyze (agent endpoint)
│   ├── mcp/
│   │   ├── server.py        # FastMCP tool definitions
│   │   └── queries.py       # Raw SQL TimescaleDB aggregations
│   └── agent/
│       ├── state.py         # AgentState TypedDict
│       ├── nodes.py         # LangGraph nodes (intake, classify, analyze, respond)
│       └── workflow.py      # StateGraph topology + compilation
├── scripts/
│   └── seed_metrics.py      # Metric seeder for TimescaleDB
├── Dockerfile               # Multi-stage build
├── docker-compose.yml       # App + TimescaleDB + Redis
├── deployment.yaml          # Kubernetes manifest (ArgoCD)
├── pyproject.toml           # Dependencies, Ruff, Pyright, Pytest config
└── README.md
```

---

## File-by-File Reference

### `app/settings.py`

Pydantic `BaseSettings` with `env_prefix = "OBS_"`. Defines:

| Field | Type | Default | Purpose |
|-------|------|---------|---------|
| `DATABASE_URL` | `str` | asyncpg URL | TimescaleDB connection |
| `REDIS_URL` | `str` | `redis://...` | Redis connection |
| `MCP_SERVER_HOST/PORT` | `str/int` | `0.0.0.0:8100` | FastMCP binding |
| `CACHE_TTL_SECONDS` | `int` | `300` | Redis cache expiry |
| `CACHE_MAX_REQUESTS` | `int` | `10` | Request throttle cap |
| `AGENT_MODEL_NAME` | `str` | `claude-sonnet-4-6` | LangGraph LLM |
| `SERVER_HOST/PORT` | `str/int` | `0.0.0.0:8000` | FastAPI binding |

**Troubleshooting:**
- Missing env vars → `pydantic-settings` falls back to defaults, not errors. Set `OBS_` explicitly in your environment or `.env`.
- Invalid `DATABASE_URL` → `create_async_engine` will fail silently at import time but raise on first `execute()`. Test with `/readiness`.

### `app/models.py`

SQLAlchemy 2.0 `DeclarativeBase` with one table: `system_metrics`.

**Columns:**

| Column | Type | Constraints | Notes |
|--------|------|-------------|-------|
| `id` | `BIGINT` | PK, autoincrement | Surrogate key |
| `timestamp` | `TIMESTAMPTZ` | NOT NULL, indexed | Hypertable partition column |
| `metric_name` | `VARCHAR(255)` | NOT NULL | Composite index w/ timestamp |
| `value` | `DOUBLE PRECISION` | NOT NULL | Metric observation |
| `dimensions` | `JSONB` | NOT NULL, default `{}` | GIN-indexed tags/host/region |

**Indexes:**
- `ix_system_metrics_metric_time` — B-tree on `(metric_name, timestamp)` for range queries per metric.
- `ix_system_metrics_dimensions` — GIN on `dimensions` for JSONB containment queries.

**DDL Event Listener:**
`_create_hypertable()` runs after table creation:
1. `SELECT create_hypertable('system_metrics', 'timestamp', chunk_time_interval => INTERVAL '1 day')`
2. `ALTER TABLE ... SET (timescaledb.compress, timescaledb.compress_segmentby = 'metric_name')`
3. `SELECT add_compression_policy('system_metrics', INTERVAL '7 days')`

**Enhancement:**
- Add a `chunk_time_interval` that matches your data volume. 1 day works for most ingest rates; adjust to `INTERVAL '6 hours'` for high-frequency (>10K pts/sec) feeds.
- Add retention policy via `add_retention_policy('system_metrics', INTERVAL '90 days')`.
- Add more indexes if you filter by `dimensions->>'host'` frequently — consider a partial index.

### `app/database.py`

**Key functions:**

| Function | Purpose |
|----------|---------|
| `create_engine()` | Builds `AsyncEngine` with pool_size=20, max_overflow=10, pool_pre_ping=True, pool_recycle=3600 |
| `init_db(engine)` | Runs `Base.metadata.create_all` (triggers hypertable DDL) |
| `setup_session_factory(engine)` | Creates module-level `async_sessionmaker` singleton |
| `get_session()` | FastAPI dependency yielding an `AsyncSession` |
| `connection_manager()` | Context manager for FastAPI lifespan: create_engine → init_db → setup_factory → yield → dispose |

**Troubleshooting:**
- `pool_size` too low + high concurrency → `TimeoutError` waiting for pool connection. Raise `pool_size` or add replicas.
- `pool_pre_ping=True` adds ~1ms latency per connection checkout but prevents serving stale connections through NAT/firewall timeouts.
- Switching JSON (de)serializer to `orjson` improves performance for large result sets. If orjson is missing, fallback to `json`.

### `app/mcp/queries.py`

Raw SQL queries for TimescaleDB aggregations. Each function takes `(session, *, ...)` with keyword-only params.

| Function | SQL Technique | Returns |
|----------|--------------|---------|
| `window_aggregation()` | `time_bucket()` + `AVG`, `STDDEV`, `PERCENTILE_CONT(0.5)` | `MovingAverageResult` |
| `detect_outliers()` | CTE computing mean/stddev, filter `ABS(value - mean) > threshold * stddev` | `OutlierResult` |
| `trend_analysis()` | `time_bucket()` + `regr_slope`, `regr_intercept`, `regr_r2` | `TrendAnalysisResult` |
| `list_metric_names()` | `SELECT DISTINCT metric_name` | `list[str]` |

**Performance notes:**
- All queries use `time_bucket()` which is accelerated by TimescaleDB's chunk exclusion — only relevant chunks are scanned.
- `PERCENTILE_CONT` is an exact percentile (not approximate). For very large datasets consider `uddsketch` (TimescaleDB toolkit) for approximate percentiles.
- `regr_*` functions return `NULL` if fewer than 2 data points; the query wraps with `COALESCE(..., 0)`.
- All queries use `async_session.execute()` with bound parameters — no SQL injection vector.

**Troubleshooting:**
- `time_bucket` not found → TimescaleDB extension not installed. Verify: `SELECT * FROM pg_extension WHERE extname='timescaledb'`.
- Slow queries → check for sequential scans with `EXPLAIN ANALYZE`. The GIN index on `dimensions` only helps JSONB containment queries; add indexes for specific dimension keys if needed.
- Empty results → verify data exists in the window. Use `list_metric_names()` first.

### `app/mcp/server.py`

FastMCP instance with 4 tools. Tools accept `str` ISO-8601 dates (not `datetime`) because MCP tools must serialize cleanly across the protocol boundary.

| Tool | Input | Output |
|------|-------|--------|
| `calculate_moving_average` | metric_name, window_size, start_time, end_time | `MovingAverageResult` |
| `detect_outliers` | metric_name, start_time, end_time, threshold=3.0 | `OutlierResult` |
| `trend_analysis` | metric_name, start_time, end_time, granularity='1 hour' | `TrendAnalysisResult` |
| `get_metrics_list` | — | `list[str]` |

**Session injection:** The `set_session_factory()` function is called during FastAPI lifespan to inject the async session factory. Each tool call opens a new session via `_get_session()`. This approach avoids passing the DB engine through MCP lifespan hooks.

**Troubleshooting:**
- `RuntimeError: MCP session factory not initialised` → The lifespan did not call `set_session_factory()`. Verify `app/main.py` lifespan calls this.
- Tool returns empty list → the query ran successfully but found no data. Check your metric name and time window.

### `app/agent/state.py`

LangGraph `TypedDict` state schema:

```python
class AgentState(TypedDict):
    messages: list[AnyMessage]    # LangChain message history
    query_intent: str             # e.g., "moving_average", "outlier_detection"
    metric_names: list[str]       # Metrics identified from query
    time_window: tuple[datetime, datetime] | None
    window_size: str | None
    threshold: float | None       # Z-score threshold
    mcp_results: dict[str, Any]   # Raw results keyed by tool name
    diagnostics: str | None       # Final narrative
    error: str | None
```

### `app/agent/nodes.py`

| Node | Function | Description |
|------|----------|-------------|
| INTAKE | `intake_node()` | No-op; message already in state |
| CLASSIFY | `classify_node()` | LLM with `bind_tools()` to decide which MCP tools to call |
| — | `classify_router()` | Routes to `tools` if tool calls present, else `respond` |
| TOOLS | `get_tool_node()` → `ToolNode` | Executes selected MCP tools |
| ANALYZE | `analyze_node()` | LLM interprets tool results into diagnostic |
| — | `analyze_router()` | Routes back to `tools` if more data needed, else `respond` |
| RESPOND | `respond_node()` | No-op; diagnostic stored by ANALYZE |

**Tool wrappers (`_tool_moving_average`, `_tool_detect_outliers`, etc.):**
These wrap the FastMCP tools with LangChain's `@tool` decorator so they can be used by `ToolNode`. They call the FastMCP server functions directly (in-process, no network call) and convert the Pydantic response to `dict` via `.model_dump(mode="json")`.

**System prompt:**
The agent is prompted as a "time-series diagnostics agent" with instructions to identify metrics, time windows, intent, and format structured markdown diagnostics.

**Troubleshooting:**
- `ToolNode` not calling tools → The LLM didn't produce tool calls. Check `classify_router` is returning `"tools"`. The LLM may need a more specific prompt.
- Agent loops indefinitely → `analyze_router` keeps returning `"tools"`. Add a retry counter to the state and route to `respond` after N retries.

### `app/agent/workflow.py`

Builds and compiles the `StateGraph`:

```
[INTAKE] → [CLASSIFY] → [TOOLS] → [ANALYZE] → [RESPOND] → END
                 │                      │
                 └── (no tool) ─────────┘
                 ┌── (retry) ←───────────┘
```

The compiled graph is exported as a singleton `agent` and invoked in `routers/analysis.py`.

### `app/cache.py`

Redis cache and throttle layer using `redis.asyncio.ConnectionPool`.

| Function | Purpose |
|----------|---------|
| `setup_redis()` | Creates connection pool (max 50 connections) |
| `teardown_redis()` | Closes pool |
| `build_cache_key()` | SHA256 of metric:start:end:window:threshold |
| `get_cached(key)` | Returns cached dict or None |
| `set_cached(key, data, ttl)` | Stores JSON-serialized data with TTL |
| `check_throttle(key)` | INCR-based counter; returns True if under limit |
| `ping_redis()` | Health check |

**Key prefixes:** `obs:cache:` for cached data, `obs:throttle:` for rate counters.

**Troubleshooting:**
- All cache operations fail → Redis unreachable. Check `OBS_REDIS_URL`. The app starts without Redis but every cache call will raise.
- Throttle false positives → `CACHE_MAX_REQUESTS` too low. Increase or disable throttle by passing a very high limit via `OBS_CACHE_MAX_REQUESTS`.

### `app/routers/analysis.py`

`POST /api/v1/analyze` endpoint:
1. Build cache key from request params
2. Check cache → return cached result with `cache_hit: true`
3. Check throttle → return 429 if exceeded
4. Build initial `AgentState` with user query as `HumanMessage`
5. Run `agent.ainvoke(initial_state)`
6. Cache the response
7. Return `AnalysisResponse(diagnostics, results, cache_hit)`

### `app/routers/telemetry.py`

- `POST /api/v1/ingest` — Batch insert via parameterized `INSERT INTO system_metrics VALUES (...)`
- `GET /api/v1/metrics` — Delegates to `list_metric_names()`

### `app/routers/health.py`

- `GET /health` — Always 200, no DB check
- `GET /readiness` — Checks DB (SELECT 1) + Redis (ping). Returns 503 if either fails.

### `app/middlewares.py`

- `RequestIDMiddleware` — Echoes or generates `X-Request-ID`
- `ResponseTimeMiddleware` — Injects `X-Response-Time` in milliseconds

### `app/main.py`

FastAPI application factory. Lifespan sequence:
1. `connection_manager()`: engine → init DB → setup session factory
2. `setup_redis()`: Redis pool
3. `set_session_factory()`: inject into MCP module
4. Store settings + engine in `app.state`
5. Yield → shutdown: `teardown_redis()`

---

## Troubleshooting Guide

### App won't start

| Symptom | Likely Cause | Check |
|---------|-------------|-------|
| `ModuleNotFoundError: No module named 'asyncpg'` | Missing dependency | `uv sync --frozen` |
| `Cannot connect to database` | TimescaleDB not running or wrong URL | `docker compose ps`, verify `OBS_DATABASE_URL` |
| `RuntimeError: Session factory not initialised` | Lifespan didn't complete | Check DB connection, check logs before yield |
| `Redis connection refused` | Redis not running or wrong URL | `docker compose ps`, verify `OBS_REDIS_URL` |

### Database issues

| Symptom | Likely Cause | Fix |
|---------|-------------|-----|
| `relation "system_metrics" does not exist` | Hypertable not created | Check DDL listener; run `init_db()` manually |
| `function time_bucket(...) does not exist` | TimescaleDB not installed | `CREATE EXTENSION IF NOT EXISTS timescaledb` |
| Slow `window_aggregation` queries | Full table scan | Verify composite index `ix_system_metrics_metric_time` exists |
| Outlier query returns nothing | All values identical | `STDDEV = 0` means no outliers possible |

### Redis issues

| Symptom | Likely Cause | Fix |
|---------|-------------|-----|
| `get_cached` always returns None | Redis connection issue | `redis-cli ping`; verify connection string |
| Throttle never triggers | Counter not incrementing | Check `cache_key` is deterministic; enable debug logging |
| Memory growing | No eviction policy | `redis-cli CONFIG SET maxmemory-policy allkeys-lru` |

### Agent issues

| Symptom | Likely Cause | Fix |
|---------|-------------|-----|
| Agent doesn't call tools | LLM didn't produce tool calls | Check classify_router; add explicit examples to system prompt |
| Agent loops forever | analyze_router keeps routing to "tools" | Add max retries to state, route to respond when exceeded |
| Diagnostics empty | analyze_node didn't set diagnostics | Verify `response.content` is a string; check LLM response |
| `Anthropic API error` | Missing API key or model access | Set `ANTHROPIC_API_KEY` env var; verify model name |

---

## Enhancement Guide

### Adding a new MCP tool

1. **Add query function** in `app/mcp/queries.py`:
   ```python
   async def my_new_analysis(session: AsyncSession, *, ...) -> MyResult:
       stmt = text("SELECT ...")
       result = await session.execute(stmt, {...})
       return MyResult(...)
   ```

2. **Add Pydantic model** in `app/schemas.py`:
   ```python
   class MyResult(BaseModel):
       ...
   ```

3. **Add FastMCP tool** in `app/mcp/server.py`:
   ```python
   @mcp.tool()
   async def my_new_tool(...) -> MyResult:
       session = await _get_session()
       async with session:
           return await _my_new_analysis(session, ...)
   ```

4. **Add LangChain tool wrapper** in `app/agent/nodes.py`:
   ```python
   @tool
   async def _tool_my_new_tool(...) -> dict[str, Any]:
       result = await my_new_tool(...)
       return result.model_dump(mode="json")
   ```

5. **Register** in `_agent_tools` list.

### Adding a new metric dimension filter

To filter by dimension key (e.g., host or region), add a `dimension_filter` parameter to the query functions:

```python
async def window_aggregation(
    session: AsyncSession,
    *,
    metric_name: str,
    window_size: str,
    start_time: datetime,
    end_time: datetime,
    dimension_key: str | None = None,
    dimension_value: str | None = None,
) -> MovingAverageResult:
    where_clause = "metric_name = :metric_name AND timestamp BETWEEN :start_time AND :end_time"
    params = {"metric_name": metric_name, "start_time": start_time, "end_time": end_time, "window_size": window_size}
    if dimension_key and dimension_value:
        where_clause += " AND dimensions->>:dim_key = :dim_val"
        params["dim_key"] = dimension_key
        params["dim_val"] = dimension_value
    stmt = text(f"SELECT ... FROM system_metrics WHERE {where_clause} GROUP BY ...")
```

### Adding a retention policy

In `app/models.py`, add to the DDL listener:
```python
connection.execute(
    text("SELECT add_retention_policy('system_metrics', INTERVAL '90 days', if_not_exists => TRUE)")
)
```

### Performance tuning

- **Chunk size**: For high-frequency data, reduce `chunk_time_interval` to `INTERVAL '6 hours'`. For slow data, increase to `INTERVAL '7 days'`.
- **Connection pool**: Raise `pool_size` if you see pool timeouts under load. Each uvicorn worker has its own pool, so `pool_size * workers = total connections`.
- **Cache hit rate**: Monitor `X-Cache: HIT` ratio. If low, increase `CACHE_TTL_SECONDS` or reduce `CACHE_MAX_REQUESTS`.

---

## Testing Strategy

### Test categories

| Category | Tools | Coverage |
|----------|-------|----------|
| **Unit** | pytest, pytest-asyncio | MCP query functions (against real TimescaleDB) |
| **Integration** | httpx AsyncClient | Full agent workflow via FastAPI |
| **Cache** | Redis container | Cache hit/miss, throttle 429 |
| **Lint** | ruff, pyright | All files, strict mode |
| **Deployment** | docker compose | All 3 services healthy, seed metrics, hit agent |

### Running tests

```bash
# Install dev dependencies
uv sync --all-extras

# Lint
uv run ruff check app/
uv run ruff format --check app/
uv run pyright app/

# Unit + integration tests (requires running TimescaleDB + Redis)
uv run pytest tests/ -v --cov=app --cov-report=term-missing

# With docker compose for test infrastructure
docker compose up -d timescaledb redis
uv run pytest tests/ -v
docker compose down
```

### Writing tests

```python
# tests/test_queries.py
import pytest
from datetime import datetime, timezone, timedelta
from app.database import create_engine, init_db, setup_session_factory
from app.mcp.queries import window_aggregation

@pytest.fixture
async def session():
    engine = await create_engine()
    await init_db(engine)
    await setup_session_factory(engine)
    from app.database import get_session_factory
    async with get_session_factory()() as s:
        yield s
    await engine.dispose()

@pytest.mark.asyncio
async def test_window_aggregation(session):
    result = await window_aggregation(
        session,
        metric_name="cpu_usage",
        window_size="1 hour",
        start_time=datetime.now(timezone.utc) - timedelta(hours=2),
        end_time=datetime.now(timezone.utc),
    )
    assert result is not None
    assert isinstance(result.buckets, list)
```

---

## Deployment Verification

### Local Docker Compose

```bash
# Build and start everything
docker compose build --no-cache
docker compose up -d

# Wait for healthy
docker compose ps

# Seed metrics (wait for DB to be ready)
uv run python scripts/seed_metrics.py --hours 2 --interval 30

# Test health
curl -s http://localhost:8000/health | python -m json.tool
curl -s http://localhost:8000/readiness | python -m json.tool

# List metrics
curl -s http://localhost:8000/api/v1/metrics | python -m json.tool

# Verify cache (second call should be HIT)
curl -s -X POST http://localhost:8000/api/v1/analyze \
  -H "Content-Type: application/json" \
  -d '{"query": "analyse cpu_usage trends"}' | python -m json.tool

# Check logs
docker compose logs app
```

### Production (Kubernetes + ArgoCD)

```bash
# Apply manifest
kubectl create namespace system-observer
kubectl apply -f deployment.yaml

# Verify rollout
kubectl rollout status -n system-observer deployment/system-observer

# Check probes
kubectl get pods -n system-observer -w

# Port-forward for testing
kubectl port-forward -n system-observer svc/system-observer-svc 8000:8000

# Watch HPA
kubectl get hpa -n system-observer -w

# ArgoCD sync
argocd app create system-observer \
  --repo https://github.com/your/repo \
  --path system-observer \
  --dest-server https://kubernetes.default.svc \
  --dest-namespace system-observer \
  --sync-policy automated
```

### Image size verification

```bash
docker build -t system-observer .
docker images system-observer
# Expected: ~180-220MB (down from ~1GB if using full python base)
```