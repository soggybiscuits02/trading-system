"""Store query-shape tests that do not require PostgreSQL."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from layer3.quality import BarObservation, DataQualityInputError, QualityPolicy
from layer3.store import (
    MAX_SNAPSHOT_ROWS,
    _observation_hash,
    append_observations,
    build_point_in_time_snapshot,
)


def _observations(count: int) -> list[BarObservation]:
    start = datetime(2025, 1, 1, tzinfo=UTC)
    result = []
    for index in range(count):
        event_time = start + timedelta(minutes=index)
        close = Decimal(100 + index)
        result.append(
            BarObservation(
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
        )
    return result


def test_snapshot_rejects_oversized_expected_grid_before_database_access():
    start = datetime(2025, 1, 1, tzinfo=UTC)
    policy = QualityPolicy(
        max_missing_fraction=0,
        max_outlier_fraction=0,
        outlier_modified_z_threshold=4,
        corporate_action_handling="fail_if_unadjusted",
    )

    try:
        build_point_in_time_snapshot(
            series_id="unused",
            range_start=start,
            range_end=start + timedelta(seconds=MAX_SNAPSHOT_ROWS + 1),
            as_of=start + timedelta(seconds=MAX_SNAPSHOT_ROWS + 1),
            timeframe_seconds=1,
            policy=policy,
            instruments=["BTC-USD"],
        )
    except DataQualityInputError as exc:
        assert "grid limit" in str(exc)
    else:
        raise AssertionError("oversized grid reached database access")


def test_append_is_constant_round_trips_per_batch(monkeypatch):
    observations = _observations(1000)

    class Cursor:
        def __init__(self):
            self.calls = []
            self.one = None
            self.many = []

        def execute(self, query, params=()):
            self.calls.append((query, params))
            if query.startswith("SELECT 1 FROM l3_series"):
                self.one = {"exists": 1}
            elif "INSERT INTO l3_observations" in query:
                self.one = {"inserted": len(observations)}
            elif "LEFT JOIN l3_observations" in query:
                self.many = [
                    {
                        "instrument": item.instrument,
                        "timeframe_seconds": item.timeframe_seconds,
                        "event_time": item.event_time,
                        "known_at": item.known_at,
                        "submitted_hash": _observation_hash(item),
                        "stored_hash": _observation_hash(item),
                    }
                    for item in observations
                ]
            else:
                raise AssertionError(f"unexpected SQL: {query}")

        def fetchone(self):
            return self.one

        def fetchall(self):
            return self.many

    cursor = Cursor()

    @contextmanager
    def fake_transaction():
        yield cursor

    monkeypatch.setattr("layer3.store.db.tx", fake_transaction)
    result = append_observations("series-1", observations)

    assert result == {"inserted": 1000, "already_existed": 0}
    assert len(cursor.calls) == 3
    insert_sql, insert_params = cursor.calls[1]
    assert "jsonb_to_recordset" in insert_sql
    assert len(insert_params[0].obj) == 1000
    assert "ON CONFLICT" in insert_sql
