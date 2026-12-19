"""PostgreSQL integration tests for L3 revisions, snapshots and universe PIT."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from psycopg.errors import RestrictViolation

from layer1 import db
from layer3.quality import (
    BarObservation,
    CorporateActionIn,
    DataQualityInputError,
    QualityPolicy,
    UniverseMembershipIn,
)
from layer3.store import (
    SeriesInput,
    append_observations,
    build_point_in_time_snapshot,
    create_series,
    record_corporate_action,
    record_universe_membership,
)

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def series_id():
    db.apply_schema((ROOT / "db" / "schema_layer3.sql").read_text(encoding="utf-8"))
    identifier = f"l3-test-{uuid.uuid4().hex}"
    create_series(
        SeriesInput(
            series_id=identifier,
            provider="test-fixture",
            source_uri="fixture://bars",
            time_convention="bar_start",
            adjustment_basis="raw",
            schema_version="test-v1",
        )
    )
    universe = f"l3-universe-{uuid.uuid4().hex}"
    # L3 is append-only; UUID-scoped fixture rows are intentionally retained.
    # Deleting them during teardown would test a mutation the schema forbids.
    yield identifier, universe


def _bar(
    instrument: str,
    event_time: datetime,
    close: int,
    known_at: datetime | None = None,
    revision: str = "v1",
):
    return BarObservation(
        instrument=instrument,
        timeframe_seconds=60,
        event_time=event_time,
        known_at=known_at or event_time + timedelta(seconds=1),
        source_revision=revision,
        open=close,
        high=close + 1,
        low=close - 1,
        close=close,
        volume=100,
    )


def _policy() -> QualityPolicy:
    return QualityPolicy(
        max_missing_fraction=0,
        max_outlier_fraction=1,
        outlier_modified_z_threshold=100,
        corporate_action_handling="fail_if_unadjusted",
    )


def test_l3_tables_reject_update_delete_and_truncate(series_id):
    identifier, _ = series_id
    statements = [
        ("UPDATE l3_series SET provider = provider WHERE series_id = %s", (identifier,)),
        ("DELETE FROM l3_series WHERE series_id = %s", (identifier,)),
        ("TRUNCATE l3_observations", ()),
    ]
    for statement, params in statements:
        with pytest.raises(RestrictViolation, match="append-only"), db.tx() as cur:
            cur.execute(statement, params)


def test_observation_revisions_are_append_only_and_pit_selects_as_known(series_id):
    identifier, _ = series_id
    start = datetime(2025, 1, 1, tzinfo=UTC)
    bars = [_bar("BTC-USD", start + timedelta(minutes=i), 100 + i) for i in range(3)]
    correction = _bar(
        "BTC-USD",
        start + timedelta(minutes=1),
        180,
        known_at=start + timedelta(days=1),
        revision="corrected-v2",
    )

    assert append_observations(identifier, bars) == {"inserted": 3, "already_existed": 0}
    assert append_observations(identifier, bars) == {"inserted": 0, "already_existed": 3}
    assert append_observations(identifier, [correction]) == {"inserted": 1, "already_existed": 0}

    snapshot = build_point_in_time_snapshot(
        series_id=identifier,
        range_start=start,
        range_end=start + timedelta(minutes=3),
        as_of=start + timedelta(days=2),
        timeframe_seconds=60,
        instruments=["BTC-USD"],
        policy=_policy(),
    )

    replay = build_point_in_time_snapshot(
        series_id=identifier,
        range_start=start,
        range_end=start + timedelta(minutes=3),
        as_of=start + timedelta(days=2),
        timeframe_seconds=60,
        instruments=["BTC-USD"],
        policy=_policy(),
    )
    selected = [
        item
        for item in snapshot.manifest["observations"]
        if item["event_time"] == (start + timedelta(minutes=1)).isoformat()
    ]
    assert replay.snapshot_id == snapshot.snapshot_id
    assert replay.content_sha256 == snapshot.content_sha256
    assert len(selected) == 1
    assert selected[0]["close"] == "101"
    assert snapshot.quality.missing_bars == 0
    assert snapshot.quality.status == "pass"


def test_conflicting_revision_rolls_back_the_entire_batch(series_id):
    identifier, _ = series_id
    start = datetime(2025, 1, 1, tzinfo=UTC)
    original = _bar("BTC-USD", start, 100)
    conflict = _bar("BTC-USD", start, 999, known_at=original.known_at, revision="conflicting-v1")
    additional = _bar("BTC-USD", start + timedelta(minutes=1), 101)
    append_observations(identifier, [original])

    with pytest.raises(DataQualityInputError, match="same event/known timestamp"):
        append_observations(identifier, [additional, conflict])

    with db.tx() as cur:
        cur.execute(
            "SELECT count(*) AS count FROM l3_observations WHERE series_id = %s",
            (identifier,),
        )
        assert cur.fetchone()["count"] == 1


def test_pit_universe_keeps_historical_constituents_and_excludes_future_members(series_id):
    identifier, universe = series_id
    start = datetime(2025, 1, 1, tzinfo=UTC)
    earlier = start - timedelta(days=30)
    record_universe_membership(
        UniverseMembershipIn(
            universe_id=universe,
            instrument="OLD-USD",
            valid_from=earlier,
            valid_to=start + timedelta(minutes=1),
            known_at=earlier,
            member=True,
            source_revision="membership-v1",
        )
    )
    record_universe_membership(
        UniverseMembershipIn(
            universe_id=universe,
            instrument="NEW-USD",
            valid_from=start + timedelta(minutes=1),
            valid_to=None,
            known_at=earlier,
            member=True,
            source_revision="membership-v1",
        )
    )
    append_observations(
        identifier,
        [
            _bar("OLD-USD", start, 100),
            _bar("NEW-USD", start + timedelta(minutes=1), 101),
        ],
    )

    snapshot = build_point_in_time_snapshot(
        series_id=identifier,
        range_start=start,
        range_end=start + timedelta(minutes=2),
        as_of=start + timedelta(days=1),
        timeframe_seconds=60,
        universe_id=universe,
        policy=_policy(),
    )

    assert [item["instrument"] for item in snapshot.manifest["observations"]] == [
        "NEW-USD",
        "OLD-USD",
    ]
    assert snapshot.quality.missing_bars == 0
    assert snapshot.manifest["universe_id"] == universe


def test_unadjusted_split_is_explicitly_failed_by_quality_policy(series_id):
    identifier, _ = series_id
    start = datetime(2025, 1, 1, tzinfo=UTC)
    append_observations(
        identifier,
        [_bar("SPLIT-USD", start, 100), _bar("SPLIT-USD", start + timedelta(minutes=1), 50)],
    )
    record_corporate_action(
        identifier,
        CorporateActionIn(
            action_id="split-001",
            instrument="SPLIT-USD",
            action_type="split",
            effective_at=start + timedelta(minutes=1),
            known_at=start + timedelta(minutes=2),
            source_revision="actions-v1",
            split_ratio=2,
        ),
    )

    snapshot = build_point_in_time_snapshot(
        series_id=identifier,
        range_start=start,
        range_end=start + timedelta(minutes=2),
        as_of=start + timedelta(days=1),
        timeframe_seconds=60,
        instruments=["SPLIT-USD"],
        policy=_policy(),
    )

    assert snapshot.quality.status == "fail"
    assert snapshot.quality.corporate_action_events == 1
    assert snapshot.quality.corporate_action_affected_bars == 1
    assert snapshot.manifest["corporate_actions_context_only"][0]["split_ratio"] == "2"
