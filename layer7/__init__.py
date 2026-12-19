"""Predeclared robustness matrices and return-path stress diagnostics."""

from .robustness import (
    MonteCarloResult,
    ParameterVariant,
    RegimeWindow,
    RobustnessCase,
    RobustnessPlan,
    RobustnessReport,
    StressScenario,
    monte_carlo_equity_paths,
    run_robustness,
)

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
