"""Provider-neutral adapter ingestion tests; all persistence is mocked."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest

from layer3 import ingestion
from layer3.quality import BarObservation


def _bar(index: int) -> BarObservation:
    event_time = datetime(2025, 1, 1, tzinfo=UTC) + timedelta(minutes=index)
    close = Decimal(100 + index)
    return BarObservation(
        instrument="BTC-USD",
        timeframe_seconds=60,
        event_time=event_time,
        known_at=event_time + timedelta(seconds=1),
        source_revision=f"v{index}",
        source_sequence=index,
        open=close,
        high=close + 1,
        low=close - 1,
        close=close,
        volume=Decimal(5),
    )


def _adapter(**overrides):
    values = {
        "provider_name": "test-provider",
        "source_uri": "test://fixture",
        "time_convention": "bar_start",
        "adjustment_basis": "raw",
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def test_historical_ingestion_registers_series_and_appends_batches(monkeypatch):
    records = [_bar(0), _bar(1), _bar(2)]
    registrations = []
    writes = []
    monkeypatch.setattr(ingestion, "create_series", registrations.append)
    monkeypatch.setattr(
        ingestion,
        "append_observations",
        lambda series_id, batch: (
            writes.append((series_id, batch)) or {"inserted": len(batch), "already_existed": 0}
        ),
    )
    adapter = _adapter(
        fetch_history=lambda **kwargs: records,
    )

    result = ingestion.ingest_historical(
        "series-1",
        adapter,
        instruments=["BTC-USD"],
        timeframe_seconds=60,
        start=records[0].event_time,
        end=records[-1].event_time + timedelta(minutes=1),
        schema_version="bars/v1",
    )

    assert registrations[0].series_id == "series-1"
    assert registrations[0].provider == "test-provider"
    assert result == {"inserted": 3, "already_existed": 0, "batches": 1}
    assert writes == [("series-1", records)]


@pytest.mark.asyncio
async def test_live_consumer_flushes_bounded_batches_and_closes_stream(monkeypatch):
    records = [_bar(0), _bar(1), _bar(2)]
    registrations = []
    writes = []
    closed = []
    monkeypatch.setattr(ingestion, "create_series", registrations.append)
    monkeypatch.setattr(
        ingestion,
        "append_observations",
        lambda series_id, batch: writes.append((series_id, batch)),
    )

    async def stream():
        try:
            for record in records:
                yield record
        finally:
            closed.append(True)

    adapter = _adapter(subscribe=lambda **kwargs: stream())
    await ingestion.consume_live(
        "series-live",
        adapter,
        instruments=["BTC-USD"],
        timeframe_seconds=60,
        schema_version="bars/v1",
        stop_event=asyncio.Event(),
        max_batch_size=2,
        flush_interval_seconds=0.01,
    )

    assert registrations[0].series_id == "series-live"
    assert [len(batch) for _, batch in writes] == [2, 1]
    assert [record for _, batch in writes for record in batch] == records
    assert closed == [True]
