"""Provider-neutral historical ingestion and live-stream consumers."""

from __future__ import annotations

import asyncio
from collections.abc import Iterable
from datetime import datetime
from typing import Any

from .adapters import HistoricalMarketDataAdapter, LiveMarketDataAdapter
from .quality import BarObservation
from .store import MAX_BATCH_SIZE, SeriesInput, append_observations, create_series

__all__ = ["consume_live", "ingest_historical"]


def _batches(records: Iterable[BarObservation], size: int = MAX_BATCH_SIZE):
    batch: list[BarObservation] = []
    for record in records:
        batch.append(record)
        if len(batch) >= size:
            yield batch
            batch = []
    if batch:
        yield batch


def _register_adapter_series(series_id: str, adapter: Any, schema_version: str) -> None:
    create_series(
        SeriesInput(
            series_id=series_id,
            provider=adapter.provider_name,
            source_uri=adapter.source_uri,
            time_convention=adapter.time_convention,
            adjustment_basis=adapter.adjustment_basis,
            schema_version=schema_version,
        )
    )


def ingest_historical(
    series_id: str,
    adapter: HistoricalMarketDataAdapter,
    *,
    instruments: list[str],
    timeframe_seconds: int,
    start: datetime,
    end: datetime,
    schema_version: str,
) -> dict[str, int]:
    """Fetch and append one explicit historical range from a selected adapter."""
    if end <= start:
        raise ValueError("historical range end must be later than start")
    if not instruments or len(instruments) != len(set(instruments)):
        raise ValueError("instruments must be unique and non-empty")
    instruments = sorted(instruments)
    _register_adapter_series(series_id, adapter, schema_version)
    result = {"inserted": 0, "already_existed": 0, "batches": 0}
    records = adapter.fetch_history(
        instruments=instruments,
        timeframe_seconds=timeframe_seconds,
        start=start,
        end=end,
    )
    for batch in _batches(records):
        counts = append_observations(series_id, batch)
        result["inserted"] += counts["inserted"]
        result["already_existed"] += counts["already_existed"]
        result["batches"] += 1
    return result


async def consume_live(
    series_id: str,
    adapter: LiveMarketDataAdapter,
    *,
    instruments: list[str],
    timeframe_seconds: int,
    schema_version: str,
    stop_event: asyncio.Event,
    max_batch_size: int = 500,
    flush_interval_seconds: float = 1.0,
) -> None:
    """Consume an adapter's live stream until stopped; batches are idempotent.

    This is the generic ingest seam only. It does not launch unless a caller
    explicitly wires a concrete adapter and chooses instruments/timeframe.
    """
    if not 1 <= max_batch_size <= MAX_BATCH_SIZE:
        raise ValueError(f"max_batch_size must be in 1..{MAX_BATCH_SIZE}")
    if flush_interval_seconds <= 0:
        raise ValueError("flush_interval_seconds must be positive")
    if not instruments or len(instruments) != len(set(instruments)):
        raise ValueError("instruments must be unique and non-empty")
    _register_adapter_series(series_id, adapter, schema_version)
    iterator = adapter.subscribe(
        instruments=instruments, timeframe_seconds=timeframe_seconds
    ).__aiter__()
    batch: list[BarObservation] = []

    async def flush() -> None:
        nonlocal batch
        if batch:
            pending = batch
            batch = []
            await asyncio.to_thread(append_observations, series_id, pending)

    try:
        while not stop_event.is_set():
            try:
                item = await asyncio.wait_for(anext(iterator), timeout=flush_interval_seconds)
            except TimeoutError:
                await flush()
                continue
            except StopAsyncIteration:
                await flush()
                return
            batch.append(item)
            if len(batch) >= max_batch_size:
                await flush()
    finally:
        await flush()
        close = getattr(iterator, "aclose", None)
        if close is not None:
            await close()
