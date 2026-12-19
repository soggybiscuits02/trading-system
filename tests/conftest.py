"""Shared PostgreSQL fixtures for tests that need persisted market bars."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from layer1 import db
from layer1.market_data import import_ohlcv_csv

ROOT = Path(__file__).resolve().parents[1]


def _csv(closes: list[int]) -> str:
    lines = ["timestamp,instrument,open,high,low,close,volume"]
    start = datetime(2025, 1, 1, tzinfo=UTC)
    for index, close in enumerate(closes):
        timestamp = (start + timedelta(minutes=index)).isoformat().replace("+00:00", "Z")
        lines.append(
            f"{timestamp},BTC-USD,{close},{close + 1},{close - 1},{close},{100 + index % 3}"
        )
    return "\n".join(lines) + "\n"


@pytest.fixture
def dataset_version():
    """A unique immutable OHLCV version shared by market-data research tests."""
    for filename in (
        "schema.sql",
        "schema_evidence_ledger.sql",
        "schema_market_data.sql",
        "schema_layer3.sql",
    ):
        db.apply_schema((ROOT / "db" / filename).read_text(encoding="utf-8"))

    version = f"market-test-{uuid.uuid4().hex}"
    csv_content = _csv([100, 101, 100, 102, 101, 100, 102, 150])
    imported = import_ohlcv_csv(
        version,
        csv_content,
        provider="fixture",
        source_uri="test://fixture.csv",
        timeframe_seconds=60,
    )
    try:
        yield version, csv_content, imported
    finally:
        with db.tx() as cur:
            cur.execute(
                """
                SELECT source_id FROM anomaly_research_tasks
                WHERE anomaly_id IN (
                    SELECT anomaly_id FROM market_anomalies WHERE dataset_version = %s
                ) AND source_id IS NOT NULL
                """,
                (version,),
            )
            research_sources = [row["source_id"] for row in cur.fetchall()]
            cur.execute(
                """
                DELETE FROM anomaly_research_tasks
                WHERE anomaly_id IN (
                    SELECT anomaly_id FROM market_anomalies WHERE dataset_version = %s
                )
                """,
                (version,),
            )
            cur.execute("DELETE FROM market_anomalies WHERE dataset_version = %s", (version,))
            cur.execute("DELETE FROM market_bars WHERE dataset_version = %s", (version,))
            cur.execute(
                "DELETE FROM market_dataset_versions WHERE dataset_version = %s", (version,)
            )
            if research_sources:
                cur.execute("DELETE FROM sources WHERE source_id = ANY(%s)", (research_sources,))
