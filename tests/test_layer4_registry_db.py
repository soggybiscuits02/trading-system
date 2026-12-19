"""PostgreSQL integration for immutable Layer 4 feature lineage."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from psycopg.errors import RestrictViolation

from layer1 import db
from layer3.quality import BarObservation, QualityPolicy
from layer3.store import (
    SeriesInput,
    append_observations,
    build_point_in_time_snapshot,
    create_series,
)
from layer4 import FeatureDefinition, FeatureEngine, FeaturePlan, register_artifact

ROOT = Path(__file__).resolve().parents[1]


def test_feature_artifact_registration_is_idempotent_and_append_only() -> None:
    for filename in ("schema_layer3.sql", "schema_layer4.sql"):
        db.apply_schema((ROOT / "db" / filename).read_text(encoding="utf-8"))

    series_id = f"l4-registry-{uuid.uuid4().hex}"
    create_series(
        SeriesInput(
            series_id=series_id,
            provider="test-fixture",
            source_uri="fixture://layer4-registry",
            time_convention="bar_start",
            adjustment_basis="raw",
            schema_version="test-v1",
        )
    )
    start = datetime(2025, 1, 1, tzinfo=UTC)
    bars = [
        BarObservation(
            instrument="AAA",
            timeframe_seconds=60,
            event_time=start + timedelta(minutes=index),
            known_at=start + timedelta(minutes=index, seconds=1),
            source_revision="r1",
            source_sequence=index,
            open=100 + index,
            high=101 + index,
            low=99 + index,
            close=100 + index,
            volume=100 + index,
        )
        for index in range(3)
    ]
    append_observations(series_id, bars)
    snapshot = build_point_in_time_snapshot(
        series_id=series_id,
        range_start=start,
        range_end=start + timedelta(minutes=3),
        as_of=start + timedelta(days=1),
        timeframe_seconds=60,
        instruments=["AAA"],
        policy=QualityPolicy(
            max_missing_fraction=0,
            max_outlier_fraction=0,
            outlier_modified_z_threshold=3.5,
            corporate_action_handling="keep_raw_with_context",
        ),
    )
    plan = FeaturePlan(
        timeframe_seconds=60,
        definitions=(
            FeatureDefinition(
                feature_id="close",
                operation="field",
                field="close",
                units="price",
                description="Raw close available at the decision clock.",
            ),
        ),
    )
    artifact = FeatureEngine().compute(snapshot, plan)

    first = register_artifact(artifact)
    second = register_artifact(artifact)
    assert first["inserted"] is True
    assert second["inserted"] is False
    assert first["artifact_sha256"] == second["artifact_sha256"]

    with db.tx() as cur:
        cur.execute(
            "SELECT count(*) AS count FROM l4_feature_artifacts WHERE artifact_sha256 = %s",
            (artifact.content_sha256,),
        )
        assert cur.fetchone()["count"] == 1

    with pytest.raises(RestrictViolation, match="append-only"), db.tx() as cur:
        cur.execute(
            "UPDATE l4_feature_versions SET timeframe_seconds = timeframe_seconds "
            "WHERE feature_version = %s",
            (artifact.feature_plan_sha256,),
        )
