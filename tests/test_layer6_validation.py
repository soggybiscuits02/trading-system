"""Synthetic-known-answer tests for temporal and statistical validation."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import numpy as np
import pytest

from layer6 import (
    benjamini_hochberg,
    bootstrap_confidence_interval,
    evaluate_oos_returns,
    holm_adjust,
    make_walk_forward_folds,
    pbo_cscv,
)


def test_walk_forward_purges_labels_and_embargoes_the_boundary() -> None:
    start = datetime(2025, 1, 1, tzinfo=UTC)
    timestamps = [start + timedelta(days=index) for index in range(20)]
    folds = make_walk_forward_folds(
        timestamps,
        initial_train_size=12,
        test_size=4,
        step_size=4,
        label_horizon=2,
        embargo=1,
    )
    assert [(fold.train_end_exclusive, fold.test_start) for fold in folds] == [(9, 12), (13, 16)]
    assert all(fold.purged_observations == 3 for fold in folds)
    assert folds[0].test_end_exclusive == 16


def test_walk_forward_rejects_unzoned_or_nonmonotonic_timestamps() -> None:
    start = datetime(2025, 1, 1, tzinfo=UTC)
    with pytest.raises(ValueError, match="strictly increasing"):
        make_walk_forward_folds(
            [start, start, start + timedelta(days=1)],
            initial_train_size=2,
            test_size=1,
            step_size=1,
        )
    with pytest.raises(ValueError, match="timezone-aware"):
        make_walk_forward_folds(
            [datetime(2025, 1, 1), datetime(2025, 1, 2)],
            initial_train_size=2,
            test_size=1,
            step_size=1,
        )


def test_moving_block_bootstrap_is_seeded_and_reports_assumptions() -> None:
    sample = [0.01, 0.02, -0.01, 0.00, 0.03, -0.02, 0.01, 0.02]
    first = bootstrap_confidence_interval(
        sample,
        statistic="mean",
        method="moving_block",
        block_length=2,
        replicates=1000,
        seed=123,
    )
    second = bootstrap_confidence_interval(
        sample,
        statistic="mean",
        method="moving_block",
        block_length=2,
        replicates=1000,
        seed=123,
    )
    assert first == second
    assert first.lower <= first.estimate <= first.upper
    assert first.sample_size == 8
    assert first.block_length == 2
    assert len(first.bootstrap_distribution_sha256) == 64


def test_multiple_hypothesis_adjustments_match_hand_calculation() -> None:
    p_values = {"a": 0.01, "b": 0.04, "c": 0.03}
    holm = {row.test_id: row.adjusted_p_value for row in holm_adjust(p_values)}
    bh = {row.test_id: row.adjusted_p_value for row in benjamini_hochberg(p_values)}
    assert holm == pytest.approx({"a": 0.03, "b": 0.06, "c": 0.06})
    assert bh == pytest.approx({"a": 0.03, "b": 0.04, "c": 0.04})


def test_oos_metrics_compound_returns_and_avoid_implicit_annualization() -> None:
    report = evaluate_oos_returns([0.1, -0.05, 0.02])
    assert report.cumulative_return == pytest.approx(1.1 * 0.95 * 1.02 - 1)
    assert report.sharpe_ratio is None
    annualized = evaluate_oos_returns([0.01, 0.02, -0.01], periods_per_year=12)
    assert annualized.sharpe_ratio == pytest.approx(
        (np.mean([0.01, 0.02, -0.01]) / np.std([0.01, 0.02, -0.01], ddof=1)) * np.sqrt(12)
    )


def test_cscv_selection_bias_is_deterministic_and_uses_full_matrix() -> None:
    returns = np.asarray(
        [
            [0.10, -0.08],
            [0.09, -0.07],
            [-0.20, 0.12],
            [-0.18, 0.11],
            [0.10, -0.08],
            [0.09, -0.07],
            [-0.20, 0.12],
            [-0.18, 0.11],
        ]
    )
    first = pbo_cscv(returns, partitions=4)
    second = pbo_cscv(returns, partitions=4)
    assert first == second
    assert first.combinations_evaluated == 6
    assert first.observations == 8
    assert 0 <= first.probability_of_backtest_overfitting <= 1
    assert first.probability_of_backtest_overfitting > 0
