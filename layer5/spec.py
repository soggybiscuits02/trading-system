"""Immutable Layer 5 run requests and explicit market/cost assumptions."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from layer3.quality import normalize_timestamp
from layer3.store import SnapshotResult
from layer4.engine import FeatureArtifact

__all__ = ["BacktestRequest", "MarketRules", "PortfolioConfig", "StrategyDecision"]

_SHA256 = r"^[0-9a-f]{64}$"


def _clean_rates(
    value: dict[str, Decimal], *, minimum: Decimal, maximum: Decimal, name: str
) -> dict[str, Decimal]:
    cleaned: dict[str, Decimal] = {}
    for instrument, rate in value.items():
        key = instrument.strip()
        if not key or not rate.is_finite() or not minimum <= rate <= maximum:
            raise ValueError(
                f"{name} rates require an instrument and finite annual rate in [{minimum}, {maximum}]"
            )
        if key in cleaned:
            raise ValueError(f"duplicate {name} rate instrument after normalization")
        cleaned[key] = rate
    return cleaned


class MarketRules(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    quote_currency: str = Field(min_length=1, max_length=16)
    tick_size: Decimal = Field(gt=0)
    lot_size: Decimal = Field(gt=0)

    @field_validator("tick_size", "lot_size")
    @classmethod
    def _finite_steps(cls, value: Decimal) -> Decimal:
        if not value.is_finite():
            raise ValueError("tick_size and lot_size must be finite")
        return value

    @field_validator("quote_currency")
    @classmethod
    def _clean_currency(cls, value: str) -> str:
        value = value.strip().upper()
        if not value:
            raise ValueError("quote_currency must be non-empty")
        return value


class PortfolioConfig(BaseModel):
    """All costs are explicit; rates use decimal fractions, not percentages."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    initial_cash: Decimal = Field(gt=0)
    fee_bps: Decimal = Field(ge=0, le=5_000)
    half_spread_bps: Decimal = Field(ge=0, le=5_000)
    slippage_bps: Decimal = Field(ge=0, le=5_000)
    latency_seconds: int = Field(ge=0, le=31_536_000)
    max_order_age_seconds: int = Field(ge=1, le=31_536_000)
    max_participation: Decimal = Field(gt=0, le=1)
    max_gross_leverage: Decimal = Field(gt=0, le=100)
    # Positive means long positions pay and short positions receive funding.
    funding_rate_annual: dict[str, Decimal] = Field(default_factory=dict)
    borrow_rate_annual: dict[str, Decimal] = Field(default_factory=dict)
    benchmark_instrument: str | None = Field(default=None, min_length=1, max_length=128)
    allow_short: bool = False

    @field_validator(
        "initial_cash",
        "fee_bps",
        "half_spread_bps",
        "slippage_bps",
        "max_participation",
        "max_gross_leverage",
    )
    @classmethod
    def _finite_cost_parameters(cls, value: Decimal) -> Decimal:
        if not value.is_finite():
            raise ValueError("portfolio parameters must be finite Decimal values")
        return value

    @field_validator("benchmark_instrument")
    @classmethod
    def _clean_benchmark(cls, value: str | None) -> str | None:
        return value.strip() if value is not None and value.strip() else None

    @field_validator("funding_rate_annual")
    @classmethod
    def _finite_funding(cls, value: dict[str, Decimal]) -> dict[str, Decimal]:
        return _clean_rates(value, minimum=Decimal(-5), maximum=Decimal(5), name="funding")

    @field_validator("borrow_rate_annual")
    @classmethod
    def _finite_borrow(cls, value: dict[str, Decimal]) -> dict[str, Decimal]:
        return _clean_rates(value, minimum=Decimal(0), maximum=Decimal(5), name="borrow")

    @model_validator(mode="after")
    def _valid_cost_model(self) -> PortfolioConfig:
        adverse_bps = self.half_spread_bps + self.slippage_bps
        if adverse_bps >= Decimal(10000):
            raise ValueError("half-spread plus slippage must be below 10,000 bps")
        return self


class StrategyDecision(BaseModel):
    """A precomputed target-weight decision, never arbitrary strategy code.

    `source_event_time` and `source_decision_time` identify the L4 row used.
    `submitted_at` may be later for delayed-signal stress scenarios, but cannot
    precede the information-availability clock.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    instrument: str = Field(min_length=1, max_length=128)
    source_event_time: datetime
    source_decision_time: datetime
    submitted_at: datetime
    target_weight: Decimal = Field(ge=-100, le=100)
    feature_artifact_sha256: str = Field(pattern=_SHA256)
    feature_ids: tuple[str, ...] = Field(min_length=1, max_length=64)

    @field_validator("instrument")
    @classmethod
    def _clean_instrument(cls, value: str) -> str:
        clean = value.strip()
        if not clean:
            raise ValueError("instrument must be non-empty")
        return clean

    @field_validator("target_weight")
    @classmethod
    def _finite_weight(cls, value: Decimal) -> Decimal:
        if not value.is_finite():
            raise ValueError("target_weight must be finite")
        return value

    @field_validator("source_event_time", "source_decision_time", "submitted_at", mode="before")
    @classmethod
    def _utc_time(cls, value: str | datetime) -> datetime:
        return normalize_timestamp(value)

    @field_validator("feature_ids")
    @classmethod
    def _unique_features(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if len(set(value)) != len(value) or any(not item.strip() for item in value):
            raise ValueError("feature_ids must be unique non-empty identifiers")
        return tuple(item.strip() for item in value)

    @model_validator(mode="after")
    def _causal_submission(self) -> StrategyDecision:
        if self.source_decision_time < self.source_event_time:
            raise ValueError("source decision cannot precede its source event")
        if self.submitted_at < self.source_decision_time:
            raise ValueError("submitted_at cannot precede source information availability")
        return self


class BacktestRequest(BaseModel):
    """Pinned inputs for a deterministic single-quote-currency simulation."""

    model_config = ConfigDict(extra="forbid", frozen=True, arbitrary_types_allowed=True)

    snapshot: SnapshotResult
    features: FeatureArtifact
    decisions: tuple[StrategyDecision, ...] = Field(min_length=1, max_length=100_000)
    config: PortfolioConfig
    market_rules: dict[str, MarketRules]
    excluded_bar_keys: tuple[tuple[str, datetime], ...] = ()
    run_label: str = Field(default="research", min_length=1, max_length=128)

    @field_validator("excluded_bar_keys", mode="before")
    @classmethod
    def _normalize_exclusions(cls, value):
        return tuple(
            (str(instrument), normalize_timestamp(event_time)) for instrument, event_time in value
        )

    @field_validator("market_rules")
    @classmethod
    def _clean_rules(cls, value: dict[str, MarketRules]) -> dict[str, MarketRules]:
        cleaned = {key.strip(): rule for key, rule in value.items()}
        if len(cleaned) != len(value) or any(not key for key in cleaned):
            raise ValueError("market rule instrument keys must be unique and non-empty")
        return cleaned

    @model_validator(mode="after")
    def _consistent_references(self) -> BacktestRequest:
        if self.features.snapshot_id != self.snapshot.snapshot_id:
            raise ValueError("feature artifact and L3 snapshot IDs do not match")
        if self.features.snapshot_sha256 != self.snapshot.content_sha256:
            raise ValueError("feature artifact and L3 snapshot hashes do not match")
        if self.features.content_sha256 == "":
            raise ValueError("feature artifact hash must be present")
        if (
            self.config.benchmark_instrument is not None
            and self.config.benchmark_instrument not in self.market_rules
        ):
            raise ValueError("benchmark instrument is missing market rules")
        return self
