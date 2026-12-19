"""PostgreSQL integration coverage for immutable market-data persistence."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
import pytest

from layer1 import db
from layer1.market_data import (
    MarketDataInputError,
    anomaly_source_input,
    detect_anomalies,
    import_ohlcv_csv,
    list_anomalies,
)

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
    for filename in ("schema.sql", "schema_evidence_ledger.sql", "schema_market_data.sql", "schema_layer3.sql"):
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


def test_csv_import_is_idempotent_and_version_is_immutable(dataset_version):
    version, csv_content, first = dataset_version
    second = import_ohlcv_csv(
        version,
        csv_content,
        provider="fixture",
        source_uri="test://fixture.csv",
        timeframe_seconds=60,
    )

    assert first.row_count == 8
    assert second.already_existed is True
    assert second.content_sha256 == first.content_sha256
    with pytest.raises(MarketDataInputError, match="different content or metadata"):
        import_ohlcv_csv(
            version,
            _csv([100, 101, 100, 102, 101, 100, 102, 151]),
            provider="fixture",
            source_uri="test://fixture.csv",
            timeframe_seconds=60,
        )


def test_anomaly_persistence_is_config_versioned_and_idempotent(dataset_version):
    version, _, _ = dataset_version

    first = detect_anomalies(version, window=5, z_threshold=4.0)
    second = detect_anomalies(version, window=5, z_threshold=4.0)

    assert first.bars_examined == 8
    assert first.anomalies_detected >= 1
    assert first.anomalies_inserted == first.anomalies_detected
    assert second.anomalies_detected == first.anomalies_detected
    assert second.anomalies_inserted == 0
    rows = list_anomalies(dataset_version=version)
    assert any(row["metric"] == "log_return" for row in rows)
    assert all(row["config_sha256"] == first.config_sha256 for row in rows)


def test_anomaly_source_preserves_provenance_and_non_signal_boundary(dataset_version):
    version, _, _ = dataset_version
    detect_anomalies(version, window=5, z_threshold=4.0)
    anomaly = list_anomalies(dataset_version=version)[0]

    source = anomaly_source_input(anomaly["anomaly_id"])

    assert source.source_type == "note"
    assert source.tier == 5
    assert source.url.startswith(f"market-anomaly://{version}/")
    assert "not a causal claim" in source.content
    assert "not a trading signal" in source.content
    assert f"Detector configuration SHA-256: {anomaly['config_sha256']}" in source.content
    assert anomaly["z_score"].to_eng_string() in source.content


def test_market_bars_reject_mutation_at_database_boundary(dataset_version):
    version, _, _ = dataset_version

    with pytest.raises(psycopg.Error, match="append-only"), db.tx() as cur:
        cur.execute(
            "UPDATE market_bars SET close = close + 1 WHERE dataset_version = %s",
            (version,),
        )
