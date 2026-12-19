"""Hand-checkable causal/event/accounting tests for Layer 5."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from layer3.quality import BarObservation, QualityReport
from layer3.store import SnapshotResult
from layer4 import FeatureDefinition, FeatureEngine, FeaturePlan
from layer5 import BacktestRequest, BacktestRunner, MarketRules, PortfolioConfig, StrategyDecision


def _hash(value: object) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    ).hexdigest()


def _snapshot(count: int = 4) -> tuple[SnapshotResult, FeaturePlan]:
    start = datetime(2025, 1, 1, tzinfo=UTC)
    bars = []
    for index in range(count):
        event = start + timedelta(minutes=index)
        open_price = 100 + 2 * index
        close_price = open_price + 1
        bars.append(
            BarObservation(
                instrument="AAA",
                timeframe_seconds=60,
                event_time=event,
                known_at=event,
                source_revision="r1",
                source_sequence=index,
                open=Decimal(open_price),
                high=Decimal(close_price + 1),
                low=Decimal(open_price - 1),
                close=Decimal(close_price),
                volume=Decimal(10),
            )
        )
    quality = QualityReport(
        status="pass",
        observations_seen=count,
        expected_observations=count,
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
    end = start + timedelta(minutes=count)
    manifest = {
        "manifest_version": "l3-snapshot-v1",
        "series_id": "layer5-unit-series",
        "provider": "fixture",
        "source_uri": "fixture://layer5",
        "series_schema_version": "test-v1",
        "time_convention": "bar_start",
        "adjustment_basis": "raw",
        "range_start": start.isoformat(),
        "range_end_exclusive": end.isoformat(),
        "as_of": end.isoformat(),
        "timeframe_seconds": 60,
        "universe_id": None,
        "instruments": ["AAA"],
        "known_at_policy": "latest revision known by min(as_of, per-bar decision time)",
        "observations": [
            {**bar.model_dump(mode="json"), "content_sha256": _hash(bar.model_dump(mode="json"))}
            for bar in bars
        ],
        "corporate_actions_context_only": [],
        "quality_policy": {},
        "quality_report": quality.model_dump(mode="json"),
    }
    digest = _hash(manifest)
    snapshot = SnapshotResult(
        snapshot_id=f"L3SNAP_{digest[:32]}",
        series_id="layer5-unit-series",
        as_of=end,
        observations=count,
        content_sha256=digest,
        quality=quality,
        manifest=manifest,
    )
    plan = FeaturePlan(
        timeframe_seconds=60,
        definitions=(
            FeatureDefinition(
                feature_id="close",
                operation="field",
                field="close",
                units="price",
                description="Bar close available by the source decision clock.",
            ),
        ),
    )
    return snapshot, plan


def _request(
    *,
    count: int = 4,
    max_participation: Decimal = Decimal(1),
    fee_bps: Decimal = Decimal(0),
    funding: Decimal = Decimal(0),
) -> BacktestRequest:
    snapshot, plan = _snapshot(count)
    artifact = FeatureEngine().compute(snapshot, plan)
    row = artifact.rows[0]
    decision = StrategyDecision(
        instrument="AAA",
        source_event_time=row.event_time,
        source_decision_time=row.decision_time,
        submitted_at=row.decision_time,
        target_weight=Decimal(1),
        feature_artifact_sha256=artifact.content_sha256,
        feature_ids=("close",),
    )
    return BacktestRequest(
        snapshot=snapshot,
        features=artifact,
        decisions=(decision,),
        config=PortfolioConfig(
            initial_cash=Decimal(100),
            fee_bps=fee_bps,
            half_spread_bps=Decimal(0),
            slippage_bps=Decimal(0),
            latency_seconds=0,
            max_order_age_seconds=180,
            max_participation=max_participation,
            max_gross_leverage=Decimal(2),
            funding_rate_annual={"AAA": funding},
            benchmark_instrument="AAA",
            allow_short=False,
        ),
        market_rules={
            "AAA": MarketRules(
                quote_currency="USD", tick_size=Decimal("0.01"), lot_size=Decimal("0.1")
            )
        },
    )


def test_hand_checkable_next_bar_fill_fees_and_buy_hold_benchmark() -> None:
    result = BacktestRunner().run(_request(fee_bps=Decimal(10)))
    order = result.orders[0]
    assert result.status == "synthetic_simulation"
    assert order.status == "filled"
    assert order.fills[0].timestamp == order.created_at
    assert order.fills[0].bar_event_time == result.equity_curve[0].timestamp
    assert order.fills[0].price == Decimal("102.00")
    assert order.fills[0].quantity == Decimal("0.9")
    assert order.fills[0].fee == Decimal("0.0918")
    assert result.final_equity == Decimal("104.4082")
    assert result.benchmark_final_equity == Decimal("106.9")
    assert result.total_return == result.final_equity / Decimal(100) - 1
    assert result.excess_return == result.total_return - result.benchmark_return
    assert (
        result.content_sha256 == BacktestRunner().run(_request(fee_bps=Decimal(10))).content_sha256
    )


def test_participation_limit_emits_partial_then_filled_lifecycle() -> None:
    result = BacktestRunner().run(_request(max_participation=Decimal("0.05")))
    order = result.orders[0]
    assert order.status == "filled"
    assert [fill.quantity for fill in order.fills] == [Decimal("0.5"), Decimal("0.4")]
    assert [item.to_status for item in order.transitions] == [
        "accepted",
        "partially_filled",
        "filled",
    ]


def test_latency_can_expire_an_order_without_lookahead_fill() -> None:
    request = _request(count=2)
    request = request.model_copy(
        update={"config": request.config.model_copy(update={"latency_seconds": 3600})}
    )
    result = BacktestRunner().run(request)
    assert result.orders[0].status == "expired"
    assert result.orders[0].fills == ()


def test_funding_is_a_separate_cash_event_using_elapsed_time() -> None:
    result = BacktestRunner().run(_request(funding=Decimal("0.36525")))
    funding = [entry for entry in result.ledger if entry.kind == "funding"]
    assert len(funding) == 3
    assert all(entry.cash_delta < 0 for entry in funding)
    assert result.final_equity < BacktestRunner().run(_request()).final_equity


def test_decision_must_reference_feature_available_at_its_source_clock() -> None:
    request = _request()
    decision = request.decisions[0].model_copy(
        update={
            "source_decision_time": request.decisions[0].source_decision_time + timedelta(seconds=1)
        }
    )
    request = request.model_copy(update={"decisions": (decision,)})
    with pytest.raises(ValueError, match="does not reference a row"):
        BacktestRunner().run(request)


def test_short_simulation_requires_explicit_borrow_assumption() -> None:
    request = _request()
    short = request.decisions[0].model_copy(update={"target_weight": Decimal(-1)})
    request = request.model_copy(
        update={
            "decisions": (short,),
            "config": request.config.model_copy(update={"allow_short": True}),
        }
    )
    with pytest.raises(ValueError, match="borrow rate"):
        BacktestRunner().run(request)


def test_short_borrow_cost_is_explicit_and_charged_separately() -> None:
    request = _request()
    short = request.decisions[0].model_copy(update={"target_weight": Decimal(-1)})
    config = request.config.model_copy(
        update={
            "allow_short": True,
            "borrow_rate_annual": {"AAA": Decimal("0.36525")},
        }
    )
    result = BacktestRunner().run(
        request.model_copy(update={"decisions": (short,), "config": config})
    )
    borrow = [entry for entry in result.ledger if entry.kind == "borrow"]
    assert len(borrow) == 3
    assert all(entry.cash_delta < 0 for entry in borrow)


def test_newer_target_cancels_an_unfilled_predecessor() -> None:
    request = _request()
    next_row = request.features.rows[1]
    second = StrategyDecision(
        instrument="AAA",
        source_event_time=next_row.event_time,
        source_decision_time=next_row.decision_time,
        submitted_at=next_row.decision_time,
        target_weight=Decimal("0.5"),
        feature_artifact_sha256=request.features.content_sha256,
        feature_ids=("close",),
    )
    request = request.model_copy(
        update={
            "decisions": (request.decisions[0], second),
            "config": request.config.model_copy(update={"latency_seconds": 60}),
        }
    )
    result = BacktestRunner().run(request)
    assert [order.status for order in result.orders] == ["cancelled", "filled"]
    assert result.orders[0].transitions[-1].to_status == "cancelled"


def test_gross_leverage_limit_records_a_rejected_order() -> None:
    request = _request()
    overweight = request.decisions[0].model_copy(update={"target_weight": Decimal("1.5")})
    request = request.model_copy(
        update={
            "decisions": (overweight,),
            "config": request.config.model_copy(update={"max_gross_leverage": Decimal(1)}),
        }
    )
    result = BacktestRunner().run(request)
    assert result.orders[0].status == "rejected"
    assert "leverage" in result.orders[0].rejection_reason
