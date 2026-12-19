"""Synthetic scenario completeness and reproducible Monte Carlo tests."""

from datetime import UTC, datetime
from decimal import Decimal

from test_layer5_simulation import _request

from layer7 import (
    ParameterVariant,
    RegimeWindow,
    RobustnessPlan,
    StressScenario,
    monte_carlo_equity_paths,
    run_robustness,
)


def test_complete_required_matrix_is_reproducible_and_policy_bounded() -> None:
    request = _request()
    plan = RobustnessPlan(
        base_request=request,
        scenarios=(
            StressScenario(scenario_id="base"),
            StressScenario(
                scenario_id="delayed_cost_shock",
                fee_multiplier=Decimal(2),
                slippage_multiplier=Decimal(2),
                signal_delay_bars=1,
            ),
            StressScenario(
                scenario_id="missing_data",
                missing_bar_fraction=0.25,
                seed=404,
                required=False,
            ),
        ),
        regimes=(
            RegimeWindow(
                regime_id="full_period",
                start=datetime(2025, 1, 1, tzinfo=UTC),
                end_exclusive=datetime(2025, 1, 1, 0, 10, tzinfo=UTC),
            ),
        ),
        minimum_total_return=Decimal("-0.5"),
        maximum_drawdown_magnitude=Decimal("0.5"),
        maximum_loss_vs_base=Decimal("0.5"),
    )
    first = run_robustness(plan)
    second = run_robustness(plan)
    assert first == second
    assert first.status == "pass"
    assert first.required_case_count == 2
    assert first.completed_required_case_count == 2
    assert len(first.cases) == 3
    assert first.cases[0].regime_returns["full_period"] is not None


def test_missing_alternate_dataset_makes_required_matrix_incomplete() -> None:
    report = run_robustness(
        RobustnessPlan(
            base_request=_request(),
            scenarios=(
                StressScenario(scenario_id="base"),
                StressScenario(scenario_id="alternate", alternate_dataset_id="vendor_b"),
            ),
        )
    )
    assert report.status == "incomplete"
    alternate = next(case for case in report.cases if case.scenario_id == "alternate")
    assert alternate.status == "unsupported"
    assert alternate.run_id is None


def test_parameter_variants_are_fully_materialized_and_reported() -> None:
    base = _request()
    half_weight = base.decisions[0].model_copy(update={"target_weight": Decimal("0.5")})
    variant_request = base.model_copy(update={"decisions": (half_weight,)})
    report = run_robustness(
        RobustnessPlan(
            base_request=base,
            scenarios=(StressScenario(scenario_id="base"),),
            variants=(
                ParameterVariant(
                    variant_id="half_weight",
                    parameter_values={"target_weight": "0.5"},
                    request=variant_request,
                ),
            ),
            minimum_total_return=Decimal(-1),
        )
    )
    assert report.status == "pass"
    assert {case.variant_id for case in report.cases} == {"base", "half_weight"}
    assert len({case.result_sha256 for case in report.cases}) == 2


def test_seeded_circular_block_paths_preserve_provenance() -> None:
    returns = [0.01, -0.02, 0.015, 0.005, -0.01, 0.02]
    first = monte_carlo_equity_paths(
        returns,
        starting_equity=Decimal(1000),
        paths=500,
        horizon_observations=12,
        block_length=2,
        seed=9,
    )
    second = monte_carlo_equity_paths(
        returns,
        starting_equity=Decimal(1000),
        paths=500,
        horizon_observations=12,
        block_length=2,
        seed=9,
    )
    assert first == second
    assert first.ending_equity_p05 <= first.ending_equity_median <= first.ending_equity_p95
    assert 0 <= first.probability_of_loss <= 1
    assert first.method == "circular_moving_block_bootstrap"


def test_stress_multipliers_fail_closed_when_cost_bounds_are_exceeded() -> None:
    report = run_robustness(
        RobustnessPlan(
            base_request=_request(fee_bps=Decimal(100)),
            scenarios=(
                StressScenario(scenario_id="base"),
                StressScenario(scenario_id="impossible_cost", fee_multiplier=Decimal(100)),
            ),
        )
    )
    assert report.status == "incomplete"
    stress = next(case for case in report.cases if case.scenario_id == "impossible_cost")
    assert stress.status == "failed"
    assert "fee_bps" in stress.detail or "fee" in stress.detail.lower()
