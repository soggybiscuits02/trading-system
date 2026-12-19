"""Database-independent L3 timestamp, quality and no-silent-cleaning tests."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from layer3.quality import (
    BarObservation,
    CorporateActionIn,
    DataQualityInputError,
    QualityPolicy,
    assess_quality,
    normalize_timestamp,
)
from layer3.store import _expected_membership


def _bars(closes: list[int], *, times: list[datetime] | None = None) -> list[BarObservation]:
    start = datetime(2025, 1, 1, tzinfo=UTC)
    times = times or [start + timedelta(minutes=i) for i in range(len(closes))]
    values = []
    for index, (close, event_time) in enumerate(zip(closes, times)):
        values.append(
            BarObservation(
                instrument="BTC-USD",
                timeframe_seconds=60,
                event_time=event_time,
                known_at=event_time + timedelta(seconds=1),
                source_revision=f"row-{index}",
                source_sequence=index,
                open=Decimal(close),
                high=Decimal(close + 1),
                low=Decimal(close - 1),
                close=Decimal(close),
                volume=Decimal(10),
            )
        )
    return values


def _policy(**overrides) -> QualityPolicy:
    values = {
        "max_missing_fraction": 0,
        "max_outlier_fraction": 0,
        "outlier_modified_z_threshold": 4.0,
        "corporate_action_handling": "fail_if_unadjusted",
    }
    values.update(overrides)
    return QualityPolicy(**values)


def test_timestamp_offsets_normalize_to_same_utc_instant():
    assert normalize_timestamp("2025-01-01T00:00:00Z") == normalize_timestamp(
        "2024-12-31T19:00:00-05:00"
    )


def test_timestamp_without_timezone_fails_closed():
    with pytest.raises(DataQualityInputError, match="explicit timezone"):
        normalize_timestamp("2025-01-01T00:00:00")


def test_quality_report_counts_gap_and_flags_extreme_return_without_removing_it():
    start = datetime(2025, 1, 1, tzinfo=UTC)
    observations = _bars(
        [100, 101, 103, 104, 105, 150],
        times=[
            start,
            start + timedelta(minutes=1),
            start + timedelta(minutes=3),
            start + timedelta(minutes=4),
            start + timedelta(minutes=5),
            start + timedelta(minutes=6),
        ],
    )

    report = assess_quality(
        observations,
        range_start=start,
        range_end=start + timedelta(minutes=7),
        timeframe_seconds=60,
        expected_instruments=["BTC-USD"],
        policy=_policy(),
    )

    assert report.status == "fail"
    assert report.missing_bars == 1
    assert report.outlier_bars >= 1
    assert report.observations_seen == 6
    assert report.outlier_keys


def test_quality_detects_exact_duplicates_and_source_order_violations():
    start = datetime(2025, 1, 1, tzinfo=UTC)
    times = [
        start,
        start + timedelta(minutes=2),
        start + timedelta(minutes=1),
        start + timedelta(minutes=3),
    ]
    observations = [
        item.model_copy(update={"source_sequence": None})
        for item in _bars([100, 102, 101, 103], times=times)
    ]
    observations.append(observations[0])

    report = assess_quality(
        observations,
        range_start=start,
        range_end=start + timedelta(minutes=4),
        timeframe_seconds=60,
        expected_instruments=["BTC-USD"],
        policy=_policy(),
    )

    assert report.duplicate_bars == 1
    assert report.out_of_order_bars == 1
    assert report.status == "fail"


def test_quality_policy_is_part_of_report_identity():
    start = datetime(2025, 1, 1, tzinfo=UTC)
    data = _bars([100, 101, 102])
    args = {
        "observations": data,
        "range_start": start,
        "range_end": start + timedelta(minutes=3),
        "timeframe_seconds": 60,
        "expected_instruments": ["BTC-USD"],
    }
    tight = assess_quality(**args, policy=_policy(max_outlier_fraction=0))
    loose = assess_quality(**args, policy=_policy(max_outlier_fraction=0.5))

    assert tight.policy_sha256 != loose.policy_sha256
    assert tight.report_sha256 != loose.report_sha256


def test_unadjusted_corporate_action_fails_under_explicit_quality_policy():
    start = datetime(2025, 1, 1, tzinfo=UTC)
    action = CorporateActionIn(
        action_id="split-1",
        instrument="BTC-USD",
        action_type="split",
        effective_at=start + timedelta(minutes=2),
        known_at=start + timedelta(minutes=2),
        source_revision="action-v1",
        split_ratio=2,
    )
    report = assess_quality(
        _bars([100, 101, 50]),
        range_start=start,
        range_end=start + timedelta(minutes=3),
        timeframe_seconds=60,
        expected_instruments=["BTC-USD"],
        policy=_policy(),
        corporate_actions=[action],
        adjustment_basis="raw",
    )

    assert report.status == "fail"
    assert report.corporate_action_events == 1
    assert report.corporate_action_affected_bars == 2


def test_membership_query_binds_series_and_universe_separately():
    class Cursor:
        def execute(self, query, params):
            self.query = query
            self.params = params

        def fetchall(self):
            return [{"event_time": start, "instrument": "BTC-USD"}]

    start = datetime(2025, 1, 1, tzinfo=UTC)
    cursor = Cursor()
    result = _expected_membership(
        cursor,
        series_id="series-1",
        universe_id="universe-1",
        start=start,
        end=start + timedelta(minutes=1),
        as_of=start + timedelta(minutes=1),
        timeframe_seconds=60,
    )

    assert "WHERE s.series_id = %s" in cursor.query
    assert cursor.params[5:7] == ("series-1", "universe-1")
    assert len(cursor.params) == 10
    assert result == {start: ["BTC-USD"]}


def test_off_grid_observation_is_reported_as_out_of_range():
    start = datetime(2025, 1, 1, tzinfo=UTC)
    report = assess_quality(
        _bars([100], times=[start + timedelta(seconds=30)]),
        range_start=start,
        range_end=start + timedelta(minutes=1),
        timeframe_seconds=60,
        expected_instruments=["BTC-USD"],
        policy=_policy(max_missing_fraction=1, max_outlier_fraction=1),
    )

    assert report.missing_bars == 1
    assert report.out_of_range_bars == 1
    assert report.status == "fail"


def test_decimal_log_returns_do_not_overflow_float_price_conversion():
    start = datetime(2025, 1, 1, tzinfo=UTC)
    prices = [Decimal("1e-1000"), Decimal("1e-900"), Decimal("1e1000"), Decimal("1e1001")]
    bars = []
    for index, close in enumerate(prices):
        event_time = start + timedelta(minutes=index)
        bars.append(
            BarObservation(
                instrument="BTC-USD",
                timeframe_seconds=60,
                event_time=event_time,
                known_at=event_time + timedelta(seconds=1),
                source_revision=f"extreme-{index}",
                open=close,
                high=close + 1,
                low=close / 2,
                close=close,
                volume=Decimal(1),
            )
        )

    report = assess_quality(
        bars,
        range_start=start,
        range_end=start + timedelta(minutes=4),
        timeframe_seconds=60,
        expected_instruments=["BTC-USD"],
        policy=_policy(max_outlier_fraction=1),
    )

    assert report.outlier_bars >= 1


def test_range_must_align_to_bar_timeframe():
    start = datetime(2025, 1, 1, tzinfo=UTC)
    with pytest.raises(DataQualityInputError, match="aligned"):
        assess_quality(
            _bars([100]),
            range_start=start,
            range_end=start + timedelta(seconds=90),
            timeframe_seconds=60,
            expected_instruments=["BTC-USD"],
            policy=_policy(),
        )
