"""Timestamp normalization and deterministic historical data-quality assessment.

Outliers are flagged, never silently removed or adjusted. Corporate actions,
revisions, and universe membership remain explicit bitemporal records rather
than implicit transformations. Provider integrations are deliberately separate.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import math
import statistics
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

__all__ = [
    "BarObservation",
    "CorporateActionIn",
    "DataQualityInputError",
    "QualityPolicy",
    "QualityReport",
    "assess_quality",
    "normalize_timestamp",
]


class DataQualityInputError(ValueError):
    """Input cannot be meaningfully normalized or assessed."""


def normalize_timestamp(value: str | datetime) -> datetime:
    """Normalize ISO-8601 timestamps to UTC without guessing a missing zone."""
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.strip())
        except ValueError as exc:
            raise DataQualityInputError(f"invalid ISO-8601 timestamp: {value!r}") from exc
    elif isinstance(value, datetime):
        parsed = value
    else:
        raise DataQualityInputError("timestamp must be an ISO-8601 string or datetime")
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise DataQualityInputError("timestamp must include an explicit timezone offset")
    return parsed.astimezone(UTC)


class BarObservation(BaseModel):
    """One immutable revision of one market observation.

    `event_time` describes the market interval/event. `known_at` is when this
    exact version first became available to the consumer. A correction keeps
    the same event_time and uses a later known_at; it never overwrites history.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    instrument: str = Field(min_length=1, max_length=128)
    timeframe_seconds: int = Field(ge=1, le=31_536_000)
    event_time: datetime
    known_at: datetime
    source_revision: str = Field(min_length=1, max_length=256)
    source_sequence: int | None = Field(
        default=None, strict=True, ge=0, le=9_223_372_036_854_775_807
    )
    open: Decimal = Field(gt=0)
    high: Decimal = Field(gt=0)
    low: Decimal = Field(gt=0)
    close: Decimal = Field(gt=0)
    volume: Decimal = Field(ge=0)

    @field_validator("instrument", "source_revision")
    @classmethod
    def _strip_nonempty(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("instrument and source_revision must be non-empty")
        return value

    @field_validator("event_time", "known_at", mode="before")
    @classmethod
    def _normalize_time(cls, value: str | datetime) -> datetime:
        return normalize_timestamp(value)

    @field_validator("open", "high", "low", "close", "volume")
    @classmethod
    def _finite_decimal(cls, value: Decimal) -> Decimal:
        if not value.is_finite():
            raise ValueError("OHLCV values must be finite")
        return value

    @model_validator(mode="after")
    def _valid_ohlc_and_time(self) -> BarObservation:
        if self.known_at < self.event_time:
            raise ValueError("known_at cannot precede event_time for a market bar")
        if self.high < max(self.open, self.close, self.low):
            raise ValueError("high is below another OHLC value")
        if self.low > min(self.open, self.close, self.high):
            raise ValueError("low is above another OHLC value")
        return self


class CorporateActionIn(BaseModel):
    """A raw, point-in-time corporate-action fact; never auto-adjusted here."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    action_id: str = Field(min_length=1, max_length=256)
    instrument: str = Field(min_length=1, max_length=128)
    action_type: Literal[
        "split", "dividend", "symbol_change", "listing", "delisting", "merger", "other"
    ]
    effective_at: datetime
    known_at: datetime
    source_revision: str = Field(min_length=1, max_length=256)
    split_ratio: Decimal | None = Field(default=None, gt=0)
    cash_amount: Decimal | None = None
    currency: str | None = Field(default=None, max_length=16)
    successor_instrument: str | None = Field(default=None, max_length=128)

    @field_validator("action_id", "instrument", "source_revision")
    @classmethod
    def _strip_required_action_text(cls, value: str) -> str:
        clean = value.strip()
        if not clean:
            raise ValueError("action identifiers, instruments and revisions must be non-empty")
        return clean

    @field_validator("currency", "successor_instrument")
    @classmethod
    def _strip_optional_action_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        clean = value.strip()
        return clean or None

    @field_validator("effective_at", "known_at", mode="before")
    @classmethod
    def _normalize_action_time(cls, value: str | datetime) -> datetime:
        return normalize_timestamp(value)

    @model_validator(mode="after")
    def _action_fields(self) -> CorporateActionIn:
        if self.action_type == "split" and self.split_ratio is None:
            raise ValueError("split actions require split_ratio")
        if self.action_type in {"symbol_change", "merger"} and not self.successor_instrument:
            raise ValueError(f"{self.action_type} actions require successor_instrument")
        if self.split_ratio is not None and not self.split_ratio.is_finite():
            raise ValueError("split_ratio must be finite")
        if self.cash_amount is not None and not self.cash_amount.is_finite():
            raise ValueError("cash_amount must be finite")
        return self


class UniverseMembershipIn(BaseModel):
    """One valid-time membership fact, including corrections via later known_at."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    universe_id: str = Field(min_length=1, max_length=256)
    instrument: str = Field(min_length=1, max_length=128)
    valid_from: datetime
    valid_to: datetime | None = None
    known_at: datetime
    member: bool
    source_revision: str = Field(min_length=1, max_length=256)

    @field_validator("universe_id", "instrument", "source_revision")
    @classmethod
    def _clean_membership_text(cls, value: str) -> str:
        clean = value.strip()
        if not clean:
            raise ValueError("membership identifiers and source_revision must be non-empty")
        return clean

    @field_validator("valid_from", "valid_to", "known_at", mode="before")
    @classmethod
    def _normalize_membership_time(cls, value: str | datetime | None) -> datetime | None:
        return normalize_timestamp(value) if value is not None else None

    @model_validator(mode="after")
    def _valid_membership_interval(self) -> UniverseMembershipIn:
        if self.valid_to is not None and self.valid_to <= self.valid_from:
            raise ValueError("valid_to must be later than valid_from")
        return self


class QualityPolicy(BaseModel):
    """Explicit acceptability thresholds; defaults are intentionally omitted."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    max_missing_fraction: float = Field(ge=0, le=1)
    max_outlier_fraction: float = Field(ge=0, le=1)
    outlier_modified_z_threshold: float = Field(gt=0, le=100)
    max_data_latency_seconds: int | None = Field(default=None, ge=0)
    max_duplicate_bars: int = Field(default=0, ge=0)
    max_out_of_order_bars: int = Field(default=0, ge=0)
    corporate_action_handling: Literal["fail_if_unadjusted", "keep_raw_with_context"]

    def sha256(self) -> str:
        payload = json.dumps(self.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(payload.encode()).hexdigest()


class QualityReport(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    status: Literal["pass", "warn", "fail"]
    observations_seen: int
    expected_observations: int
    missing_bars: int
    duplicate_bars: int
    outlier_bars: int
    out_of_order_bars: int
    stale_bars: int
    out_of_range_bars: int
    corporate_action_events: int
    corporate_action_affected_bars: int
    missing_fraction: float
    outlier_fraction: float
    outlier_keys: list[str]
    duplicate_keys: list[str]
    policy_sha256: str
    report_sha256: str


def _modified_z_scores(values: list[float]) -> list[float]:
    if len(values) < 3:
        return [0.0] * len(values)
    center = statistics.median(values)
    mad = statistics.median(abs(value - center) for value in values)
    if mad == 0:
        return [0.0 if value == center else math.inf for value in values]
    return [0.6744897501960817 * abs(value - center) / mad for value in values]


def assess_quality(
    observations: list[BarObservation],
    *,
    range_start: datetime,
    range_end: datetime,
    timeframe_seconds: int,
    expected_instruments: list[str] | None = None,
    expected_by_time: dict[datetime, list[str]] | None = None,
    policy: QualityPolicy,
    corporate_actions: list[CorporateActionIn] | None = None,
    adjustment_basis: Literal[
        "raw", "split_adjusted", "total_return_adjusted", "unknown"
    ] = "unknown",
) -> QualityReport:
    """Assess coverage, duplicates, order, latency and robust return outliers.

    `range_end` is exclusive. Expected bar timestamps are anchored at
    `range_start`; the caller must request a range aligned to the timeframe.
    No rows are dropped or altered by this function.
    """
    start = normalize_timestamp(range_start)
    end = normalize_timestamp(range_end)
    if end <= start:
        raise DataQualityInputError("range_end must be later than range_start")
    if (
        isinstance(timeframe_seconds, bool)
        or not isinstance(timeframe_seconds, int)
        or timeframe_seconds <= 0
    ):
        raise DataQualityInputError("timeframe_seconds must be a positive integer")
    duration = (end - start).total_seconds()
    if duration % timeframe_seconds:
        raise DataQualityInputError("requested range must be aligned to timeframe_seconds")
    expected_times = [
        start + timedelta(seconds=index * timeframe_seconds)
        for index in range(int(duration // timeframe_seconds))
    ]
    if expected_by_time is not None:
        normalized_membership = {
            normalize_timestamp(timestamp): [item.strip() for item in members]
            for timestamp, members in expected_by_time.items()
        }
        if set(normalized_membership) != set(expected_times):
            raise DataQualityInputError(
                "point-in-time universe membership must resolve for every requested bar timestamp"
            )
        expected_keys = {
            (instrument, timeframe_seconds, timestamp)
            for timestamp, members in normalized_membership.items()
            for instrument in members
        }
        instruments = sorted({instrument for instrument, _, _ in expected_keys})
        if not expected_keys:
            raise DataQualityInputError(
                "point-in-time universe membership is empty in the requested range"
            )
    else:
        instruments = [item.strip() for item in (expected_instruments or [])]
        if not instruments or any(not item for item in instruments):
            raise DataQualityInputError("expected_instruments must name at least one instrument")
        if len({item.casefold() for item in instruments}) != len(instruments):
            raise DataQualityInputError("expected_instruments must be unique, ignoring case")
        expected_keys = {
            (instrument, timeframe_seconds, timestamp)
            for instrument in instruments
            for timestamp in expected_times
        }

    seen_records: set[tuple[str, int, datetime, datetime]] = set()
    seen_bars: dict[tuple[str, int, datetime], BarObservation] = {}
    duplicate_keys: list[str] = []
    ordered_by_instrument: dict[str, list[BarObservation]] = {}
    chronology_keys: set[tuple[str, int, datetime, datetime]] = set()
    for observation in observations:
        identity = (
            observation.instrument,
            observation.timeframe_seconds,
            observation.event_time,
            observation.known_at,
        )
        if identity not in chronology_keys:
            ordered_by_instrument.setdefault(observation.instrument, []).append(observation)
            chronology_keys.add(identity)
    out_of_order = 0
    for items in ordered_by_instrument.values():
        if items and all(item.source_sequence is not None for item in items):
            items = sorted(items, key=lambda item: item.source_sequence)
        out_of_order += sum(
            current.event_time < previous.event_time
            for previous, current in itertools.pairwise(items)
        )
    stale = 0
    out_of_range = 0
    for observation in observations:
        record_key = (
            observation.instrument,
            observation.timeframe_seconds,
            observation.event_time,
            observation.known_at,
        )
        bar_key = record_key[:3]
        if record_key in seen_records:
            duplicate_keys.append(f"{observation.instrument}@{observation.event_time.isoformat()}")
            continue
        seen_records.add(record_key)
        if bar_key not in expected_keys:
            out_of_range += 1
        previous = seen_bars.get(bar_key)
        # A later known_at is a legitimate correction, not a duplicate. The
        # snapshot caller is expected to supply the selected point-in-time row.
        if previous is None or observation.known_at > previous.known_at:
            seen_bars[bar_key] = observation
        if (
            policy.max_data_latency_seconds is not None
            and (observation.known_at - observation.event_time).total_seconds()
            > policy.max_data_latency_seconds
        ):
            stale += 1

    actual_keys = {key for key in seen_bars if key in expected_keys}
    missing = len(expected_keys - actual_keys)
    missing_fraction = missing / len(expected_keys) if expected_keys else 0.0

    outlier_keys: list[str] = []
    by_instrument: dict[str, list[BarObservation]] = {}
    for observation in seen_bars.values():
        if (
            observation.instrument in instruments
            and observation.timeframe_seconds == timeframe_seconds
        ):
            by_instrument.setdefault(observation.instrument, []).append(observation)
    for instrument, items in by_instrument.items():
        items.sort(key=lambda item: item.event_time)
        returns: list[float] = []
        return_bars: list[BarObservation] = []
        for previous, current in itertools.pairwise(items):
            if (
                current.event_time - previous.event_time == timedelta(seconds=timeframe_seconds)
                and previous.close > 0
                and current.close > 0
            ):
                returns.append(float(current.close.ln() - previous.close.ln()))
                return_bars.append(current)
        scores = _modified_z_scores(returns)
        outlier_keys.extend(
            f"{instrument}@{bar.event_time.isoformat()}"
            for bar, score in zip(return_bars, scores)
            if score > policy.outlier_modified_z_threshold
        )

    outliers = len(outlier_keys)
    outlier_fraction = outliers / len(expected_keys) if expected_keys else 0.0
    relevant_actions = [
        action for action in (corporate_actions or []) if start <= action.effective_at < end
    ]
    covered_action_types = {
        "split": {"split"},
        "total_return_adjusted": {"split", "dividend"},
        "raw": set(),
        "unknown": set(),
    }[adjustment_basis]
    unhandled_actions = [
        action for action in relevant_actions if action.action_type not in covered_action_types
    ]
    action_affected_bars = sum(
        1
        for observation in seen_bars.values()
        if any(
            action.instrument == observation.instrument
            and observation.event_time < action.effective_at
            for action in unhandled_actions
        )
    )
    fail = (
        len(duplicate_keys) > policy.max_duplicate_bars
        or out_of_order > policy.max_out_of_order_bars
        or stale > 0
        or out_of_range > 0
        or missing_fraction > policy.max_missing_fraction
        or outlier_fraction > policy.max_outlier_fraction
        or (action_affected_bars > 0 and policy.corporate_action_handling == "fail_if_unadjusted")
    )
    warn = bool(
        outliers or missing or stale or out_of_order or out_of_range or action_affected_bars
    )
    status: Literal["pass", "warn", "fail"] = "fail" if fail else ("warn" if warn else "pass")
    details = {
        "status": status,
        "observations_seen": len(observations),
        "expected_observations": len(expected_keys),
        "missing_bars": missing,
        "duplicate_bars": len(duplicate_keys),
        "outlier_bars": outliers,
        "out_of_order_bars": out_of_order,
        "stale_bars": stale,
        "out_of_range_bars": out_of_range,
        "corporate_action_events": len(relevant_actions),
        "corporate_action_affected_bars": action_affected_bars,
        "missing_fraction": missing_fraction,
        "outlier_fraction": outlier_fraction,
        "outlier_keys": sorted(outlier_keys),
        "duplicate_keys": sorted(duplicate_keys),
        "policy_sha256": policy.sha256(),
    }
    report_hash = hashlib.sha256(
        json.dumps(details, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    return QualityReport(**details, report_sha256=report_hash)
