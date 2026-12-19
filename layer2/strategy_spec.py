"""Strict Layer 2 validation for executable strategy specifications.

Layer 2 refuses legacy/incomplete rule documents instead of guessing missing
instruments, timeframes, order rules, sizing, risk limits, assumptions, or
invalidation policy. This validates a contract; it does not execute trading or
select data providers.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from layer1.contracts import MarketBlock, RuleSpec, StrategyContract, expression_features

__all__ = ["StrategySpecification", "StrategySpecificationError", "validate_strategy_spec"]


class StrategySpecificationError(ValueError):
    """The queued contract is incomplete, ambiguous, or internally inconsistent."""


class StrategySpecification(BaseModel):
    """The concrete execution-critical part of a formalized hypothesis."""

    model_config = ConfigDict(extra="forbid")

    hypothesis_id: str = Field(min_length=1)
    market: MarketBlock
    features: list[str] = Field(min_length=1)
    strategy: StrategyContract

    @model_validator(mode="after")
    def _all_expressions_bind_to_declared_features(self) -> StrategySpecification:
        declared = set(self.features)
        expressions = [
            self.strategy.entry.condition,
            self.strategy.exit.condition,
            self.strategy.risk.stop_condition,
            *(rule.condition for rule in self.strategy.invalidation_conditions),
        ]
        missing = set().union(*(expression_features(item) for item in expressions)) - declared
        if missing:
            raise ValueError("undeclared strategy features: " + ", ".join(sorted(missing)))
        return self


def validate_strategy_spec(rule_spec: Any) -> StrategySpecification:
    """Validate just the executable contract carried in a queued RuleSpec."""
    if not isinstance(rule_spec, dict):
        raise StrategySpecificationError("queued rule_spec must be an object")
    try:
        complete = RuleSpec.model_validate(rule_spec)
        return StrategySpecification.model_validate(
            {
                "hypothesis_id": complete.hypothesis_id,
                "market": complete.market,
                "features": complete.features,
                "strategy": complete.strategy,
            }
        )
    except ValidationError as exc:
        raise StrategySpecificationError(
            f"queued strategy specification is incomplete or invalid: {exc}"
        ) from exc
