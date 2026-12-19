"""Append-only L3 ingestion, as-known queries, and immutable snapshot manifests.

Callers supply provider records; this module never fetches a configured URL.
`known_at` is source availability time and `recorded_at` is the system audit
clock. The as-known query selects the latest revision known at each bar's
specified decision clock, rather than the newest value available today.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from layer1 import db

from .quality import (
    BarObservation,
    CorporateActionIn,
    DataQualityInputError,
    QualityPolicy,
    QualityReport,
    UniverseMembershipIn,
    assess_quality,
    normalize_timestamp,
)

__all__ = [
    "SeriesInput",
    "SnapshotResult",
    "append_observations",
    "build_point_in_time_snapshot",
    "create_series",
    "record_corporate_action",
    "record_universe_membership",
]

MAX_BATCH_SIZE = 10_000
MAX_SNAPSHOT_ROWS = 100_000


class SeriesInput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    series_id: str = Field(min_length=1, max_length=128)
    provider: str = Field(min_length=1, max_length=128)
    source_uri: str = Field(min_length=1, max_length=2048)
    time_convention: Literal["bar_start", "bar_end", "event_time"]
    adjustment_basis: Literal["raw", "split_adjusted", "total_return_adjusted", "unknown"]
    schema_version: str = Field(min_length=1, max_length=64)

    @field_validator("series_id", "provider", "schema_version")
    @classmethod
    def _trim_metadata(cls, value: str) -> str:
        clean = value.strip()
        if not clean:
            raise ValueError("series metadata fields must be non-empty")
        return clean


@dataclass(frozen=True, slots=True)
class SnapshotResult:
    snapshot_id: str
    series_id: str
    as_of: datetime
    observations: int
    content_sha256: str
    quality: QualityReport
    manifest: dict[str, Any]


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _hash(value: Any) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def _json_safe(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if isinstance(value, (datetime,)):
        return value.astimezone(UTC).isoformat()
    if isinstance(value, Decimal):
        return str(value)
    return value


def _safe_uri(value: str) -> str:
    clean = value.strip()
    if not clean or len(clean) > 2048:
        raise DataQualityInputError("source_uri must be non-empty and at most 2048 characters")
    return clean


def create_series(series: SeriesInput) -> dict[str, Any]:
    """Register immutable provenance and timestamp semantics for a data series."""
    with db.tx() as cur:
        cur.execute(
            """
            INSERT INTO l3_series
                (series_id, provider, source_uri, time_convention, adjustment_basis, schema_version)
            VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT (series_id) DO NOTHING
            RETURNING series_id, provider, source_uri, time_convention, adjustment_basis,
                      schema_version, created_at
            """,
            (
                series.series_id.strip(),
                series.provider.strip(),
                _safe_uri(series.source_uri),
                series.time_convention,
                series.adjustment_basis,
                series.schema_version,
            ),
        )
        row = cur.fetchone()
        if row is None:
            cur.execute(
                """
                SELECT series_id, provider, source_uri, time_convention, adjustment_basis,
                       schema_version, created_at
                FROM l3_series WHERE series_id = %s
                """,
                (series.series_id.strip(),),
            )
            row = cur.fetchone()
            expected = (
                series.provider.strip(),
                _safe_uri(series.source_uri),
                series.time_convention,
                series.adjustment_basis,
                series.schema_version,
            )
            actual = (
                row["provider"],
                row["source_uri"],
                row["time_convention"],
                row["adjustment_basis"],
                row["schema_version"],
            )
            if actual != expected:
                raise DataQualityInputError(
                    "series_id already exists with different immutable metadata"
                )
        return row


def _observation_hash(observation: BarObservation) -> str:
    return _hash(observation.model_dump(mode="json"))


def append_observations(series_id: str, observations: list[BarObservation]) -> dict[str, int]:
    """Append raw observations/corrections; reject conflicting duplicate identity."""
    series_id = series_id.strip()
    if not series_id:
        raise DataQualityInputError("series_id must be non-empty")
    if not observations or len(observations) > MAX_BATCH_SIZE:
        raise DataQualityInputError(f"observations batch size must be in 1..{MAX_BATCH_SIZE}")
    batch_keys: set[tuple[str, int, datetime, datetime]] = set()
    for observation in observations:
        key = (
            observation.instrument,
            observation.timeframe_seconds,
            observation.event_time,
            observation.known_at,
        )
        if key in batch_keys:
            raise DataQualityInputError(
                f"duplicate observation identity in batch: {observation.instrument}@{observation.event_time.isoformat()}"
            )
        batch_keys.add(key)

    records: list[dict[str, Any]] = []
    expected_hashes: dict[tuple[str, int, datetime, datetime], str] = {}
    for observation in observations:
        key = (
            observation.instrument,
            observation.timeframe_seconds,
            observation.event_time,
            observation.known_at,
        )
        digest = _observation_hash(observation)
        expected_hashes[key] = digest
        records.append(
            {
                "instrument": observation.instrument,
                "timeframe_seconds": observation.timeframe_seconds,
                "event_time": observation.event_time.isoformat(),
                "known_at": observation.known_at.isoformat(),
                "source_sequence": observation.source_sequence,
                "source_revision": observation.source_revision,
                "open": str(observation.open),
                "high": str(observation.high),
                "low": str(observation.low),
                "close": str(observation.close),
                "volume": str(observation.volume),
                "content_sha256": digest,
            }
        )

    recordset = """
        SELECT * FROM jsonb_to_recordset(%s::jsonb) AS x(
            instrument TEXT, timeframe_seconds INTEGER, event_time TIMESTAMPTZ,
            known_at TIMESTAMPTZ, source_sequence BIGINT, source_revision TEXT,
            open NUMERIC, high NUMERIC, low NUMERIC, close NUMERIC, volume NUMERIC,
            content_sha256 TEXT
        )
    """
    with db.tx() as cur:
        cur.execute("SELECT 1 FROM l3_series WHERE series_id = %s", (series_id,))
        if cur.fetchone() is None:
            raise DataQualityInputError(f"unknown L3 series {series_id!r}")

        cur.execute(
            f"""
            WITH input AS ({recordset}), inserted AS (
                INSERT INTO l3_observations
                    (series_id, instrument, timeframe_seconds, event_time, known_at,
                     source_sequence, source_revision, open, high, low, close, volume,
                     content_sha256)
                SELECT %s, instrument, timeframe_seconds, event_time, known_at,
                       source_sequence, source_revision, open, high, low, close, volume,
                       content_sha256
                FROM input
                WHERE TRUE
                ON CONFLICT (series_id, instrument, timeframe_seconds, event_time, known_at)
                DO NOTHING
                RETURNING 1
            )
            SELECT count(*) AS inserted FROM inserted
            """,
            (db.Jsonb(records), series_id),
        )
        inserted = cur.fetchone()["inserted"]
        cur.execute(
            f"""
            WITH input AS ({recordset})
            SELECT i.instrument, i.timeframe_seconds, i.event_time, i.known_at,
                   i.content_sha256 AS submitted_hash, b.content_sha256 AS stored_hash
            FROM input i
            LEFT JOIN l3_observations b
              ON b.series_id = %s
             AND b.instrument = i.instrument
             AND b.timeframe_seconds = i.timeframe_seconds
             AND b.event_time = i.event_time
             AND b.known_at = i.known_at
            """,
            (db.Jsonb(records), series_id),
        )
        stored_rows = cur.fetchall()
        if len(stored_rows) != len(observations):
            raise DataQualityInputError("one or more observation identities were not persisted")
        for row in stored_rows:
            key = (
                row["instrument"],
                row["timeframe_seconds"],
                row["event_time"],
                row["known_at"],
            )
            if (
                key not in expected_hashes
                or row["stored_hash"] != expected_hashes[key]
                or row["submitted_hash"] != expected_hashes[key]
            ):
                raise DataQualityInputError(
                    "same event/known timestamp arrived with changed content; use a later known_at revision"
                )
    return {"inserted": inserted, "already_existed": len(observations) - inserted}


def record_corporate_action(series_id: str, action: CorporateActionIn) -> bool:
    """Append one corporate-action version; corrections use later known_at."""
    payload = action.model_dump(mode="json")
    digest = _hash(payload)
    with db.tx() as cur:
        cur.execute(
            """
            INSERT INTO l3_corporate_actions
                (action_id, series_id, instrument, action_type, effective_at, known_at,
                 split_ratio, cash_amount, currency, successor_instrument,
                 source_revision, content_sha256)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (series_id, action_id, known_at) DO NOTHING
            RETURNING content_sha256
            """,
            (
                action.action_id,
                series_id,
                action.instrument,
                action.action_type,
                action.effective_at,
                action.known_at,
                action.split_ratio,
                action.cash_amount,
                action.currency,
                action.successor_instrument,
                action.source_revision,
                digest,
            ),
        )
        if cur.fetchone() is not None:
            return True
        cur.execute(
            "SELECT content_sha256 FROM l3_corporate_actions "
            "WHERE series_id = %s AND action_id = %s AND known_at = %s",
            (series_id, action.action_id, action.known_at),
        )
        row = cur.fetchone()
        if row is None or row["content_sha256"] != digest:
            raise DataQualityInputError("corporate action revision conflicts at the same known_at")
        return False


def record_universe_membership(record: UniverseMembershipIn) -> bool:
    """Append a historical universe-membership fact/revision."""
    payload = record.model_dump(mode="json")
    digest = _hash(payload)
    with db.tx() as cur:
        cur.execute(
            """
            INSERT INTO l3_universe_membership
                (universe_id, instrument, valid_from, valid_to, known_at, member,
                 source_revision, content_sha256)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (universe_id, instrument, valid_from, known_at) DO NOTHING
            RETURNING content_sha256
            """,
            (
                record.universe_id,
                record.instrument,
                record.valid_from,
                record.valid_to,
                record.known_at,
                record.member,
                record.source_revision,
                digest,
            ),
        )
        if cur.fetchone() is not None:
            return True
        cur.execute(
            """
            SELECT content_sha256 FROM l3_universe_membership
            WHERE universe_id = %s AND instrument = %s AND valid_from = %s AND known_at = %s
            """,
            (record.universe_id, record.instrument, record.valid_from, record.known_at),
        )
        row = cur.fetchone()
        if row is None or row["content_sha256"] != digest:
            raise DataQualityInputError("membership revision conflicts at the same known_at")
        return False


def _expected_membership(
    cur,
    *,
    series_id: str,
    universe_id: str,
    start: datetime,
    end: datetime,
    as_of: datetime,
    timeframe_seconds: int,
) -> dict[datetime, list[str]]:
    cur.execute(
        """
        WITH ticks AS (
            SELECT tick AS event_time,
                   CASE WHEN s.time_convention = 'bar_start'
                        THEN tick + (%s * interval '1 second')
                        ELSE tick END AS decision_at
            FROM l3_series s
            CROSS JOIN LATERAL generate_series(
                %s::timestamptz,
                %s::timestamptz - (%s * interval '1 second'),
                %s * interval '1 second'
            ) AS grid(tick)
            WHERE s.series_id = %s
        )
        SELECT ticks.event_time, membership.instrument
        FROM ticks
        JOIN LATERAL (
            SELECT latest.instrument, latest.member
            FROM (
                SELECT DISTINCT ON (u.instrument)
                       u.instrument, u.member, u.valid_from, u.valid_to
                FROM l3_universe_membership u
                WHERE u.universe_id = %s
                  AND u.valid_from <= ticks.event_time
                  AND u.known_at <= LEAST(ticks.decision_at, %s::timestamptz)
                ORDER BY u.instrument, u.valid_from DESC, u.known_at DESC
            ) AS latest
            WHERE latest.valid_to IS NULL OR latest.valid_to > ticks.event_time
        ) AS membership ON membership.member
        WHERE ticks.decision_at <= %s
        ORDER BY ticks.event_time, membership.instrument
        LIMIT %s
        """,
        (
            timeframe_seconds,
            start,
            end,
            timeframe_seconds,
            timeframe_seconds,
            series_id,
            universe_id,
            as_of,
            as_of,
            MAX_SNAPSHOT_ROWS + 1,
        ),
    )
    rows = cur.fetchall()
    if len(rows) > MAX_SNAPSHOT_ROWS:
        raise DataQualityInputError(f"universe snapshot exceeds {MAX_SNAPSHOT_ROWS} rows")
    mapping: dict[datetime, list[str]] = {}
    for row in rows:
        mapping.setdefault(row["event_time"], []).append(row["instrument"])
    return mapping


def build_point_in_time_snapshot(
    *,
    series_id: str,
    range_start: datetime,
    range_end: datetime,
    as_of: datetime,
    timeframe_seconds: int,
    policy: QualityPolicy,
    instruments: list[str] | None = None,
    universe_id: str | None = None,
) -> SnapshotResult:
    """Build an immutable as-known snapshot and quality report.

    Exactly one of explicit instrument list or historical universe is required.
    For each bar, revisions are cutoff at the bar's decision time and `as_of`;
    later-known corrections never flow backward into earlier decisions.
    """
    if bool(instruments) == bool(universe_id):
        raise DataQualityInputError("provide exactly one of instruments or universe_id")
    start = normalize_timestamp(range_start)
    end = normalize_timestamp(range_end)
    cutoff = normalize_timestamp(as_of)
    if (
        isinstance(timeframe_seconds, bool)
        or not isinstance(timeframe_seconds, int)
        or not 1 <= timeframe_seconds <= 31_536_000
    ):
        raise DataQualityInputError("timeframe_seconds must be an integer in 1..31536000")
    if end <= start or (end - start).total_seconds() % timeframe_seconds:
        raise DataQualityInputError("range must be positive and aligned to timeframe_seconds")
    if cutoff < end:
        raise DataQualityInputError("as_of must cover the complete requested range")
    selected_instruments = sorted({item.strip() for item in instruments or []})
    if instruments and (
        len(selected_instruments) != len(instruments) or not all(selected_instruments)
    ):
        raise DataQualityInputError("instruments must be unique non-empty identifiers")
    bar_count = int((end - start).total_seconds() // timeframe_seconds)
    if bar_count > MAX_SNAPSHOT_ROWS:
        raise DataQualityInputError(
            f"snapshot interval exceeds the {MAX_SNAPSHOT_ROWS}-bar grid limit"
        )
    if not universe_id and bar_count * len(selected_instruments) > MAX_SNAPSHOT_ROWS:
        raise DataQualityInputError(f"requested snapshot exceeds the {MAX_SNAPSHOT_ROWS}-row limit")

    with db.tx() as cur:
        cur.execute(
            "SELECT time_convention, provider, source_uri, schema_version, adjustment_basis "
            "FROM l3_series WHERE series_id = %s",
            (series_id,),
        )
        series = cur.fetchone()
        if series is None:
            raise DataQualityInputError(f"unknown L3 series {series_id!r}")

        expected_by_time = None
        if universe_id:
            expected_by_time = _expected_membership(
                cur,
                series_id=series_id,
                universe_id=universe_id,
                start=start,
                end=end,
                as_of=cutoff,
                timeframe_seconds=timeframe_seconds,
            )
            if not expected_by_time:
                raise DataQualityInputError(
                    f"no point-in-time membership for universe {universe_id!r}"
                )
            selected_instruments = sorted(
                {instrument for members in expected_by_time.values() for instrument in members}
            )

        if universe_id:
            cur.execute(
                """
                WITH candidate AS (
                    SELECT b.*,
                           CASE WHEN s.time_convention = 'bar_start'
                                THEN b.event_time + (b.timeframe_seconds * interval '1 second')
                                ELSE b.event_time END AS decision_at
                    FROM l3_observations b
                    JOIN l3_series s USING (series_id)
                    WHERE b.series_id = %s AND b.timeframe_seconds = %s
                      AND b.event_time >= %s AND b.event_time < %s
                      AND b.known_at <= %s
                ), point_in_time AS (
                    SELECT c.*,
                           row_number() OVER (
                               PARTITION BY c.instrument, c.timeframe_seconds, c.event_time
                               ORDER BY c.known_at DESC, c.recorded_at DESC
                           ) AS revision_rank
                    FROM candidate c
                    JOIN LATERAL (
                        SELECT latest.member
                        FROM (
                            SELECT u.member, u.valid_to
                            FROM l3_universe_membership u
                            WHERE u.universe_id = %s AND u.instrument = c.instrument
                              AND u.valid_from <= c.event_time
                              AND u.known_at <= LEAST(c.decision_at, %s::timestamptz)
                            ORDER BY u.valid_from DESC, u.known_at DESC
                            LIMIT 1
                        ) AS latest
                        WHERE latest.valid_to IS NULL OR latest.valid_to > c.event_time
                    ) membership ON membership.member
                    WHERE c.decision_at <= %s
                      AND c.known_at <= LEAST(c.decision_at, %s::timestamptz)
                )
                SELECT * FROM point_in_time WHERE revision_rank = 1
                ORDER BY instrument, event_time
                LIMIT %s
                """,
                (
                    series_id,
                    timeframe_seconds,
                    start,
                    end,
                    cutoff,
                    universe_id,
                    cutoff,
                    cutoff,
                    cutoff,
                    MAX_SNAPSHOT_ROWS + 1,
                ),
            )
        else:
            cur.execute(
                """
                WITH candidate AS (
                    SELECT b.*,
                           CASE WHEN s.time_convention = 'bar_start'
                                THEN b.event_time + (b.timeframe_seconds * interval '1 second')
                                ELSE b.event_time END AS decision_at
                    FROM l3_observations b
                    JOIN l3_series s USING (series_id)
                    WHERE b.series_id = %s AND b.timeframe_seconds = %s
                      AND b.event_time >= %s AND b.event_time < %s
                      AND b.instrument = ANY(%s)
                      AND b.known_at <= %s
                ), point_in_time AS (
                    SELECT c.*,
                           row_number() OVER (
                               PARTITION BY c.instrument, c.timeframe_seconds, c.event_time
                               ORDER BY c.known_at DESC, c.recorded_at DESC
                           ) AS revision_rank
                    FROM candidate c
                    WHERE c.decision_at <= %s
                      AND c.known_at <= LEAST(c.decision_at, %s::timestamptz)
                )
                SELECT * FROM point_in_time WHERE revision_rank = 1
                ORDER BY instrument, event_time
                LIMIT %s
                """,
                (
                    series_id,
                    timeframe_seconds,
                    start,
                    end,
                    selected_instruments,
                    cutoff,
                    cutoff,
                    cutoff,
                    MAX_SNAPSHOT_ROWS + 1,
                ),
            )
        rows = cur.fetchall()
        if len(rows) > MAX_SNAPSHOT_ROWS:
            raise DataQualityInputError(f"snapshot exceeds {MAX_SNAPSHOT_ROWS} rows")

        if universe_id:
            cur.execute(
                """
                SELECT DISTINCT ON (action_id) action_id, instrument, action_type,
                       effective_at, known_at, split_ratio, cash_amount, currency,
                       successor_instrument, source_revision, content_sha256
                FROM l3_corporate_actions
                WHERE series_id = %s AND instrument = ANY(%s)
                  AND effective_at < %s AND known_at <= %s
                ORDER BY action_id, known_at DESC
                """,
                (series_id, selected_instruments, end, cutoff),
            )
        else:
            cur.execute(
                """
                SELECT DISTINCT ON (action_id) action_id, instrument, action_type,
                       effective_at, known_at, split_ratio, cash_amount, currency,
                       successor_instrument, source_revision, content_sha256
                FROM l3_corporate_actions
                WHERE series_id = %s AND instrument = ANY(%s)
                  AND effective_at < %s AND known_at <= %s
                ORDER BY action_id, known_at DESC
                """,
                (series_id, selected_instruments, end, cutoff),
            )
        actions = cur.fetchall()

        observations = [
            BarObservation(
                instrument=row["instrument"],
                timeframe_seconds=row["timeframe_seconds"],
                event_time=row["event_time"],
                known_at=row["known_at"],
                source_revision=row["source_revision"],
                source_sequence=row["source_sequence"],
                open=row["open"],
                high=row["high"],
                low=row["low"],
                close=row["close"],
                volume=row["volume"],
            )
            for row in rows
        ]
        action_inputs = [
            CorporateActionIn(
                action_id=row["action_id"],
                instrument=row["instrument"],
                action_type=row["action_type"],
                effective_at=row["effective_at"],
                known_at=row["known_at"],
                source_revision=row["source_revision"],
                split_ratio=row["split_ratio"],
                cash_amount=row["cash_amount"],
                currency=row["currency"],
                successor_instrument=row["successor_instrument"],
            )
            for row in actions
        ]
        quality = assess_quality(
            observations,
            range_start=start,
            range_end=end,
            timeframe_seconds=timeframe_seconds,
            expected_instruments=selected_instruments if not universe_id else None,
            expected_by_time=expected_by_time,
            policy=policy,
            corporate_actions=action_inputs,
            adjustment_basis=series["adjustment_basis"],
        )
        observation_manifest = [
            {
                "instrument": row["instrument"],
                "timeframe_seconds": row["timeframe_seconds"],
                "event_time": row["event_time"].isoformat(),
                "known_at": row["known_at"].isoformat(),
                "source_revision": row["source_revision"],
                "source_sequence": row["source_sequence"],
                "open": str(row["open"]),
                "high": str(row["high"]),
                "low": str(row["low"]),
                "close": str(row["close"]),
                "volume": str(row["volume"]),
                "content_sha256": row["content_sha256"],
            }
            for row in rows
        ]
        action_manifest = [_json_safe(dict(row)) for row in actions]
        manifest = {
            "manifest_version": "l3-snapshot-v1",
            "series_id": series_id,
            "provider": series["provider"],
            "source_uri": series["source_uri"],
            "series_schema_version": series["schema_version"],
            "time_convention": series["time_convention"],
            "adjustment_basis": series["adjustment_basis"],
            "range_start": start.isoformat(),
            "range_end_exclusive": end.isoformat(),
            "as_of": cutoff.isoformat(),
            "timeframe_seconds": timeframe_seconds,
            "universe_id": universe_id,
            "instruments": selected_instruments,
            "known_at_policy": "latest revision known by min(as_of, per-bar decision time)",
            "observations": observation_manifest,
            "corporate_actions_context_only": action_manifest,
            "quality_policy": policy.model_dump(mode="json"),
            "quality_report": quality.model_dump(mode="json"),
        }
        content_hash = _hash(manifest)
        snapshot_id = f"L3SNAP_{content_hash[:32]}"
        report_json = quality.model_dump(mode="json")
        cur.execute(
            """
            INSERT INTO l3_snapshots
                (snapshot_id, series_id, universe_id, requested_instruments,
                 range_start, range_end, as_of, policy_sha256, manifest, content_sha256)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (snapshot_id) DO NOTHING
            """,
            (
                snapshot_id,
                series_id,
                universe_id,
                selected_instruments,
                start,
                end,
                cutoff,
                policy.sha256(),
                db.Jsonb(manifest),
                content_hash,
            ),
        )
        cur.execute(
            """
            INSERT INTO l3_quality_reports
                (snapshot_id, status, observations_seen, missing_bars, duplicate_bars,
                 outlier_bars, out_of_order_bars, stale_bars, details, policy_sha256,
                 report_sha256)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (snapshot_id) DO NOTHING
            """,
            (
                snapshot_id,
                quality.status,
                quality.observations_seen,
                quality.missing_bars,
                quality.duplicate_bars,
                quality.outlier_bars,
                quality.out_of_order_bars,
                quality.stale_bars,
                db.Jsonb(report_json),
                quality.policy_sha256,
                quality.report_sha256,
            ),
        )

    return SnapshotResult(
        snapshot_id=snapshot_id,
        series_id=series_id,
        as_of=cutoff,
        observations=len(observations),
        content_sha256=content_hash,
        quality=quality,
        manifest=manifest,
    )
