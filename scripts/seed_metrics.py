#!/usr/bin/env python3
"""Seed the TimescaleDB ``system_metrics`` hypertable with realistic data.

Usage
-----
    uv run python scripts/seed_metrics.py [--metrics metric1 metric2 ...]

Defaults to seeding ``cpu_usage``, ``memory_bytes``, ``disk_io``, and
``network_latency`` over the last 24 hours at 10-second intervals.
"""

from __future__ import annotations

import asyncio
import math
import random
from datetime import datetime, timedelta, timezone

import asyncpg

DATABASE_URL = "postgresql://observer:observer@localhost:5432/system_observer"

DEFAULT_METRICS = {
    "cpu_usage": {"base": 45.0, "amplitude": 20.0, "period_hours": 6, "noise": 5.0, "min": 0.0, "max": 100.0},
    "memory_bytes": {"base": 8_589_934_592, "amplitude": 2_147_483_648, "period_hours": 4, "noise": 536_870_912, "min": 0.0, "max": 17_179_869_184},
    "disk_io": {"base": 50.0, "amplitude": 30.0, "period_hours": 2, "noise": 15.0, "min": 0.0, "max": 200.0},
    "network_latency": {"base": 25.0, "amplitude": 10.0, "period_hours": 3, "noise": 8.0, "min": 1.0, "max": 500.0},
}


def generate_metric_value(spec: dict, t: float, spike: float = 0.0) -> float:
    """Generate a realistic metric value with diurnal pattern and noise."""
    diurnal = math.sin(2 * math.pi * t / spec["period_hours"]) * spec["amplitude"]
    noise = random.gauss(0, spec["noise"])  # noqa: S311
    raw = spec["base"] + diurnal + noise + spike
    return max(spec["min"], min(spec["max"], raw))


def generate_dimensions(host_index: int) -> dict:
    """Return random dimension tags."""
    regions = ["us-east-1", "eu-west-1", "ap-southeast-1"]
    hosts = [f"web-{i:03d}" for i in range(host_index, host_index + 5)]
    return {
        "host": random.choice(hosts),  # noqa: S311
        "region": random.choice(regions),  # noqa: S311
        "environment": "production",
        "service": "api-gateway",
    }


async def seed(
    metrics: list[str] | None = None,
    hours: int = 24,
    interval_seconds: int = 10,
    spike_probability: float = 0.001,
) -> None:
    """Seed the hypertable with synthetic metric data."""
    conn = await asyncpg.connect(DATABASE_URL)

    target_metrics = metrics or list(DEFAULT_METRICS.keys())
    now = datetime.now(timezone.utc)
    start = now - timedelta(hours=hours)

    total_points = 0
    batch_size = 500

    # Ensure TimescaleDB hypertable and compression are set up
    await conn.execute(
        "SELECT create_hypertable('system_metrics', 'timestamp', "
        "chunk_time_interval => INTERVAL '1 day', if_not_exists => TRUE)"
    )
    await conn.execute(
        "ALTER TABLE system_metrics SET (timescaledb.compress, "
        "timescaledb.compress_segmentby = 'metric_name')"
    )
    await conn.execute(
        "SELECT add_compression_policy('system_metrics', INTERVAL '7 days', if_not_exists => TRUE)"
    )

    print(f"Seeding {len(target_metrics)} metrics over {hours}h at {interval_seconds}s intervals ...")

    current = start
    while current < now:
        batch = []
        for metric_name in target_metrics:
            spec = DEFAULT_METRICS[metric_name]
            elapsed_hours = (current - start).total_seconds() / 3600

            # Occasionally inject an anomaly
            spike = spec["amplitude"] * 3 if random.random() < spike_probability else 0.0  # noqa: S311

            value = generate_metric_value(spec, elapsed_hours, spike)
            dimensions = generate_dimensions(hash(metric_name + str(current)) % 100)

            batch.append((
                current,
                metric_name,
                value,
                dimensions,
            ))

        if batch:
            await conn.executemany(
                "INSERT INTO system_metrics (timestamp, metric_name, value, dimensions) "
                "VALUES ($1, $2, $3, $4::jsonb)",
                batch,
            )
            total_points += len(batch)

        current += timedelta(seconds=interval_seconds)

    await conn.close()
    print(f"Done. Inserted {total_points:,} metric points.")


if __name__ == "__main__":
    import argparse  # noqa: PLC0415

    parser = argparse.ArgumentParser(description="Seed system_metrics hypertable")
    parser.add_argument("--metrics", nargs="*", default=None, help="Metric names to seed")
    parser.add_argument("--hours", type=int, default=24, help="Look-back window in hours")
    parser.add_argument("--interval", type=int, default=10, help="Sampling interval in seconds")
    parser.add_argument("--spike-probability", type=float, default=0.001, help="Probability of an anomaly spike")
    args = parser.parse_args()

    asyncio.run(
        seed(
            metrics=args.metrics,
            hours=args.hours,
            interval_seconds=args.interval,
            spike_probability=args.spike_probability,
        )
    )