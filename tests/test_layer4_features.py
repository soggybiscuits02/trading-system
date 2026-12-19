"""Causality, reproducibility, and bounded feature-definition contracts."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import numpy as np
import pytest
from pydantic import ValidationError

from layer3.quality import BarObservation, QualityReport
from layer3.store import SnapshotResult
from layer4 import FeatureDefinition, FeatureEngine, FeaturePlan
from layer4.engine import FeatureEngineError


def _sha(value: object) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    ).hexdigest()


def _report() -> QualityReport:
    return QualityReport(
        status="pass",
        observations_seen=4,
        expected_observations=4,
        missing_bars=0,
        duplicate_bars=0,
        outlier_bars=0,
        out_of_order_bars=0,
        stale_bars=0,
        out_of_range_bars=0,
        corporate_action_events=0,
        corporate_action_affected_bars=0,
        missing_fraction=0,
        outlier_fraction=0,
        outlier_keys=[],
        duplicate_keys=[],
        policy_sha256="a" * 64,
        report_sha256="b" * 64,
    )


def _bars(closes: list[int], *, late_known: bool = False) -> list[BarObservation]:
    start = datetime(2025, 1, 1, tzinfo=UTC)
    result = []
    for index, close in enumerate(closes):
        event = start + timedelta(minutes=index)
        known = event + (timedelta(seconds=61) if late_known and index == 1 else timedelta(0))
        result.append(
            BarObservation(
                instrument="AAA",
                timeframe_seconds=60,
                event_time=event,
                known_at=known,
                source_revision="r1",
                source_sequence=index,
                open=Decimal(close),
                high=Decimal(close + 1),
                low=Decimal(close - 1),
                close=Decimal(close),
                volume=Decimal(100 + index),
            )
        )
    return result


def _snapshot(bars: list[BarObservation]) -> SnapshotResult:
    quality = _report().model_copy(
        update={"observations_seen": len(bars), "expected_observations": len(bars)}
    )
    start = bars[0].event_time
    end = bars[-1].event_time + timedelta(minutes=1)
    as_of = end
    manifest = {
        "manifest_version": "l3-snapshot-v1",
        "series_id": "unit-series",
        "provider": "fixture",
        "source_uri": "fixture://bars",
        "series_schema_version": "test-v1",
        "time_convention": "bar_start",
        "adjustment_basis": "raw",
        "range_start": start.isoformat(),
        "range_end_exclusive": end.isoformat(),
        "as_of": as_of.isoformat(),
        "timeframe_seconds": 60,
        "universe_id": None,
        "instruments": ["AAA"],
        "known_at_policy": "latest revision known by min(as_of, per-bar decision time)",
        "observations": [
            {
                **bar.model_dump(mode="json"),
                "content_sha256": _sha(bar.model_dump(mode="json")),
            }
            for bar in bars
        ],
        "corporate_actions_context_only": [],
        "quality_policy": {},
        "quality_report": quality.model_dump(mode="json"),
    }
    digest = _sha(manifest)
    return SnapshotResult(
        snapshot_id=f"L3SNAP_{digest[:32]}",
        series_id="unit-series",
        as_of=as_of,
        observations=len(bars),
        content_sha256=digest,
        quality=quality,
        manifest=manifest,
    )


def _plan() -> FeaturePlan:
    return FeaturePlan(
        timeframe_seconds=60,
        definitions=[
            FeatureDefinition(
                feature_id="close",
                operation="field",
                field="close",
                units="price",
                description="Raw close as known at the bar decision time.",
            ),
            FeatureDefinition(
                feature_id="return_1",
                operation="log_return",
                input_feature="close",
                periods=1,
                units="log_return",
                description="One-bar close-to-close log return.",
            ),
            FeatureDefinition(
                feature_id="mean_3",
                operation="rolling_mean",
                input_feature="return_1",
                window=3,
                min_periods=3,
                units="log_return",
                description="Trailing three-observation return mean.",
            ),
        ],
    )


def test_plan_hash_order_independent_and_lookback_is_transitive() -> None:
    plan = _plan()
    reversed_plan = FeaturePlan(
        timeframe_seconds=60,
        definitions=list(reversed(plan.definitions)),
    )
    assert plan.sha256() == reversed_plan.sha256()
    assert plan.lookback_bars("close") == 1
    assert plan.lookback_bars("return_1") == 2
    assert plan.lookback_bars("mean_3") == 4
    assert plan.warmup_bars("mean_3") == 3


def test_definition_rejects_ambiguous_parameters_and_unknown_inputs() -> None:
    with pytest.raises(ValidationError):
        FeatureDefinition(
            feature_id="bad",
            operation="field",
            field="close",
            periods=1,
            units="price",
            description="An invalid field definition.",
        )
    with pytest.raises(ValidationError):
        FeaturePlan(
            timeframe_seconds=60,
            definitions=[
                FeatureDefinition(
                    feature_id="cycle_a",
                    operation="lag",
                    input_feature="cycle_b",
                    periods=1,
                    units="x",
                    description="Should not resolve.",
                )
            ],
        )


def test_feature_engine_is_deterministic_causal_and_future_perturbation_safe() -> None:
    engine = FeatureEngine()
    plan = _plan()
    early = engine.compute(_snapshot(_bars([100, 101, 99, 103])), plan)
    extended = engine.compute(_snapshot(_bars([100, 101, 99, 103, 150, 80])), plan)
    repeated = engine.compute(_snapshot(_bars([100, 101, 99, 103])), plan)

    assert early.content_sha256 == repeated.content_sha256
    assert early.snapshot_sha256 == repeated.snapshot_sha256
    assert early.row_count == 4
    assert early.columns["mean_3"].valid.tolist() == [False, False, False, True]
    assert [early.value("close", i) for i in range(4)] == [100, 101, 99, 103]
    assert early.value("mean_3", 3) == pytest.approx(extended.value("mean_3", 3), abs=1e-14)
    assert np.array_equal(early.columns["mean_3"].values[:4], extended.columns["mean_3"].values[:4])
    assert early.available_at("mean_3", 3) == early.rows[3].decision_time
    assert early.columns["mean_3"].values.flags.writeable is False
    assert early.manifest()["lookback_bars"]["mean_3"] == 4


def test_late_known_bar_is_refused_even_if_manifest_is_self_consistent() -> None:
    with pytest.raises(FeatureEngineError, match="future or late-known"):
        FeatureEngine().compute(_snapshot(_bars([100, 101, 99], late_known=True)), _plan())


def test_future_dependent_operator_is_not_in_the_allowlist() -> None:
    with pytest.raises(ValidationError):
        FeatureDefinition(
            feature_id="forward_return",
            operation="forward_return",
            input_feature="close",
            periods=1,
            units="return",
            description="Must be rejected rather than silently evaluated.",
        )
