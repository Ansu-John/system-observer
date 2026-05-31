"""Application settings via pydantic-settings with env prefix OBS_."""

from __future__ import annotations

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Configuration loaded from environment variables / .env file.

    All variables are prefixed with OBS_ (e.g. OBS_DATABASE_URL).
    """

    model_config = SettingsConfigDict(
        env_prefix="OBS_",
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        frozen=True,
        extra="forbid",
    )

    # ── Database ──────────────────────────────────────────────────────────
    DATABASE_URL: str = (
        "postgresql+asyncpg://observer:observer@localhost:5432/system_observer"
    )

    # ── Redis ─────────────────────────────────────────────────────────────
    REDIS_URL: str = "redis://localhost:6379/0"

    # ── MCP  Server  ──────────────────────────────────────────────────────
    MCP_SERVER_HOST: str = "0.0.0.0"
    MCP_SERVER_PORT: int = 8100

    # ── Caching / Rate-limiting ───────────────────────────────────────────
    CACHE_TTL_SECONDS: int = 300
    CACHE_MAX_REQUESTS: int = 10

    # ── LangGraph Agent ───────────────────────────────────────────────────
    AGENT_MODEL_NAME: str = "claude-sonnet-4-6"
    AGENT_MAX_RETRIES: int = 3

    # ── Server ────────────────────────────────────────────────────────────
    SERVER_HOST: str = "0.0.0.0"
    SERVER_PORT: int = 8000
    LOG_LEVEL: str = "info"


settings = Settings()  # singleton