"""Shared Pydantic contracts for Layer 1.

These are the cross-component interface.  Every agent, the API layer and the
pipeline validate against these types, so a change here is a change to the
whole system's contract.
"""

from __future__ import annotations

import ast
import hashlib
import math
from datetime import datetime, timezone
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

# ---------------------------------------------------------------------
# Source collection
# ---------------------------------------------------------------------

SourceType = Literal["youtube", "pdf", "github", "article", "note", "manual"]
Tier = Annotated[int, Field(ge=1, le=5)]


class SourceIn(BaseModel):
    """A research input, before it is assigned an identity."""

    model_config = ConfigDict(extra="forbid")

    source_type: SourceType
    title: str = Field(min_length=1, max_length=500)
    author: str | None = None
    url: str | None = None
    content: str = Field(min_length=1, max_length=2_000_000)
    date: datetime | None = None
    tier: Tier | None = None

    @field_validator("date")
    @classmethod
    def _naive_to_utc(cls, v: datetime | None) -> datetime | None:
        # Naive timestamps are rejected downstream; normalize on the way in
        # so the stored value is always unambiguous.
        if v is not None and v.tzinfo is None:
            return v.replace(tzinfo=timezone.utc)
        return v


class Source(BaseModel):
    """An immutable stored source."""

    model_config = ConfigDict(extra="forbid")

    source_id: str
    source_type: SourceType
    title: str
    author: str | None = None
    url: str | None = None
    content: str
    content_sha256: str
    date: datetime
    tier: int
    ingested_at: datetime

    @property
    def word_count(self) -> int:
        return len(self.content.split())


# ---------------------------------------------------------------------
# Mechanism extraction
# ---------------------------------------------------------------------


class Mechanism(BaseModel):
    """An economic mechanism, not a trade signal."""

    model_config = ConfigDict(extra="forbid")

    mechanism_name: str = Field(min_length=1, max_length=200)
    observation: str = Field(min_length=1)
    mechanism_description: str = Field(min_length=1)
    candidate_variables: list[str] = Field(min_length=1)
    domain: str | None = None


class MechanismRecord(Mechanism):
    mechanism_id: str
    source_id: str
    extraction_model: str
    prompt_version: str
    created_at: datetime


# ---------------------------------------------------------------------
# Hypotheses
# ---------------------------------------------------------------------


class Hypothesis(BaseModel):
    """A falsifiable claim.  'Falsifiable' is enforced, not aspirational."""

    model_config = ConfigDict(extra="forbid")

    hypothesis_id: str
    mechanism_id: str
    statement: str = Field(min_length=1)
    expected_mechanism: str = Field(min_length=1)
    candidate_variables: list[str] = Field(default_factory=list)
    status: str = "proposed"
    generator_model: str
    prompt_version: str
    created_at: datetime


# ---------------------------------------------------------------------
# Formalized rule spec
# ---------------------------------------------------------------------


class Signal(BaseModel):
    model_config = ConfigDict(extra="forbid")

    condition: str = Field(min_length=1)
    horizon: str = "unspecified"
    notes: str | None = None


class HypothesisBlock(BaseModel):
    model_config = ConfigDict(extra="forbid")

    statement: str
    signal: Signal
    null: str = Field(
        min_length=1,
        description="The observation that would refute this hypothesis.",
    )


class MarketBlock(BaseModel):
    """Explicit tradable scope; no Layer 2 defaults or inferred instruments."""

    model_config = ConfigDict(extra="forbid")

    asset_class: str = Field(min_length=1, max_length=80)
    universe: str = Field(min_length=1, max_length=200)
    instruments: list[str] = Field(min_length=1, max_length=100)
    timeframe: str = Field(pattern=r"^[1-9][0-9]*(?:s|m|h|d|w)$")

    @field_validator("instruments")
    @classmethod
    def _explicit_unique_instruments(cls, value: list[str]) -> list[str]:
        cleaned = [item.strip() for item in value]
        if any(
            not item or item.casefold() in {"all", "*", "unspecified", "tbd"}
            for item in cleaned
        ):
            raise ValueError("instruments must name concrete, non-placeholder instrument IDs")
        if len({item.casefold() for item in cleaned}) != len(cleaned):
            raise ValueError("instruments must be unique, ignoring case")
        return cleaned


_EXPRESSION_ARITY = {
    "abs": (1, 1),
    "clip": (3, 3),
    "diff": (2, 2),
    "lag": (2, 2),
    "log": (1, 1),
    "mean": (2, 2),
    "rank": (1, 1),
    "sign": (1, 1),
    "std": (2, 2),
    "zscore": (2, 2),
    "min": (2, 20),
    "max": (2, 20),
}
_EXPRESSION_FUNCTIONS = frozenset(_EXPRESSION_ARITY)
_EXPRESSION_NODES = (
    ast.Expression, ast.BoolOp, ast.And, ast.Or, ast.UnaryOp, ast.Not, ast.USub,
    ast.UAdd, ast.BinOp, ast.Add, ast.Sub, ast.Mult, ast.Div, ast.Mod, ast.Pow,
    ast.Compare, ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.Name,
    ast.Load, ast.Call, ast.Constant,
)


def expression_features(expression: str) -> set[str]:
    """Validate the side-effect-free expression subset and return its variables."""
    try:
        tree = ast.parse(expression, mode="eval")
    except SyntaxError as exc:
        raise ValueError(f"invalid strategy expression: {exc.msg}") from exc
    for node in ast.walk(tree):
        if not isinstance(node, _EXPRESSION_NODES):
            raise ValueError(f"unsupported expression syntax: {type(node).__name__}")
        if isinstance(node, ast.Call):
            if not isinstance(node.func, ast.Name) or node.func.id not in _EXPRESSION_FUNCTIONS:
                raise ValueError("strategy expression calls an unsupported function")
            if node.keywords:
                raise ValueError("strategy expression functions do not accept keyword arguments")
            low, high = _EXPRESSION_ARITY[node.func.id]
            if not low <= len(node.args) <= high:
                raise ValueError(
                    f"{node.func.id} expects {low}..{high} positional arguments"
                )
            if node.func.id in {"diff", "lag", "mean", "std", "zscore"}:
                window = node.args[1]
                if (
                    not isinstance(window, ast.Constant)
                    or isinstance(window.value, bool)
                    or not isinstance(window.value, int)
                    or window.value <= 0
                ):
                    raise ValueError(
                        f"{node.func.id} window must be a positive integer number of bars"
                    )
        if isinstance(node, ast.Constant):
            if not isinstance(node.value, (int, float, bool)):
                raise ValueError("strategy expressions only support numeric and boolean constants")
            if isinstance(node.value, float) and not math.isfinite(node.value):
                raise ValueError("strategy expression constants must be finite")
    if not isinstance(tree.body, (ast.Compare, ast.BoolOp)):
        raise ValueError("strategy condition must contain a comparison or boolean expression")
    return {
        node.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Name) and node.id not in _EXPRESSION_FUNCTIONS
    }


class EntryRule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    side: Literal["long", "short", "long_short"]
    condition: str = Field(min_length=1, max_length=2000)

    @field_validator("condition")
    @classmethod
    def _safe_condition(cls, value: str) -> str:
        expression_features(value)
        return value


class ExitRule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    condition: str = Field(min_length=1, max_length=2000)
    max_holding_bars: int = Field(gt=0, le=1_000_000)

    @field_validator("condition")
    @classmethod
    def _safe_condition(cls, value: str) -> str:
        expression_features(value)
        return value


class PositionSizing(BaseModel):
    """Risk-budget sizing with explicit cap; fractions are of account equity."""

    model_config = ConfigDict(extra="forbid")

    risk_budget_fraction: float = Field(gt=0, le=1)
    max_notional_leverage: float = Field(gt=0, le=100)


class RiskControls(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_strategy_drawdown_fraction: float = Field(gt=0, le=1)
    max_daily_loss_fraction: float = Field(gt=0, le=1)
    stop_condition: str = Field(min_length=1, max_length=2000)

    @field_validator("stop_condition")
    @classmethod
    def _safe_condition(cls, value: str) -> str:
        expression_features(value)
        return value


class StrategyAssumption(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str = Field(min_length=1, max_length=80, pattern=r"^[a-z][a-z0-9_]*$")
    statement: str = Field(min_length=1, max_length=1000)
    validation_method: str = Field(min_length=1, max_length=1000)


class InvalidationRule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    condition: str = Field(min_length=1, max_length=2000)
    action: Literal["suspend", "invalidate"]
    reason: str = Field(min_length=1, max_length=1000)

    @field_validator("condition")
    @classmethod
    def _safe_condition(cls, value: str) -> str:
        expression_features(value)
        return value


class ExecutionRules(BaseModel):
    """When conditions become actionable and what constitutes an eligible fill."""

    model_config = ConfigDict(extra="forbid")

    decision_clock: Literal["bar_close"]
    order_type: Literal["market", "limit"]
    fill_policy: Literal["next_bar_open", "next_quote", "limit_touch"]
    max_decision_latency_ms: int = Field(ge=0, le=86_400_000)


class StrategyContract(BaseModel):
    """Complete Layer 2 execution contract; unspecified policy is invalid."""

    model_config = ConfigDict(extra="forbid")

    contract_version: Literal["strategy/v1"] = "strategy/v1"
    execution: ExecutionRules
    entry: EntryRule
    exit: ExitRule
    sizing: PositionSizing
    risk: RiskControls
    assumptions: list[StrategyAssumption] = Field(min_length=1, max_length=50)
    invalidation_conditions: list[InvalidationRule] = Field(min_length=1, max_length=50)

    @field_validator("assumptions")
    @classmethod
    def _unique_assumptions(cls, value: list[StrategyAssumption]) -> list[StrategyAssumption]:
        keys = [item.key.casefold() for item in value]
        if len(set(keys)) != len(keys):
            raise ValueError("assumption keys must be unique")
        return value


class RuleSpec(BaseModel):
    """The machine-readable YAML contract handed to Layer 2.

    Layer 1 has no notion of a good return.  `model_config.extra='forbid'`
    plus the validator below make an expected_return field unrepresentable.
    """

    model_config = ConfigDict(extra="forbid")

    hypothesis_id: str
    name: str
    source: str
    market: MarketBlock
    features: list[str] = Field(min_length=1)
    hypothesis: HypothesisBlock
    strategy: StrategyContract
    expected_mechanism: str
    status: str = "proposed"

    @field_validator("name")
    @classmethod
    def _identifier(cls, v: str) -> str:
        cleaned = "".join(ch if ch.isalnum() else "_" for ch in v).strip("_")
        if not cleaned:
            raise ValueError("name must contain at least one alphanumeric character")
        return cleaned

    @model_validator(mode="after")
    def _strategy_features_are_declared(self) -> RuleSpec:
        declared = set(self.features)
        conditions = [
            self.strategy.entry.condition,
            self.strategy.exit.condition,
            self.strategy.risk.stop_condition,
            *(rule.condition for rule in self.strategy.invalidation_conditions),
        ]
        referenced = set().union(*(expression_features(item) for item in conditions))
        missing = referenced - declared
        if missing:
            raise ValueError(
                "strategy expressions reference undeclared features: " + ", ".join(sorted(missing))
            )
        return self

    def spec_sha256(self) -> str:
        """Content hash used for versioning and research_id derivation."""
        canonical = self.model_dump(mode="json", exclude={"status"})
        import json

        return hashlib.sha256(
            json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()

    def to_yaml(self) -> str:
        import yaml

        return yaml.safe_dump(
            self.model_dump(mode="json"), sort_keys=False, width=100
        )


class RuleSpecRecord(RuleSpec):
    version_id: int
    model_used: str
    prompt_version: str
    creation_timestamp: datetime


# ---------------------------------------------------------------------
# Critic
# ---------------------------------------------------------------------

CritiqueDimension = Literal[
    "mechanism_plausible",
    "measurable",
    "falsifiable",
    "distinct",
    "no_hidden_discretion",
    "no_future_leakage",
    "no_prior_failure_collision",
]

VERDICT = Literal["PASS", "FAIL"]
FailureType = Literal[
    "implausible_mechanism",
    "not_measurable",
    "not_falsifiable",
    "not_distinct",
    "hidden_discretion",
    "future_information_leak",
    "prior_failure_precedent",
    "unformalizable",
    "malformed_llm_output",
]


class Critique(BaseModel):
    """The Research Critic's hostile verdict.

    A FAIL must name the dimension and a failure_type.  The critic cannot
    express a vague rejection.
    """

    model_config = ConfigDict(extra="forbid")

    hypothesis_id: str
    verdict: VERDICT
    scores: dict[str, int] = Field(
        description="Per-dimension score 0-2: 0=fail, 1=weak, 2=sound."
    )
    failure_type: FailureType | None = None
    reason: str = Field(min_length=1)
    suggestions: list[str] = Field(default_factory=list)
    critic_model: str
    prompt_version: str

    @model_validator(mode="after")
    def _coherent(self) -> "Critique":
        if self.verdict == "FAIL" and not self.failure_type:
            raise ValueError("FAIL verdict requires a failure_type")
        if self.verdict == "PASS" and self.failure_type:
            raise ValueError("PASS verdict must not carry a failure_type")
        if any(v not in (0, 1, 2) for v in self.scores.values()):
            raise ValueError("scores must be 0, 1 or 2")
        return self


# ---------------------------------------------------------------------
# Queue / provenance
# ---------------------------------------------------------------------


class ExperimentJob(BaseModel):
    """A row in the Layer 2 queue, as returned by GET /experiments/queue."""

    model_config = ConfigDict(extra="allow")

    experiment_id: str
    research_id: str
    hypothesis_id: str
    version_id: int
    feature_set: list[str]
    rule_version: str
    data_version: str
    parameter_space: dict[str, Any] = Field(default_factory=dict)
    status: str
    queued_at: datetime
    # Provenance, joined in for Layer 2 so it needs no second call.
    hypothesis_statement: str | None = None
    expected_mechanism: str | None = None
    rule_spec: dict[str, Any] | None = None
    source_ids: list[str] = Field(default_factory=list)
    model_used: str | None = None
    prompt_version: str | None = None
    creation_timestamp: datetime | None = None


class FailureRecord(BaseModel):
    model_config = ConfigDict(extra="allow")

    failure_id: int
    hypothesis_id: str
    reason: str
    failure_type: str
    stage: str
    reported_by: str
    created_at: datetime