"""Strict declarative feature contracts and deterministic dependency ordering."""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

__all__ = ["FeatureDefinition", "FeaturePlan", "FeatureSpecError"]


class FeatureSpecError(ValueError):
    """A feature definition is ambiguous, unsupported, or not a valid DAG."""


Operation = Literal[
    "field",
    "log_return",
    "lag",
    "difference",
    "rolling_mean",
    "rolling_std",
    "rolling_zscore",
]
BarField = Literal["open", "high", "low", "close", "volume"]


class FeatureDefinition(BaseModel):
    """One named, versioned transform with explicit units and warm-up semantics.

    The operator allow-list is intentionally small. Feature plans cannot embed
    Python, arbitrary expressions, network calls, or dynamically imported code.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    feature_id: str = Field(pattern=r"^[a-z][a-z0-9_.-]{0,63}$")
    operation: Operation
    units: str = Field(min_length=1, max_length=64)
    description: str = Field(min_length=1, max_length=512)
    field: BarField | None = None
    input_feature: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_.-]{0,63}$")
    periods: int | None = Field(default=None, ge=1, le=100_000)
    window: int | None = Field(default=None, ge=1, le=100_000)
    min_periods: int | None = Field(default=None, ge=1, le=100_000)
    ddof: int | None = Field(default=None, ge=0, le=100_000)

    @field_validator("units", "description")
    @classmethod
    def _trim_text(cls, value: str) -> str:
        clean = value.strip()
        if not clean:
            raise ValueError("units and description must be non-empty")
        return clean

    @model_validator(mode="after")
    def _operator_contract_is_exact(self) -> FeatureDefinition:
        required: dict[str, set[str]] = {
            "field": {"field"},
            "log_return": {"input_feature", "periods"},
            "lag": {"input_feature", "periods"},
            "difference": {"input_feature", "periods"},
            "rolling_mean": {"input_feature", "window", "min_periods"},
            "rolling_std": {"input_feature", "window", "min_periods", "ddof"},
            "rolling_zscore": {"input_feature", "window", "min_periods", "ddof"},
        }
        supplied = {
            name
            for name in ("field", "input_feature", "periods", "window", "min_periods", "ddof")
            if getattr(self, name) is not None
        }
        if supplied != required[self.operation]:
            missing = sorted(required[self.operation] - supplied)
            extra = sorted(supplied - required[self.operation])
            raise ValueError(
                f"{self.operation} parameters mismatch; missing={missing}, extra={extra}"
            )
        if (
            self.window is not None
            and self.min_periods is not None
            and self.min_periods > self.window
        ):
            raise ValueError("min_periods cannot exceed window")
        if self.ddof is not None and self.min_periods is not None and self.ddof >= self.min_periods:
            raise ValueError("ddof must be less than min_periods for rolling dispersion features")
        return self


class FeaturePlan(BaseModel):
    """Immutable causal feature DAG for one fixed bar timeframe."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    timeframe_seconds: int = Field(ge=1, le=31_536_000)
    definitions: tuple[FeatureDefinition, ...] = Field(min_length=1, max_length=64)

    @model_validator(mode="after")
    def _definitions_form_a_closed_dag(self) -> FeaturePlan:
        ids = [definition.feature_id for definition in self.definitions]
        if len(set(ids)) != len(ids):
            raise ValueError("feature_id values must be unique within a plan")
        known = set(ids)
        unknown = sorted(
            {
                definition.input_feature
                for definition in self.definitions
                if definition.input_feature is not None and definition.input_feature not in known
            }
        )
        if unknown:
            raise ValueError("unknown input features: " + ", ".join(unknown))
        self.topological_order()
        return self

    def topological_order(self) -> tuple[FeatureDefinition, ...]:
        """Return a stable dependency-first order or fail on a cycle."""
        by_id = {definition.feature_id: definition for definition in self.definitions}
        dependencies: dict[str, set[str]] = defaultdict(set)
        dependents: dict[str, set[str]] = defaultdict(set)
        for definition in self.definitions:
            if definition.input_feature is not None:
                dependencies[definition.feature_id].add(definition.input_feature)
                dependents[definition.input_feature].add(definition.feature_id)
        ready = sorted(feature_id for feature_id in by_id if not dependencies[feature_id])
        ordered: list[FeatureDefinition] = []
        while ready:
            feature_id = ready.pop(0)
            ordered.append(by_id[feature_id])
            for dependent in sorted(dependents[feature_id]):
                dependencies[dependent].discard(feature_id)
                if (
                    not dependencies[dependent]
                    and dependent not in {item.feature_id for item in ordered}
                    and dependent not in ready
                ):
                    ready.append(dependent)
            ready.sort()
        if len(ordered) != len(by_id):
            cycle_nodes = sorted(feature_id for feature_id in by_id if dependencies[feature_id])
            raise ValueError("feature dependency cycle: " + " -> ".join(cycle_nodes))
        return tuple(ordered)

    def lookback_bars(self, feature_id: str) -> int:
        """Maximum raw-bar history required for a fully warmed feature value.

        A field consumes one bar; lag/return/difference extend the source span
        by their offset; rolling operators extend it by window minus one.
        """
        by_id = {definition.feature_id: definition for definition in self.definitions}
        if feature_id not in by_id:
            raise KeyError(feature_id)

        def span(item: FeatureDefinition) -> int:
            if item.operation == "field":
                return 1
            assert item.input_feature is not None
            inherited = span(by_id[item.input_feature])
            if item.operation in {"lag", "difference", "log_return"}:
                assert item.periods is not None
                return inherited + item.periods
            assert item.window is not None
            return inherited + item.window - 1

        return span(by_id[feature_id])

    def warmup_bars(self, feature_id: str) -> int:
        """Number of preceding bars before the full declared lookback is present."""
        return self.lookback_bars(feature_id) - 1

    def sha256(self) -> str:
        """Hash canonical semantics, independent of input definition ordering."""
        payload = {
            "engine_abi": "layer4-feature-abi-v1",
            "timeframe_seconds": self.timeframe_seconds,
            "definitions": [
                item.model_dump(mode="json")
                for item in sorted(self.definitions, key=lambda item: item.feature_id)
            ],
        }
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()
