"""Deterministic, decision-time-safe feature computation over immutable L3 snapshots."""

from __future__ import annotations

import hashlib
import itertools
import json
import math
import platform
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import MappingProxyType
from typing import Any

import numpy as np

from layer3.quality import BarObservation, DataQualityInputError, normalize_timestamp
from layer3.store import SnapshotResult

from .spec import FeatureDefinition, FeaturePlan

__all__ = [
    "ENGINE_VERSION",
    "FeatureArtifact",
    "FeatureColumn",
    "FeatureEngine",
    "FeatureEngineError",
    "FeatureRowKey",
]

ENGINE_VERSION = "layer4-causal-engine/1.0.0"
MAX_FEATURE_ROWS = 100_000
MAX_FEATURE_CELLS = 1_000_000
_EXPECTED_KNOWN_AT_POLICY = "latest revision known by min(as_of, per-bar decision time)"
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


class FeatureEngineError(ValueError):
    """Feature computation refused a snapshot or plan that cannot be trusted."""


@dataclass(frozen=True, slots=True)
class FeatureRowKey:
    instrument: str
    event_time: datetime
    decision_time: datetime


@dataclass(frozen=True, slots=True)
class FeatureColumn:
    """Compact immutable column; nulls are represented by a separate validity mask."""

    values: np.ndarray
    valid: np.ndarray
    available_at_ns: np.ndarray

    def __post_init__(self) -> None:
        values = _immutable_array(self.values, np.dtype("<f8"))
        valid = _immutable_array(self.valid, np.dtype("u1")).view(np.bool_)
        available = _immutable_array(self.available_at_ns, np.dtype("<i8"))
        if not (values.ndim == valid.ndim == available.ndim == 1):
            raise FeatureEngineError("feature columns must be one-dimensional")
        if not (len(values) == len(valid) == len(available)):
            raise FeatureEngineError("feature values, validity and availability lengths differ")
        if not np.isfinite(values[valid]).all():
            raise FeatureEngineError("valid feature values must be finite float64 numbers")
        if np.any(available[valid] < 0) or np.any(available[~valid] != -1):
            raise FeatureEngineError("availability timestamps must match the validity mask")
        object.__setattr__(self, "values", values)
        object.__setattr__(self, "valid", valid)
        object.__setattr__(self, "available_at_ns", available)


@dataclass(frozen=True, slots=True)
class FeatureArtifact:
    """Content-addressed output tied to the exact L3 snapshot and feature plan."""

    snapshot_id: str
    snapshot_sha256: str
    feature_plan_sha256: str
    engine_version: str
    runtime: Mapping[str, str]
    rows: tuple[FeatureRowKey, ...]
    definitions: tuple[FeatureDefinition, ...]
    timeframe_seconds: int
    columns: Mapping[str, FeatureColumn]
    content_sha256: str

    @property
    def row_count(self) -> int:
        return len(self.rows)

    @property
    def feature_ids(self) -> tuple[str, ...]:
        return tuple(self.columns)

    def value(self, feature_id: str, row_index: int) -> float | None:
        """Return a scalar view; warm-up/missing values remain explicit nulls."""
        column = self.columns[feature_id]
        return float(column.values[row_index]) if column.valid[row_index] else None

    def available_at(self, feature_id: str, row_index: int) -> datetime | None:
        """When this computed value is available at the decision clock."""
        column = self.columns[feature_id]
        if not column.valid[row_index]:
            return None
        return _from_epoch_ns(int(column.available_at_ns[row_index]))

    def manifest(self) -> dict[str, Any]:
        """Small serializable lineage record; numeric arrays are separately addressed."""
        return {
            "artifact_version": "l4-feature-artifact-v1",
            "artifact_sha256": self.content_sha256,
            "snapshot_id": self.snapshot_id,
            "snapshot_sha256": self.snapshot_sha256,
            "feature_plan_sha256": self.feature_plan_sha256,
            "engine_version": self.engine_version,
            "runtime": dict(self.runtime),
            "row_count": self.row_count,
            "timeframe_seconds": self.timeframe_seconds,
            "definitions": [item.model_dump(mode="json") for item in self.definitions],
            "lookback_bars": {
                item.feature_id: FeaturePlan(
                    timeframe_seconds=self.timeframe_seconds,
                    definitions=list(self.definitions),
                ).lookback_bars(item.feature_id)
                for item in self.definitions
            },
            "feature_ids": list(self.feature_ids),
        }


class FeatureEngine:
    """Compute only backward-looking, same-instrument bar features.

    This first engine deliberately excludes cross-sectional joins, forward
    fills, arbitrary expressions, labels, and future windows. Its only input is
    a verified immutable L3 snapshot, not a free-form dataframe or "latest"
    query. Every feature is evaluated independently within each instrument.
    """

    def compute(self, snapshot: SnapshotResult, plan: FeaturePlan) -> FeatureArtifact:
        if not isinstance(plan, FeaturePlan):
            raise FeatureEngineError("plan must be a validated FeaturePlan")
        if plan.timeframe_seconds != snapshot.manifest.get("timeframe_seconds"):
            raise FeatureEngineError("feature timeframe does not match the pinned snapshot")
        observations, time_convention = self._verify_snapshot(snapshot)
        if not observations:
            raise FeatureEngineError("cannot compute features from an empty snapshot")
        if len(observations) > MAX_FEATURE_ROWS:
            raise FeatureEngineError(f"snapshot exceeds the {MAX_FEATURE_ROWS}-row safety limit")
        if len(observations) * len(plan.definitions) > MAX_FEATURE_CELLS:
            raise FeatureEngineError(
                f"feature matrix exceeds the {MAX_FEATURE_CELLS}-cell safety limit"
            )

        groups: dict[str, list[BarObservation]] = {}
        for observation in observations:
            if observation.timeframe_seconds != plan.timeframe_seconds:
                raise FeatureEngineError("snapshot contains a bar with the wrong timeframe")
            decision_time = _decision_time(observation, time_convention)
            if observation.event_time > decision_time or observation.known_at > decision_time:
                raise FeatureEngineError(
                    f"future or late-known input at {observation.instrument}@{observation.event_time.isoformat()}"
                )
            groups.setdefault(observation.instrument, []).append(observation)

        row_keys: list[FeatureRowKey] = []
        group_columns: dict[str, list[tuple[np.ndarray, np.ndarray, np.ndarray]]] = {
            definition.feature_id: [] for definition in plan.topological_order()
        }
        for instrument in sorted(groups):
            bars = sorted(groups[instrument], key=lambda item: item.event_time)
            if any(a.event_time == b.event_time for a, b in itertools.pairwise(bars)):
                raise FeatureEngineError(f"duplicate bar identity for instrument {instrument!r}")
            decisions = [_decision_time(bar, time_convention) for bar in bars]
            row_keys.extend(
                FeatureRowKey(
                    instrument=instrument,
                    event_time=bar.event_time,
                    decision_time=decision,
                )
                for bar, decision in zip(bars, decisions, strict=True)
            )
            decision_ns = np.fromiter((_epoch_ns(value) for value in decisions), dtype="<i8")
            source_available_ns = np.fromiter(
                (_epoch_ns(bar.known_at) for bar in bars), dtype="<i8"
            )
            computed: dict[str, FeatureColumn] = {}
            for definition in plan.topological_order():
                values, valid, available = self._apply_definition(
                    definition,
                    bars,
                    decisions,
                    decision_ns,
                    source_available_ns,
                    computed,
                )
                computed[definition.feature_id] = FeatureColumn(values, valid, available)
            for feature_id, column in computed.items():
                group_columns[feature_id].append(
                    (column.values, column.valid, column.available_at_ns)
                )

        columns = {
            feature_id: FeatureColumn(
                np.concatenate([group[0] for group in parts]),
                np.concatenate([group[1] for group in parts]),
                np.concatenate([group[2] for group in parts]),
            )
            for feature_id, parts in group_columns.items()
        }
        runtime = MappingProxyType(
            {
                "python": platform.python_version(),
                "numpy": np.__version__,
                "platform": platform.platform(),
                "float": "IEEE-754 binary64",
            }
        )
        snapshot_sha256 = snapshot.content_sha256
        plan_sha256 = plan.sha256()
        artifact_hash = _artifact_hash(
            snapshot_id=snapshot.snapshot_id,
            snapshot_sha256=snapshot_sha256,
            plan_sha256=plan_sha256,
            runtime=runtime,
            rows=row_keys,
            definitions=tuple(sorted(plan.definitions, key=lambda item: item.feature_id)),
            timeframe_seconds=plan.timeframe_seconds,
            columns=columns,
        )
        return FeatureArtifact(
            snapshot_id=snapshot.snapshot_id,
            snapshot_sha256=snapshot_sha256,
            feature_plan_sha256=plan_sha256,
            engine_version=ENGINE_VERSION,
            runtime=runtime,
            rows=tuple(row_keys),
            definitions=tuple(sorted(plan.definitions, key=lambda item: item.feature_id)),
            timeframe_seconds=plan.timeframe_seconds,
            columns=MappingProxyType(columns),
            content_sha256=artifact_hash,
        )

    @staticmethod
    def _verify_snapshot(
        snapshot: SnapshotResult,
    ) -> tuple[list[BarObservation], str]:
        manifest = snapshot.manifest
        if not isinstance(manifest, dict):
            raise FeatureEngineError("snapshot manifest must be a JSON object")
        if manifest.get("manifest_version") != "l3-snapshot-v1":
            raise FeatureEngineError("unsupported or missing Layer 3 snapshot manifest version")
        if manifest.get("known_at_policy") != _EXPECTED_KNOWN_AT_POLICY:
            raise FeatureEngineError(
                "snapshot does not declare the required per-decision known-at policy"
            )
        actual_hash = _canonical_hash(manifest)
        if actual_hash != snapshot.content_sha256:
            raise FeatureEngineError("snapshot manifest hash mismatch; refusing modified inputs")
        if snapshot.snapshot_id != f"L3SNAP_{actual_hash[:32]}":
            raise FeatureEngineError("snapshot ID does not match its content hash")
        if manifest.get("series_id") != snapshot.series_id:
            raise FeatureEngineError("snapshot series identity does not match its manifest")
        if len(manifest.get("observations", [])) != snapshot.observations:
            raise FeatureEngineError("snapshot observation count does not match its manifest")
        quality = snapshot.quality.model_dump(mode="json")
        if manifest.get("quality_report") != quality:
            raise FeatureEngineError("snapshot quality report differs from its hashed manifest")
        if snapshot.quality.status == "fail":
            raise FeatureEngineError("failed-quality snapshots are not valid feature inputs")
        time_convention = manifest.get("time_convention")
        if time_convention not in {"bar_start", "bar_end", "event_time"}:
            raise FeatureEngineError("snapshot has an unsupported bar timestamp convention")
        try:
            observations = []
            for item in manifest["observations"]:
                if not isinstance(item, dict):
                    raise TypeError("snapshot observations must be objects")
                record = dict(item)
                observed_hash = record.pop("content_sha256", None)
                observation = BarObservation.model_validate(record)
                if observed_hash != _canonical_hash(observation.model_dump(mode="json")):
                    raise FeatureEngineError(
                        "snapshot observation hash mismatch; refusing modified bar content"
                    )
                observations.append(observation)
            as_of = normalize_timestamp(manifest["as_of"])
        except (KeyError, TypeError, ValueError, DataQualityInputError) as exc:
            raise FeatureEngineError(
                f"snapshot manifest contains invalid market data: {exc}"
            ) from exc
        if normalize_timestamp(snapshot.as_of) != as_of:
            raise FeatureEngineError("snapshot as_of value differs from its manifest")
        if any(observation.known_at > as_of for observation in observations):
            raise FeatureEngineError(
                "snapshot contains observations not known by its as_of boundary"
            )
        return observations, time_convention

    @staticmethod
    def _apply_definition(
        definition: FeatureDefinition,
        bars: list[BarObservation],
        decisions: list[datetime],
        decision_ns: np.ndarray,
        source_available_ns: np.ndarray,
        computed: Mapping[str, FeatureColumn],
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        count = len(bars)
        values = np.zeros(count, dtype="<f8")
        valid = np.zeros(count, dtype=np.bool_)
        available = np.full(count, -1, dtype="<i8")
        operation = definition.operation

        if operation == "field":
            assert definition.field is not None
            raw = [getattr(bar, definition.field) for bar in bars]
            values = _decimal_float_array(raw, definition.field)
            valid[:] = True
            available[:] = source_available_ns
            return values, valid, available

        assert definition.input_feature is not None
        source = computed[definition.input_feature]
        source_values = source.values
        source_valid = source.valid
        if operation in {"lag", "difference", "log_return"}:
            assert definition.periods is not None
            periods = definition.periods
            if periods < count:
                index = np.arange(periods, count)
                current_valid = source_valid[index]
                prior_valid = source_valid[index - periods]
                selected = current_valid & prior_valid
                target = index[selected]
                prior = source_values[target - periods]
                current = source_values[target]
                if operation == "log_return":
                    selected_positive = (prior > 0) & (current > 0)
                    target = target[selected_positive]
                    prior = prior[selected_positive]
                    current = current[selected_positive]
                    with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
                        result = np.log(current) - np.log(prior)
                elif operation == "lag":
                    result = prior
                else:
                    result = current - prior
                if not np.isfinite(result).all():
                    raise FeatureEngineError(f"{operation} produced a non-finite value")
                values[target] = result
                valid[target] = True
                available[target] = decision_ns[target]
            return values, valid, available

        assert definition.window is not None and definition.min_periods is not None
        if operation == "rolling_mean":
            counts = _rolling_count(source_valid, definition.window)
            if source_valid.any():
                baseline = float(source_values[np.flatnonzero(source_valid)[0]])
                shifted = np.where(source_valid, source_values - baseline, 0.0)
                prefix = np.concatenate(([0.0], np.cumsum(shifted, dtype=np.float64)))
                ends = np.arange(count)
                starts = np.maximum(0, ends - definition.window + 1)
                sums = prefix[ends + 1] - prefix[starts]
                ready = counts >= definition.min_periods
                values[ready] = baseline + sums[ready] / counts[ready]
                valid[ready] = True
                available[ready] = decision_ns[ready]
            return values, valid, available

        means, stds, counts = _rolling_moments(
            source_values,
            source_valid,
            definition.window,
            definition.ddof or 0,
        )
        ready = counts >= definition.min_periods
        if operation == "rolling_std":
            values[ready] = stds[ready]
            valid[ready] = True
            available[ready] = decision_ns[ready]
        else:
            nonzero = ready & (stds > 0) & source_valid
            values[nonzero] = (source_values[nonzero] - means[nonzero]) / stds[nonzero]
            valid[nonzero] = True
            available[nonzero] = decision_ns[nonzero]
        return values, valid, available


def _rolling_count(valid: np.ndarray, window: int) -> np.ndarray:
    prefix = np.concatenate(([0], np.cumsum(valid, dtype=np.int64)))
    ends = np.arange(len(valid))
    starts = np.maximum(0, ends - window + 1)
    return prefix[ends + 1] - prefix[starts]


def _rolling_moments(
    values: np.ndarray,
    valid: np.ndarray,
    window: int,
    ddof: int,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Stable O(n) sliding Welford moments with bounded periodic rebasing."""
    size = len(values)
    means = np.zeros(size, dtype="<f8")
    stds = np.zeros(size, dtype="<f8")
    counts = np.zeros(size, dtype="<i8")
    queue: deque[float | None] = deque()
    n = 0
    mean = 0.0
    m2 = 0.0
    rebase_every = max(2048, window)

    def rebase() -> None:
        nonlocal n, mean, m2
        present = [item for item in queue if item is not None]
        n = len(present)
        if not n:
            mean = 0.0
            m2 = 0.0
            return
        mean = math.fsum(present) / n
        m2 = math.fsum((item - mean) ** 2 for item in present)

    for index in range(size):
        current: float | None = float(values[index]) if valid[index] else None
        queue.append(current)
        if current is not None:
            n += 1
            delta = current - mean
            mean += delta / n
            m2 += delta * (current - mean)
        if len(queue) > window:
            removed = queue.popleft()
            if removed is not None:
                if n <= 1:
                    n, mean, m2 = 0, 0.0, 0.0
                else:
                    next_mean = (n * mean - removed) / (n - 1)
                    m2 -= (removed - mean) * (removed - next_mean)
                    mean = next_mean
                    n -= 1
        if index % rebase_every == 0 or m2 < 0:
            rebase()
        counts[index] = n
        if n:
            means[index] = mean
            denominator = n - ddof
            if denominator > 0:
                stds[index] = math.sqrt(max(m2, 0.0) / denominator)
    return means, stds, counts


def _decimal_float_array(values: list[Decimal], label: str) -> np.ndarray:
    converted = np.fromiter((float(value) for value in values), dtype="<f8", count=len(values))
    if not np.isfinite(converted).all():
        raise FeatureEngineError(f"{label} values exceed the declared float64 numeric domain")
    if any(source != 0 and target == 0 for source, target in zip(values, converted, strict=True)):
        raise FeatureEngineError(
            f"{label} values underflow float64 and cannot be represented faithfully"
        )
    return converted


def _decision_time(observation: BarObservation, time_convention: str) -> datetime:
    if time_convention == "bar_start":
        return observation.event_time + timedelta(seconds=observation.timeframe_seconds)
    return observation.event_time


def _epoch_ns(value: datetime) -> int:
    delta = normalize_timestamp(value) - _EPOCH
    return ((delta.days * 86_400 + delta.seconds) * 1_000_000 + delta.microseconds) * 1_000


def _from_epoch_ns(value: int) -> datetime:
    seconds, nanosecond_remainder = divmod(value, 1_000_000_000)
    return _EPOCH + timedelta(seconds=seconds, microseconds=nanosecond_remainder // 1_000)


def _immutable_array(values: np.ndarray, dtype: np.dtype) -> np.ndarray:
    contiguous = np.ascontiguousarray(values, dtype=dtype)
    immutable = np.frombuffer(contiguous.tobytes(order="C"), dtype=dtype)
    immutable.setflags(write=False)
    return immutable


def _canonical_hash(value: Any) -> str:
    encoded = json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _artifact_hash(
    *,
    snapshot_id: str,
    snapshot_sha256: str,
    plan_sha256: str,
    runtime: Mapping[str, str],
    rows: list[FeatureRowKey],
    definitions: tuple[FeatureDefinition, ...],
    timeframe_seconds: int,
    columns: Mapping[str, FeatureColumn],
) -> str:
    digest = hashlib.sha256()
    header = {
        "artifact_version": "l4-feature-artifact-v1",
        "engine_version": ENGINE_VERSION,
        "snapshot_id": snapshot_id,
        "snapshot_sha256": snapshot_sha256,
        "feature_plan_sha256": plan_sha256,
        "timeframe_seconds": timeframe_seconds,
        "definitions": [item.model_dump(mode="json") for item in definitions],
        "runtime": dict(runtime),
        "rows": [
            {
                "instrument": row.instrument,
                "event_time": row.event_time.isoformat(),
                "decision_time": row.decision_time.isoformat(),
            }
            for row in rows
        ],
        "feature_ids": list(columns),
    }
    digest.update(
        json.dumps(header, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
            "utf-8"
        )
    )
    for feature_id, column in columns.items():
        digest.update(feature_id.encode("utf-8"))
        digest.update(b"\0")
        digest.update(column.values.astype("<f8", copy=False).tobytes(order="C"))
        digest.update(column.valid.astype("u1", copy=False).tobytes(order="C"))
        digest.update(column.available_at_ns.astype("<i8", copy=False).tobytes(order="C"))
    return digest.hexdigest()
