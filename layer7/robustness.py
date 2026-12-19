"""Complete-matrix robustness/stress evaluation around the Layer 5 simulator."""

from __future__ import annotations

import hashlib
import itertools
import json
import math
from collections.abc import Iterable
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from layer3.quality import normalize_timestamp
from layer5 import (
    BacktestRequest,
    BacktestResult,
    BacktestRunError,
    BacktestRunner,
    UnsupportedCapability,
)
from layer5.spec import PortfolioConfig

__all__ = [
    "MonteCarloResult",
    "ParameterVariant",
    "RegimeWindow",
    "RobustnessCase",
    "RobustnessPlan",
    "RobustnessReport",
    "StressScenario",
    "monte_carlo_equity_paths",
    "run_robustness",
]


class StressScenario(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    scenario_id: str = Field(pattern=r"^[a-z][a-z0-9_.-]{0,63}$")
    required: bool = True
    fee_multiplier: Decimal = Field(default=Decimal(1), ge=0, le=100)
    spread_multiplier: Decimal = Field(default=Decimal(1), ge=0, le=100)
    slippage_multiplier: Decimal = Field(default=Decimal(1), ge=0, le=100)
    additional_latency_seconds: int = Field(default=0, ge=0, le=31_536_000)
    signal_delay_bars: int = Field(default=0, ge=0, le=100_000)
    missing_bar_fraction: float = Field(default=0, ge=0, le=1)
    seed: int = Field(default=0, ge=0, le=2**63 - 1)
    alternate_dataset_id: str | None = Field(default=None, min_length=1, max_length=128)


class ParameterVariant(BaseModel):
    """A fully materialized strategy decision set for one parameter setting."""

    model_config = ConfigDict(extra="forbid", frozen=True, arbitrary_types_allowed=True)

    variant_id: str = Field(pattern=r"^[a-z][a-z0-9_.-]{0,63}$")
    parameter_values: dict[str, str] = Field(min_length=1, max_length=64)
    request: BacktestRequest

    @field_validator("parameter_values")
    @classmethod
    def _clean_parameter_keys(cls, value: dict[str, str]) -> dict[str, str]:
        normalized = {key.strip(): str(item) for key, item in value.items()}
        if any(not key for key in normalized) or len(normalized) != len(value):
            raise ValueError("parameter names must be unique and non-empty after trimming")
        return normalized


class RegimeWindow(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    regime_id: str = Field(pattern=r"^[a-z][a-z0-9_.-]{0,63}$")
    start: datetime
    end_exclusive: datetime

    @field_validator("start", "end_exclusive", mode="before")
    @classmethod
    def _utc(cls, value: str | datetime) -> datetime:
        return normalize_timestamp(value)

    @model_validator(mode="after")
    def _positive_window(self) -> RegimeWindow:
        if self.end_exclusive <= self.start:
            raise ValueError("regime window must have positive duration")
        return self


class RobustnessPlan(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, arbitrary_types_allowed=True)

    base_request: BacktestRequest
    scenarios: tuple[StressScenario, ...] = Field(min_length=1, max_length=64)
    variants: tuple[ParameterVariant, ...] = Field(default=(), max_length=32)
    regimes: tuple[RegimeWindow, ...] = Field(default=(), max_length=64)
    alternate_datasets: dict[str, BacktestRequest] = Field(default_factory=dict, max_length=16)
    minimum_total_return: Decimal | None = None
    maximum_drawdown_magnitude: Decimal | None = Field(default=None, ge=0, le=1)
    maximum_loss_vs_base: Decimal | None = Field(default=None, ge=0, le=2)
    baseline_scenario_id: str = Field(default="base", pattern=r"^[a-z][a-z0-9_.-]{0,63}$")

    @field_validator("minimum_total_return", "maximum_drawdown_magnitude", "maximum_loss_vs_base")
    @classmethod
    def _finite_limits(cls, value: Decimal | None) -> Decimal | None:
        if value is not None and not value.is_finite():
            raise ValueError("robustness thresholds must be finite")
        return value

    @model_validator(mode="after")
    def _unique_and_sized(self) -> RobustnessPlan:
        scenario_ids = [scenario.scenario_id for scenario in self.scenarios]
        variant_ids = [variant.variant_id for variant in self.variants]
        regime_ids = [regime.regime_id for regime in self.regimes]
        if len(set(scenario_ids)) != len(scenario_ids):
            raise ValueError("scenario IDs must be unique")
        if len(set(variant_ids)) != len(variant_ids):
            raise ValueError("variant IDs must be unique")
        if len(set(regime_ids)) != len(regime_ids):
            raise ValueError("regime IDs must be unique")
        ordered_regimes = sorted(self.regimes, key=lambda item: item.start)
        if any(
            left.end_exclusive > right.start for left, right in itertools.pairwise(ordered_regimes)
        ):
            raise ValueError("regime windows must not overlap")
        if (1 + len(variant_ids)) * len(scenario_ids) > 512:
            raise ValueError("robustness matrix exceeds 512 variant-scenario runs")
        if self.maximum_loss_vs_base is not None:
            baseline = next(
                (
                    scenario
                    for scenario in self.scenarios
                    if scenario.scenario_id == self.baseline_scenario_id
                ),
                None,
            )
            if baseline is None or not baseline.required:
                raise ValueError("loss-versus-baseline policy needs a required baseline scenario")
        return self


class RobustnessCase(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    case_id: str
    variant_id: str
    scenario_id: str
    required: bool
    status: Literal["completed", "failed", "unsupported"]
    run_id: str | None
    result_sha256: str | None
    total_return: Decimal | None
    max_drawdown: Decimal | None
    regime_returns: dict[str, Decimal]
    missing_regimes: tuple[str, ...]
    detail: str


class RobustnessReport(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    status: Literal["pass", "fail", "incomplete", "not_evaluated"]
    cases: tuple[RobustnessCase, ...]
    scenario_matrix_sha256: str
    required_case_count: int
    completed_required_case_count: int
    policy: dict[str, str | None]
    report_sha256: str


class MonteCarloResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    paths: int
    horizon_observations: int
    block_length: int
    seed: int
    numpy_version: str
    starting_equity: Decimal
    ending_equity_p05: Decimal
    ending_equity_median: Decimal
    ending_equity_p95: Decimal
    probability_of_loss: float
    max_drawdown_p95: Decimal
    ending_distribution_sha256: str
    method: Literal["circular_moving_block_bootstrap"]


def run_robustness(
    plan: RobustnessPlan,
    *,
    runner: BacktestRunner | None = None,
) -> RobustnessReport:
    """Run every declared variant/scenario pair and aggregate without cherry-picking.

    The `required` flag is fixed in the plan. Missing alternate data, unsupported
    cases, or failed runs remain visible; they cannot be silently dropped from
    the required-case denominator.
    """
    runner = runner or BacktestRunner()
    variants = [("base", {}, plan.base_request)] + [
        (item.variant_id, item.parameter_values, item.request) for item in plan.variants
    ]
    cases: list[RobustnessCase] = []
    pair_keys: set[tuple[str, str]] = set()
    for variant_id, parameter_values, original_request in variants:
        for scenario in plan.scenarios:
            key = (variant_id, scenario.scenario_id)
            if key in pair_keys:
                raise ValueError(f"duplicate robustness pair {key}")
            pair_keys.add(key)
            case_id = f"{variant_id}::{scenario.scenario_id}"
            request = original_request
            try:
                if scenario.alternate_dataset_id is not None:
                    request = plan.alternate_datasets[scenario.alternate_dataset_id]
                request = _apply_scenario(request, scenario)
                result = runner.run(request)
                regime_returns, missing_regimes = _regime_returns(result, plan.regimes)
                status: Literal["completed", "failed", "unsupported"] = "completed"
                detail = json.dumps(parameter_values, sort_keys=True, separators=(",", ":"))
                cases.append(
                    RobustnessCase(
                        case_id=case_id,
                        variant_id=variant_id,
                        scenario_id=scenario.scenario_id,
                        required=scenario.required,
                        status=status,
                        run_id=result.run_id,
                        result_sha256=result.content_sha256,
                        total_return=result.total_return,
                        max_drawdown=result.max_drawdown,
                        regime_returns=regime_returns,
                        missing_regimes=missing_regimes,
                        detail=detail,
                    )
                )
            except (KeyError, BacktestRunError, ValueError) as exc:
                unsupported = isinstance(exc, (KeyError, UnsupportedCapability))
                cases.append(
                    RobustnessCase(
                        case_id=case_id,
                        variant_id=variant_id,
                        scenario_id=scenario.scenario_id,
                        required=scenario.required,
                        status="unsupported" if unsupported else "failed",
                        run_id=None,
                        result_sha256=None,
                        total_return=None,
                        max_drawdown=None,
                        regime_returns={},
                        missing_regimes=tuple(regime.regime_id for regime in plan.regimes),
                        detail=f"{type(exc).__name__}: {exc}",
                    )
                )

    required = [case for case in cases if case.required]
    completed_required = [case for case in required if case.status == "completed"]
    policy_declared = (
        plan.minimum_total_return is not None
        or plan.maximum_drawdown_magnitude is not None
        or plan.maximum_loss_vs_base is not None
    )
    baseline_returns = {
        case.variant_id: case.total_return
        for case in completed_required
        if case.scenario_id == plan.baseline_scenario_id and case.total_return is not None
    }
    baseline_missing = plan.maximum_loss_vs_base is not None and any(
        variant_id not in baseline_returns for variant_id, _, _ in variants
    )
    regime_coverage_missing = any(case.missing_regimes for case in required)
    if (
        not required
        or len(completed_required) != len(required)
        or baseline_missing
        or regime_coverage_missing
    ):
        report_status: Literal["pass", "fail", "incomplete", "not_evaluated"] = "incomplete"
    elif not policy_declared:
        report_status = "not_evaluated"
    else:
        violations = []
        for case in completed_required:
            if (
                plan.minimum_total_return is not None
                and case.total_return < plan.minimum_total_return
            ):
                violations.append(case.case_id)
            if (
                plan.maximum_drawdown_magnitude is not None
                and abs(min(case.max_drawdown, Decimal(0))) > plan.maximum_drawdown_magnitude
            ):
                violations.append(case.case_id)
            if (
                plan.maximum_loss_vs_base is not None
                and baseline_returns.get(case.variant_id) is not None
                and baseline_returns[case.variant_id] - case.total_return
                > plan.maximum_loss_vs_base
            ):
                violations.append(case.case_id)
        report_status = "fail" if violations else "pass"

    policy = {
        "minimum_total_return": str(plan.minimum_total_return)
        if plan.minimum_total_return is not None
        else None,
        "maximum_drawdown_magnitude": str(plan.maximum_drawdown_magnitude)
        if plan.maximum_drawdown_magnitude is not None
        else None,
        "maximum_loss_vs_base": str(plan.maximum_loss_vs_base)
        if plan.maximum_loss_vs_base is not None
        else None,
    }
    scenario_matrix = {
        "scenarios": [scenario.model_dump(mode="json") for scenario in plan.scenarios],
        "variants": [
            {
                "variant_id": variant_id,
                "parameters": parameters,
                "snapshot_sha256": request.snapshot.content_sha256,
                "feature_artifact_sha256": request.features.content_sha256,
            }
            for variant_id, parameters, request in variants
        ],
        "alternate_dataset_hashes": {
            key: request.snapshot.content_sha256
            for key, request in sorted(plan.alternate_datasets.items())
        },
        "regimes": [regime.model_dump(mode="json") for regime in plan.regimes],
        "policy": policy,
        "cases": [case.model_dump(mode="json") for case in cases],
    }
    matrix_hash = _hash(scenario_matrix)
    report_hash = _hash({"scenario_matrix_sha256": matrix_hash, "status": report_status})
    return RobustnessReport(
        status=report_status,
        cases=tuple(cases),
        scenario_matrix_sha256=matrix_hash,
        required_case_count=len(required),
        completed_required_case_count=len(completed_required),
        policy=policy,
        report_sha256=report_hash,
    )


def monte_carlo_equity_paths(
    returns: Iterable[float],
    *,
    starting_equity: Decimal,
    paths: int = 10_000,
    horizon_observations: int | None = None,
    block_length: int | None = None,
    seed: int = 0,
) -> MonteCarloResult:
    """Resample realized simple returns to stress order/path-of-returns risk.

    This is not a full rerun of the strategy or an independent market scenario;
    it assumes the historical return sample is representative of the resampled
    process and preserves dependence only up to the selected circular block.
    """
    sample = np.asarray(tuple(returns), dtype=np.float64)
    if sample.ndim != 1 or sample.size < 2 or not np.isfinite(sample).all():
        raise ValueError("returns must contain at least two finite observations")
    if np.any(sample <= -1):
        raise ValueError("simple returns must be greater than -100%")
    if not starting_equity.is_finite() or starting_equity <= 0:
        raise ValueError("starting_equity must be finite and positive")
    if paths < 100 or paths > 100_000:
        raise ValueError("paths must be in 100..100000")
    horizon = horizon_observations or int(sample.size)
    if horizon < 1 or horizon > 100_000:
        raise ValueError("horizon_observations must be in 1..100000")
    if paths * horizon > 2_000_000:
        raise ValueError(
            "Monte Carlo paths × horizon exceeds the two-million observation work limit"
        )
    length = block_length or max(1, round(sample.size ** (1 / 3)))
    if length < 1 or length > sample.size:
        raise ValueError("block_length must be in 1..sample size")
    if seed < 0 or seed > 2**63 - 1:
        raise ValueError("seed must fit a non-negative signed 64-bit integer")
    rng = np.random.default_rng(seed)
    endings = np.empty(paths, dtype="<f8")
    drawdowns = np.empty(paths, dtype="<f8")
    for index in range(paths):
        block_starts = rng.integers(0, sample.size, size=math.ceil(horizon / length))
        indices = np.concatenate(
            [np.arange(start, start + length) % sample.size for start in block_starts]
        )[:horizon]
        path = sample[indices]
        equity = float(starting_equity)
        peak = equity
        max_drawdown = 0.0
        for value in path:
            equity *= 1 + value
            peak = max(peak, equity)
            if peak > 0:
                max_drawdown = max(max_drawdown, 1 - equity / peak)
        endings[index] = equity
        drawdowns[index] = max_drawdown
    ending_quantiles = np.quantile(endings, [0.05, 0.5, 0.95], method="linear")
    drawdown_quantile = float(np.quantile(drawdowns, 0.95, method="linear"))
    return MonteCarloResult(
        paths=paths,
        horizon_observations=horizon,
        block_length=length,
        seed=seed,
        numpy_version=np.__version__,
        starting_equity=starting_equity,
        ending_equity_p05=Decimal(str(ending_quantiles[0])),
        ending_equity_median=Decimal(str(ending_quantiles[1])),
        ending_equity_p95=Decimal(str(ending_quantiles[2])),
        probability_of_loss=float(np.mean(endings < float(starting_equity))),
        max_drawdown_p95=Decimal(str(drawdown_quantile)),
        ending_distribution_sha256=hashlib.sha256(endings.tobytes()).hexdigest(),
        method="circular_moving_block_bootstrap",
    )


def _apply_scenario(request: BacktestRequest, scenario: StressScenario) -> BacktestRequest:
    config_payload = request.config.model_dump()
    config_payload.update(
        fee_bps=request.config.fee_bps * scenario.fee_multiplier,
        half_spread_bps=request.config.half_spread_bps * scenario.spread_multiplier,
        slippage_bps=request.config.slippage_bps * scenario.slippage_multiplier,
        latency_seconds=request.config.latency_seconds + scenario.additional_latency_seconds,
    )
    config = PortfolioConfig(**config_payload)
    delay = timedelta(seconds=scenario.signal_delay_bars * request.features.timeframe_seconds)
    decisions = tuple(
        decision.model_copy(update={"submitted_at": decision.submitted_at + delay})
        for decision in request.decisions
    )
    existing = set(request.excluded_bar_keys)
    if scenario.missing_bar_fraction:
        observations = request.snapshot.manifest["observations"]
        candidates = sorted(
            (item["instrument"], normalize_timestamp(item["event_time"])) for item in observations
        )
        count = min(len(candidates), round(len(candidates) * scenario.missing_bar_fraction))
        rng = np.random.default_rng(scenario.seed)
        if count:
            selected = rng.choice(len(candidates), size=count, replace=False)
            existing.update(candidates[int(index)] for index in selected)
    return BacktestRequest(
        snapshot=request.snapshot,
        features=request.features,
        decisions=decisions,
        config=config,
        market_rules=request.market_rules,
        excluded_bar_keys=tuple(sorted(existing)),
        run_label=f"{request.run_label}:{scenario.scenario_id}",
    )


def _regime_returns(
    result: BacktestResult, regimes: tuple[RegimeWindow, ...]
) -> tuple[dict[str, Decimal], tuple[str, ...]]:
    output: dict[str, Decimal] = {}
    missing: list[str] = []
    for regime in regimes:
        points = [
            point
            for point in result.equity_curve
            if regime.start <= point.timestamp < regime.end_exclusive
        ]
        if len(points) >= 2 and points[0].equity > 0:
            output[regime.regime_id] = points[-1].equity / points[0].equity - Decimal(1)
        else:
            missing.append(regime.regime_id)
    return output, tuple(missing)


def _hash(value: object) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    ).hexdigest()
