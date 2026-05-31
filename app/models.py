"""SQLAlchemy 2.0 async ORM model for the TimescaleDB hypertable.

Declares the ``system_metrics`` table with a DDL event listener that
converts the table into a TimescaleDB hypertable and enables compression.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Double,
    Index,
    String,
    TIMESTAMP,
    Text,
    event,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

# ═══════════════════════════════════════════════════════════════════════
# Base
# ═══════════════════════════════════════════════════════════════════════


class Base(DeclarativeBase):
    """Declarative base with default JSON (de)serializer overrides."""

    type_annotation_map: dict = {
        dict[str, Any]: JSONB,
    }


# ═══════════════════════════════════════════════════════════════════════
# Model
# ═══════════════════════════════════════════════════════════════════════


class SystemMetric(Base):
    """TimescaleDB hypertable storing time-series system metrics.

    Columns
    -------
    id : int
        Auto-incrementing bigint primary key.
    timestamp : datetime
        Observation timestamp (timezone-aware).  Partitioning column for
        the hypertable.
    metric_name : str
        Name of the metric (e.g. ``cpu_usage``, ``memory_bytes``).
    value : float
        Numeric observation value.
    dimensions : dict
        Arbitrary JSONB metadata (host, region, tags, …).
    """

    __tablename__ = "system_metrics"

    __table_args__: tuple[Any, ...] = (
        Index(
            "ix_system_metrics_metric_time",
            "metric_name",
            "timestamp",
            postgresql_using="btree",
        ),
        Index(
            "ix_system_metrics_dimensions",
            "dimensions",
            postgresql_using="gin",
        ),
    )

    id: Mapped[int] = mapped_column(
        BigInteger,
        primary_key=True,
        autoincrement=True,
    )
    timestamp: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True),
        nullable=False,
        index=True,
    )
    metric_name: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
    )
    value: Mapped[float] = mapped_column(
        Double,
        nullable=False,
    )
    dimensions: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        server_default=text("'{}'::jsonb"),
        default=dict,
    )

    def __repr__(self) -> str:
        return (
            f"<SystemMetric(id={self.id}, "
            f"metric_name={self.metric_name!r}, "
            f"value={self.value}, "
            f"timestamp={self.timestamp.isoformat()})>"
        )


# ═══════════════════════════════════════════════════════════════════════
# TimescaleDB DDL event listener
# ═══════════════════════════════════════════════════════════════════════


@event.listens_for(SystemMetric.__table__, "after_create")
def _create_hypertable(target: Any, connection: Any, **_kwargs: Any) -> None:
    """Convert ``system_metrics`` into a TimescaleDB hypertable.

    Runs after the table DDL completes.  ``connection`` here is a
    synchronous DBAPI connection obtained via ``conn.run_sync()``
    from the async engine.
    """
    connection.execute(
        text(
            "SELECT create_hypertable("
            "  'system_metrics',"
            "  'timestamp',"
            "  chunk_time_interval => INTERVAL '1 day',"
            "  if_not_exists => TRUE"
            ")"
        )
    )
    connection.execute(
        text(
            "ALTER TABLE system_metrics SET ("
            "  timescaledb.compress,"
            "  timescaledb.compress_segmentby = 'metric_name'"
            ")"
        )
    )
    connection.execute(
        text(
            "SELECT add_compression_policy("
            "  'system_metrics',"
            "  INTERVAL '7 days',"
            "  if_not_exists => TRUE"
            ")"
        )
    )