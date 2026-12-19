"""Deterministic bar-event simulation and portfolio accounting."""

from .engine import (
    BacktestResult,
    BacktestRunError,
    BacktestRunner,
    EquityPoint,
    LedgerEntry,
    OrderRecord,
    UnsupportedCapability,
)
from .spec import BacktestRequest, MarketRules, PortfolioConfig, StrategyDecision

__all__ = [
    "BacktestRequest",
    "BacktestResult",
    "BacktestRunError",
    "BacktestRunner",
    "EquityPoint",
    "LedgerEntry",
    "MarketRules",
    "OrderRecord",
    "PortfolioConfig",
    "StrategyDecision",
    "UnsupportedCapability",
]
