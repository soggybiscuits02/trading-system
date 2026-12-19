"""Pure tests for market-data validation and no-lookahead anomaly scoring."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from layer1.market_data import MarketDataInputError, _compute_anomalies, _parse_csv

_HEADER = "timestamp,instrument,open,high,low,close,volume\n"


def test_csv_parser_normalizes_offsets_and_sorts_by_instrument_time():
    data = (
        _HEADER
        + "2025-01-01T00:01:00+00:00,BTC-USD,101,103,100,102,4\n"
        + "2024-12-31T19:00:00-05:00,BTC-USD,100,102,99,101,3\n"
    )

    bars, checksum = _parse_csv(data)

    assert len(bars) == 2
    assert bars[0].timestamp == datetime(2025, 1, 1, 0, 0, tzinfo=UTC)
    assert bars[1].timestamp == datetime(2025, 1, 1, 0, 1, tzinfo=UTC)
    assert len(checksum) == 64


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (_HEADER + "2025-01-01T00:00:00,BTC-USD,1,2,1,1.5,1\n", "timezone offset"),
        (
            _HEADER
            + "2025-01-01T00:00:00Z,BTC-USD,1,2,1,1.5,1\n"
            + "2024-12-31T19:00:00-05:00,BTC-USD,1,2,1,1.5,1\n",
            "duplicate bar",
        ),
        (_HEADER + "2025-01-01T00:00:00Z,BTC-USD,1,1,1,2,1\n", "high is below"),
        (_HEADER + "2025-01-01T00:00:00Z,BTC-USD,1,2,1,1.5,NaN\n", "finite"),
        (_HEADER + "2025-01-01T00:00:00Z,BTC-USD,1,2,1,1.5,-1\n", "negative"),
        ("timestamp,instrument,open,high,low,close\n", "missing=.*volume"),
    ],
)
def test_csv_parser_rejects_bad_data(data, message):
    with pytest.raises(MarketDataInputError, match=message):
        _parse_csv(data)


def _bars(closes: list[float], volumes: list[float] | None = None):
    volumes = volumes or [100 + (index % 3) for index in range(len(closes))]
    start = datetime(2025, 1, 1, tzinfo=UTC)
    return [
        {
            "instrument": "BTC-USD",
            "timeframe_seconds": 60,
            "timestamp": start + timedelta(minutes=index),
            "close": Decimal(str(close)),
            "volume": Decimal(str(volumes[index])),
        }
        for index, close in enumerate(closes)
    ]


def test_anomaly_detector_scores_against_prior_bars_only():
    bars = _bars([100, 101, 100, 102, 101, 100, 102, 150])

    detected = _compute_anomalies(bars, window=5, z_threshold=4.0)
    return_anomalies = [item for item in detected if item["metric"] == "log_return"]

    assert return_anomalies
    latest = max(return_anomalies, key=lambda item: item["timestamp"])
    assert latest["timestamp"] == bars[-1]["timestamp"]
    assert latest["z_score"] > 4.0

    # Appending later data cannot retroactively change the score at the prior bar.
    with_future = _compute_anomalies(
        _bars([100, 101, 100, 102, 101, 100, 102, 150, 80]),
        window=5,
        z_threshold=4.0,
    )
    same_time = [
        item
        for item in with_future
        if item["metric"] == "log_return" and item["timestamp"] == latest["timestamp"]
    ]
    assert same_time[0]["z_score"] == latest["z_score"]


def test_anomaly_detector_does_not_score_before_full_history_or_zero_variance():
    constant = _bars([100] * 20, [10] * 20)

    assert _compute_anomalies(constant, window=5, z_threshold=4.5) == []
    assert _compute_anomalies(constant[:5], window=5, z_threshold=4.5) == []
