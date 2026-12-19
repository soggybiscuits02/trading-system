"""Deterministic walk-forward, bootstrap and selection-bias diagnostics.

These utilities calculate descriptive/statistical summaries. They do not
certify a strategy, guarantee independent observations, or replace a
pre-registered analysis plan. Assumptions are carried in each output record.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import math
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field

__all__ = [
    "ConfidenceInterval",
    "MultipleTestResult",
    "OutOfSampleMetrics",
    "PBOResult",
    "WalkForwardFold",
    "benjamini_hochberg",
    "bootstrap_confidence_interval",
    "evaluate_oos_returns",
    "holm_adjust",
    "make_walk_forward_folds",
    "pbo_cscv",
]


class WalkForwardFold(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    fold_id: int = Field(ge=0)
    train_start: int = Field(ge=0)
    train_end_exclusive: int = Field(ge=1)
    test_start: int = Field(ge=1)
    test_end_exclusive: int = Field(ge=2)
    purged_observations: int = Field(ge=0)


class ConfidenceInterval(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    statistic: Literal["mean", "sharpe"]
    estimate: float
    lower: float
    upper: float
    confidence_level: float
    method: Literal["iid", "moving_block"]
    sample_size: int
    bootstrap_replicates: int
    block_length: int
    seed: int
    p_value_two_sided: float
    bootstrap_distribution_sha256: str


class MultipleTestResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    test_id: str
    raw_p_value: float
    adjusted_p_value: float
    reject: bool
    method: Literal["holm", "benjamini_hochberg"]
    family_size: int
    alpha: float


class OutOfSampleMetrics(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    observations: int
    cumulative_return: float
    arithmetic_mean_return: float
    volatility_per_period: float
    sharpe_ratio: float | None
    periods_per_year: float | None
    risk_free_per_period: float
    sample_sha256: str


class PBOResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    strategies: int
    observations: int
    partitions: int
    combinations_evaluated: int
    probability_of_backtest_overfitting: float
    median_oos_rank_fraction: float
    rank_fractions: tuple[float, ...]
    returns_matrix_sha256: str
    block_assignment_sha256: str


def make_walk_forward_folds(
    timestamps: Sequence[datetime],
    *,
    initial_train_size: int,
    test_size: int,
    step_size: int,
    label_horizon: int = 1,
    embargo: int = 0,
    anchored: bool = True,
    max_train_size: int | None = None,
) -> tuple[WalkForwardFold, ...]:
    """Create expanding/rolling folds with label-horizon purge and embargo.

    Index intervals are half-open. At least `label_horizon + embargo` samples
    separate the last permitted training observation from test start. The
    caller owns the sampling unit (e.g. bars, trades or independent episodes).
    """
    if initial_train_size < 2 or test_size < 1 or step_size < 1:
        raise ValueError("train size must be >=2 and test/step sizes must be positive")
    if label_horizon < 1 or embargo < 0:
        raise ValueError("label_horizon must be positive and embargo non-negative")
    if max_train_size is not None and max_train_size < 2:
        raise ValueError("max_train_size must be at least two")
    normalized = tuple(_aware_utc(item) for item in timestamps)
    if any(left >= right for left, right in itertools.pairwise(normalized)):
        raise ValueError("timestamps must be strictly increasing and unique")

    folds: list[WalkForwardFold] = []
    test_start = initial_train_size
    fold_id = 0
    while test_start < len(normalized):
        train_end = test_start - label_horizon - embargo
        if train_end < 2:
            raise ValueError("purge and embargo leave fewer than two training observations")
        train_start = 0 if anchored else max(0, train_end - (max_train_size or initial_train_size))
        if max_train_size is not None and anchored:
            train_start = max(0, train_end - max_train_size)
        if len(folds) >= 10_000:
            raise ValueError("walk-forward plan exceeds the 10,000-fold safety limit")
        folds.append(
            WalkForwardFold(
                fold_id=fold_id,
                train_start=train_start,
                train_end_exclusive=train_end,
                test_start=test_start,
                test_end_exclusive=min(test_start + test_size, len(normalized)),
                purged_observations=test_start - train_end,
            )
        )
        fold_id += 1
        test_start += step_size
    if not folds:
        raise ValueError("not enough observations for one out-of-sample fold")
    return tuple(folds)


def bootstrap_confidence_interval(
    returns: Iterable[float],
    *,
    statistic: Literal["mean", "sharpe"] = "mean",
    method: Literal["iid", "moving_block"] = "moving_block",
    confidence_level: float = 0.95,
    replicates: int = 10_000,
    seed: int = 0,
    block_length: int | None = None,
    periods_per_year: float = 252.0,
) -> ConfidenceInterval:
    """Percentile interval and centered-bootstrap two-sided null p-value.

    `moving_block` preserves short-range serial structure with overlapping
    blocks; it still assumes the declared block length is scientifically
    defensible. IID resampling is explicit and should not be used for dependent
    returns without justification.
    """
    sample = _finite_vector(returns, minimum=3)
    if not 0 < confidence_level < 1:
        raise ValueError("confidence_level must lie strictly between zero and one")
    if replicates < 100 or replicates > 100_000:
        raise ValueError("bootstrap replicates must be in 100..100000")
    if replicates * sample.size > 20_000_000:
        raise ValueError("bootstrap replicate/sample product exceeds the 20-million work limit")
    if seed < 0 or seed > 2**63 - 1:
        raise ValueError("seed must fit a non-negative signed 64-bit integer")
    if periods_per_year <= 0 or not math.isfinite(periods_per_year):
        raise ValueError("periods_per_year must be finite and positive")
    length = block_length or max(1, round(sample.size ** (1 / 3)))
    if not 1 <= length <= sample.size:
        raise ValueError("block_length must be in 1..sample size")
    if method == "iid":
        length = 1
    rng = np.random.default_rng(seed)
    distribution = np.empty(replicates, dtype="<f8")
    centered_distribution = np.empty(replicates, dtype="<f8")
    centered = sample - float(sample.mean())
    for replicate in range(replicates):
        indices = _bootstrap_indices(rng, sample.size, length, method)
        distribution[replicate] = _statistic(sample[indices], statistic, periods_per_year)
        centered_distribution[replicate] = _statistic(
            centered[indices], statistic, periods_per_year
        )
    alpha_tail = (1 - confidence_level) / 2
    estimate = _statistic(sample, statistic, periods_per_year)
    lower, upper = np.quantile(distribution, [alpha_tail, 1 - alpha_tail], method="linear")
    null_extreme = int(np.count_nonzero(np.abs(centered_distribution) >= abs(estimate)))
    p_value = (null_extreme + 1) / (replicates + 1)
    digest = hashlib.sha256(distribution.tobytes(order="C")).hexdigest()
    return ConfidenceInterval(
        statistic=statistic,
        estimate=float(estimate),
        lower=float(lower),
        upper=float(upper),
        confidence_level=confidence_level,
        method=method,
        sample_size=int(sample.size),
        bootstrap_replicates=replicates,
        block_length=length,
        seed=seed,
        p_value_two_sided=float(p_value),
        bootstrap_distribution_sha256=digest,
    )


def holm_adjust(
    p_values: Mapping[str, float], *, alpha: float = 0.05
) -> tuple[MultipleTestResult, ...]:
    """Holm step-down family-wise error correction with monotone adjusted p's."""
    ordered = _validate_p_values(p_values, alpha)
    count = len(ordered)
    running = 0.0
    adjusted: dict[str, float] = {}
    for rank, (test_id, raw) in enumerate(ordered):
        running = max(running, min(1.0, (count - rank) * raw))
        adjusted[test_id] = running
    return tuple(
        MultipleTestResult(
            test_id=test_id,
            raw_p_value=raw,
            adjusted_p_value=adjusted[test_id],
            reject=adjusted[test_id] <= alpha,
            method="holm",
            family_size=count,
            alpha=alpha,
        )
        for test_id, raw in sorted(ordered, key=lambda item: item[0])
    )


def benjamini_hochberg(
    p_values: Mapping[str, float], *, alpha: float = 0.05
) -> tuple[MultipleTestResult, ...]:
    """Benjamini-Hochberg false-discovery-rate correction."""
    ordered = _validate_p_values(p_values, alpha)
    count = len(ordered)
    adjusted: dict[str, float] = {}
    running = 1.0
    for rank in range(count - 1, -1, -1):
        test_id, raw = ordered[rank]
        running = min(running, raw * count / (rank + 1))
        adjusted[test_id] = min(1.0, running)
    return tuple(
        MultipleTestResult(
            test_id=test_id,
            raw_p_value=raw,
            adjusted_p_value=adjusted[test_id],
            reject=adjusted[test_id] <= alpha,
            method="benjamini_hochberg",
            family_size=count,
            alpha=alpha,
        )
        for test_id, raw in sorted(ordered, key=lambda item: item[0])
    )


def evaluate_oos_returns(
    returns: Iterable[float],
    *,
    periods_per_year: float | None = None,
    risk_free_per_period: float = 0.0,
) -> OutOfSampleMetrics:
    """Summarize an explicitly out-of-sample simple-return series."""
    sample = _finite_vector(returns, minimum=1)
    if np.any(sample <= -1):
        raise ValueError("simple returns must be greater than -100%")
    if not math.isfinite(risk_free_per_period):
        raise ValueError("risk-free return must be finite")
    if periods_per_year is not None and (
        not math.isfinite(periods_per_year) or periods_per_year <= 0
    ):
        raise ValueError("periods_per_year must be finite and positive")
    mean = float(sample.mean())
    volatility = float(sample.std(ddof=1)) if sample.size > 1 else 0.0
    sharpe = None
    if periods_per_year is not None and volatility > 0:
        sharpe = ((mean - risk_free_per_period) / volatility) * math.sqrt(periods_per_year)
    compounded = float(np.prod(1 + sample, dtype=np.float64) - 1)
    return OutOfSampleMetrics(
        observations=int(sample.size),
        cumulative_return=compounded,
        arithmetic_mean_return=mean,
        volatility_per_period=volatility,
        sharpe_ratio=sharpe,
        periods_per_year=periods_per_year,
        risk_free_per_period=risk_free_per_period,
        sample_sha256=hashlib.sha256(sample.astype("<f8", copy=False).tobytes()).hexdigest(),
    )


def pbo_cscv(returns_by_trial: np.ndarray, *, partitions: int = 8) -> PBOResult:
    """Estimate PBO using combinatorially symmetric cross-validation.

    Matrix shape is `(time observations, candidate trials)`; equal contiguous
    blocks are assigned to complementary in/out sample sets. Candidate choice
    uses in-sample arithmetic mean, with stable lowest-index tie-breaking.
    The result is a selection-bias diagnostic, not an OOS performance estimate.
    """
    matrix = np.asarray(returns_by_trial, dtype=np.float64)
    if matrix.ndim != 2 or not np.isfinite(matrix).all():
        raise ValueError("returns_by_trial must be a finite 2-D array")
    observations, strategies = matrix.shape
    if strategies < 2 or strategies > 512 or partitions < 4 or partitions > 16 or partitions % 2:
        raise ValueError("PBO needs 2..512 strategies and an even partition count in 4..16")
    if np.any(matrix <= -1):
        raise ValueError("simple returns must be greater than -100%")
    if observations < partitions or observations % partitions:
        raise ValueError("observations must divide evenly into the requested partitions")
    blocks = np.split(np.arange(observations), partitions)
    ranks: list[float] = []
    choices: list[list[int]] = []
    for in_sample_partition_ids in itertools.combinations(range(partitions), partitions // 2):
        in_ids = set(in_sample_partition_ids)
        in_indices = np.concatenate(
            [blocks[index] for index in range(partitions) if index in in_ids]
        )
        out_indices = np.concatenate(
            [blocks[index] for index in range(partitions) if index not in in_ids]
        )
        in_scores = matrix[in_indices].mean(axis=0)
        selected = int(np.argmax(in_scores))
        out_scores = matrix[out_indices].mean(axis=0)
        # Midrank makes ties deterministic and avoids claiming a strict winner.
        below = int(np.count_nonzero(out_scores < out_scores[selected]))
        tied = int(np.count_nonzero(out_scores == out_scores[selected]))
        fraction = (below + (tied + 1) / 2) / (strategies + 1)
        ranks.append(float(fraction))
        choices.append(list(in_sample_partition_ids))
    rank_array = np.asarray(ranks)
    pbo = float(np.mean(rank_array < 0.5))
    digest = hashlib.sha256(json.dumps(choices, separators=(",", ":")).encode("utf-8")).hexdigest()
    return PBOResult(
        strategies=strategies,
        observations=observations,
        partitions=partitions,
        combinations_evaluated=len(ranks),
        probability_of_backtest_overfitting=pbo,
        median_oos_rank_fraction=float(np.median(rank_array)),
        rank_fractions=tuple(ranks),
        returns_matrix_sha256=hashlib.sha256(
            matrix.astype("<f8", copy=False).tobytes()
        ).hexdigest(),
        block_assignment_sha256=digest,
    )


def _bootstrap_indices(
    rng: np.random.Generator,
    sample_size: int,
    block_length: int,
    method: Literal["iid", "moving_block"],
) -> np.ndarray:
    if method == "iid":
        return rng.integers(0, sample_size, size=sample_size)
    starts = rng.integers(
        0, sample_size - block_length + 1, size=math.ceil(sample_size / block_length)
    )
    return np.concatenate([np.arange(start, start + block_length) for start in starts])[
        :sample_size
    ]


def _statistic(
    values: np.ndarray, statistic: Literal["mean", "sharpe"], periods_per_year: float
) -> float:
    mean = float(values.mean())
    if statistic == "mean":
        return mean
    deviation = float(values.std(ddof=1))
    return (mean / deviation) * math.sqrt(periods_per_year) if deviation > 0 else 0.0


def _finite_vector(values: Iterable[float], *, minimum: int) -> np.ndarray:
    sample = np.asarray(tuple(values), dtype=np.float64)
    if (
        sample.ndim != 1
        or sample.size < minimum
        or sample.size > 1_000_000
        or not np.isfinite(sample).all()
    ):
        raise ValueError(f"expected at least {minimum} finite one-dimensional observations")
    return sample


def _validate_p_values(p_values: Mapping[str, float], alpha: float) -> list[tuple[str, float]]:
    if not 0 < alpha < 1:
        raise ValueError("alpha must lie strictly between zero and one")
    if not p_values:
        raise ValueError("at least one hypothesis is required")
    normalized = []
    for test_id, value in p_values.items():
        if not test_id.strip() or not math.isfinite(value) or not 0 <= value <= 1:
            raise ValueError("test IDs must be non-empty and p-values must lie in [0, 1]")
        normalized.append((test_id.strip(), float(value)))
    if len({test_id for test_id, _ in normalized}) != len(normalized):
        raise ValueError("test IDs must be unique after trimming")
    return sorted(normalized, key=lambda item: (item[1], item[0]))


def _aware_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("timestamps must be timezone-aware")
    return value.astimezone(UTC)
