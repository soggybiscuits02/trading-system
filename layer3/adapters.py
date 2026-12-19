"""Provider interfaces for historical range fetches and live event streams.

No concrete vendor is selected. Implementations must supply explicit event and
known-at timestamps, source revision/sequence provenance, and canonical venue
instrument IDs. Adapters do transport/canonical source decoding only; the L3
store owns identity, append-only revisions, quality checks and PIT snapshots.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterable
from datetime import datetime
from typing import Protocol

from .quality import BarObservation


class HistoricalMarketDataAdapter(Protocol):
    """Fetch a bounded historical range from a caller-selected source."""

    provider_name: str
    source_uri: str
    time_convention: str
    adjustment_basis: str

    def fetch_history(
        self,
        *,
        instruments: list[str],
        timeframe_seconds: int,
        start: datetime,
        end: datetime,
    ) -> Iterable[BarObservation]: ...


class LiveMarketDataAdapter(Protocol):
    """Subscribe to normalized live observations without coupling to a vendor."""

    provider_name: str
    source_uri: str
    time_convention: str
    adjustment_basis: str

    def subscribe(
        self,
        *,
        instruments: list[str],
        timeframe_seconds: int,
    ) -> AsyncIterator[BarObservation]: ...
