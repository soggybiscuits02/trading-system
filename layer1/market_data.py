"""Versioned, caller-supplied OHLCV ingestion and deterministic anomaly discovery.

This module accepts historical CSV supplied by an operator or upstream system.
It does not fetch data, connect to a venue, place orders, or infer profitability.
Imports are immutable by dataset version; a repeated identical import is safe,
while reusing a version for different content is rejected.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import statistics
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import uuid4

from . import db
from .contracts import SourceIn

__all__ = [
    "CSV_MAX_BYTES",
    "CSV_MAX_ROWS",
    "AnomalyReport",
    "DatasetImport",
    "MarketDataInputError",
    "anomaly_source_input",
    "detect_anomalies",
    "import_ohlcv_csv",
    "list_anomalies",
]

CSV_MAX_BYTES = 20 * 1024 * 1024
CSV_MAX_ROWS = 250_000
_REQUIRED_COLUMNS = ("timestamp", "instrument", "open", "high", "low", "close", "volume")
_DETECTOR_VERSION = "rolling-zscore-v1"


class MarketDataInputError(ValueError):
    """A market-data payload violates the deterministic ingestion contract."""


@dataclass(frozen=True, slots=True)
class DatasetImport:
    dataset_version: str
    provider: str
    source_uri: str
    timeframe_seconds: int
    content_sha256: str
    row_count: int
    imported_at: datetime
    already_existed: bool = False


@dataclass(frozen=True, slots=True)
class AnomalyReport:
    dataset_version: str
    detector_version: str
    config_sha256: str
    bars_examined: int
    anomalies_detected: int
    anomalies_inserted: int
    window: int
    z_threshold: float


@dataclass(frozen=True, slots=True)
class _Bar:
    timestamp: datetime
    instrument: str
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal


def _nonempty(value: str, name: str, max_length: int = 512) -> str:
    clean = value.strip()
    if not clean:
        raise MarketDataInputError(f"{name} must be non-empty")
    if len(clean) > max_length:
        raise MarketDataInputError(f"{name} must be at most {max_length} characters")
    return clean


def _timestamp(value: str, line: int) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.strip())
    except (ValueError, TypeError) as exc:
        raise MarketDataInputError(f"line {line}: invalid ISO-8601 timestamp {value!r}") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise MarketDataInputError(f"line {line}: timestamp must include a timezone offset")
    return parsed.astimezone(UTC)


def _decimal(value: str, name: str, line: int) -> Decimal:
    try:
        result = Decimal(value.strip())
    except (InvalidOperation, AttributeError) as exc:
        raise MarketDataInputError(f"line {line}: {name} must be a decimal number") from exc
    if not result.is_finite():
        raise MarketDataInputError(f"line {line}: {name} must be finite")
    as_float = float(result)
    if not math.isfinite(as_float) or (result != 0 and as_float == 0):
        raise MarketDataInputError(
            f"line {line}: {name} is outside the numeric range supported by anomaly analysis"
        )
    return result


def _parse_csv(csv_text: str) -> tuple[list[_Bar], str]:
    if not isinstance(csv_text, str):
        raise MarketDataInputError("csv_content must be UTF-8 text")
    raw = csv_text.encode("utf-8")
    if not raw:
        raise MarketDataInputError("CSV content is empty")
    if len(raw) > CSV_MAX_BYTES:
        raise MarketDataInputError(f"CSV exceeds the {CSV_MAX_BYTES}-byte limit")
    try:
        reader = csv.DictReader(io.StringIO(csv_text, newline=""), strict=True)
        headers = reader.fieldnames
        if headers is None:
            raise MarketDataInputError("CSV must include a header row")
        normalized = [header.strip().lower() if header else "" for header in headers]
        if len(normalized) != len(set(normalized)):
            raise MarketDataInputError("CSV contains duplicate column names")
        missing = sorted(set(_REQUIRED_COLUMNS) - set(normalized))
        unknown = sorted(set(normalized) - set(_REQUIRED_COLUMNS))
        if missing or unknown:
            raise MarketDataInputError(
                f"CSV columns must be exactly {list(_REQUIRED_COLUMNS)}; "
                f"missing={missing}, unknown={unknown}"
            )
        # DictReader keys preserve header spelling. Rebuild using normalized names.
        positions = {header: index for index, header in enumerate(headers)}
        bars: list[_Bar] = []
        seen: set[tuple[str, datetime]] = set()
        for line_number, row in enumerate(reader, start=2):
            if None in row:
                raise MarketDataInputError(f"line {line_number}: row has more fields than header")
            values = {name: row[headers[positions[name]]] for name in _REQUIRED_COLUMNS}
            if any(value is None for value in values.values()):
                raise MarketDataInputError(f"line {line_number}: row has fewer fields than header")
            instrument = _nonempty(values["instrument"], f"line {line_number} instrument", 128)
            timestamp = _timestamp(values["timestamp"], line_number)
            key = (instrument, timestamp)
            if key in seen:
                raise MarketDataInputError(
                    f"line {line_number}: duplicate bar for {instrument!r} at {timestamp.isoformat()}"
                )
            seen.add(key)
            prices = {
                name: _decimal(values[name], name, line_number)
                for name in ("open", "high", "low", "close")
            }
            volume = _decimal(values["volume"], "volume", line_number)
            if any(value <= 0 for value in prices.values()):
                raise MarketDataInputError(f"line {line_number}: OHLC prices must be positive")
            if volume < 0:
                raise MarketDataInputError(f"line {line_number}: volume cannot be negative")
            if prices["high"] < max(prices["open"], prices["close"], prices["low"]):
                raise MarketDataInputError(f"line {line_number}: high is below another OHLC value")
            if prices["low"] > min(prices["open"], prices["close"], prices["high"]):
                raise MarketDataInputError(f"line {line_number}: low is above another OHLC value")
            bars.append(
                _Bar(
                    timestamp=timestamp,
                    instrument=instrument,
                    open=prices["open"],
                    high=prices["high"],
                    low=prices["low"],
                    close=prices["close"],
                    volume=volume,
                )
            )
            if len(bars) > CSV_MAX_ROWS:
                raise MarketDataInputError(f"CSV exceeds the {CSV_MAX_ROWS}-row limit")
    except csv.Error as exc:
        raise MarketDataInputError(f"malformed CSV: {exc}") from exc

    if not bars:
        raise MarketDataInputError("CSV contains no data rows")
    bars.sort(key=lambda item: (item.instrument, item.timestamp))
    return bars, hashlib.sha256(raw).hexdigest()


def import_ohlcv_csv(
    dataset_version: str,
    csv_content: str,
    *,
    provider: str,
    source_uri: str,
    timeframe_seconds: int,
) -> DatasetImport:
    """Validate and persist a versioned OHLCV CSV atomically.

    The input is entirely supplied by the caller; `source_uri` is provenance
    text and is never fetched. Re-importing the same version and identical
    manifest is idempotent. A version cannot be overwritten with new data.
    """
    version = _nonempty(dataset_version, "dataset_version", 128)
    source = _nonempty(provider, "provider", 128)
    uri = _nonempty(source_uri, "source_uri", 2048)
    if isinstance(timeframe_seconds, bool) or not isinstance(timeframe_seconds, int):
        raise MarketDataInputError("timeframe_seconds must be a positive integer")
    if not 1 <= timeframe_seconds <= 31_536_000:
        raise MarketDataInputError("timeframe_seconds must be in 1..31536000")
    bars, content_sha256 = _parse_csv(csv_content)

    with db.tx() as cur:
        cur.execute(
            """
            INSERT INTO market_dataset_versions
                (dataset_version, provider, source_uri, timeframe_seconds,
                 content_sha256, row_count)
            VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT (dataset_version) DO NOTHING
            RETURNING imported_at
            """,
            (version, source, uri, timeframe_seconds, content_sha256, len(bars)),
        )
        inserted = cur.fetchone()
        if inserted is None:
            cur.execute(
                """
                SELECT provider, source_uri, timeframe_seconds, content_sha256,
                       row_count, imported_at
                FROM market_dataset_versions WHERE dataset_version = %s
                """,
                (version,),
            )
            existing = cur.fetchone()
            if existing is None:
                raise RuntimeError("dataset version disappeared during idempotency check")
            same_manifest = (
                existing["provider"] == source
                and existing["source_uri"] == uri
                and existing["timeframe_seconds"] == timeframe_seconds
                and existing["content_sha256"] == content_sha256
                and existing["row_count"] == len(bars)
            )
            if not same_manifest:
                raise MarketDataInputError(
                    f"dataset_version {version!r} already exists with different content or metadata"
                )
            return DatasetImport(
                dataset_version=version,
                provider=source,
                source_uri=uri,
                timeframe_seconds=timeframe_seconds,
                content_sha256=content_sha256,
                row_count=len(bars),
                imported_at=existing["imported_at"],
                already_existed=True,
            )

        cur.executemany(
            """
            INSERT INTO market_bars
                (dataset_version, instrument, timeframe_seconds, timestamp,
                 open, high, low, close, volume)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                (
                    version,
                    bar.instrument,
                    timeframe_seconds,
                    bar.timestamp,
                    bar.open,
                    bar.high,
                    bar.low,
                    bar.close,
                    bar.volume,
                )
                for bar in bars
            ),
        )
        cur.execute(
            "SELECT imported_at FROM market_dataset_versions WHERE dataset_version = %s",
            (version,),
        )
        imported_at = cur.fetchone()["imported_at"]

    return DatasetImport(
        dataset_version=version,
        provider=source,
        source_uri=uri,
        timeframe_seconds=timeframe_seconds,
        content_sha256=content_sha256,
        row_count=len(bars),
        imported_at=imported_at,
    )


def _config_hash(window: int, z_threshold: float) -> str:
    canonical = json.dumps(
        {"detector_version": _DETECTOR_VERSION, "window": window, "z_threshold": z_threshold},
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _compute_anomalies(
    rows: list[Mapping[str, Any]], *, window: int, z_threshold: float
) -> list[dict[str, Any]]:
    """Pure rolling detector; each baseline consists strictly of prior bars."""
    grouped: dict[str, list[Mapping[str, Any]]] = {}
    for row in rows:
        grouped.setdefault(str(row["instrument"]), []).append(row)

    anomalies: list[dict[str, Any]] = []
    for instrument, bars in grouped.items():
        bars.sort(key=lambda item: item["timestamp"])
        closes = [float(bar["close"]) for bar in bars]
        volumes = [float(bar["volume"]) for bar in bars]
        returns: list[float | None] = [None]
        for index in range(1, len(bars)):
            returns.append(math.log(closes[index]) - math.log(closes[index - 1]))

        for index in range(window + 1, len(bars)):
            baseline_start = index - window
            for metric, series in (("log_return", returns), ("volume", volumes)):
                current = series[index]
                if current is None:
                    continue
                prior = [value for value in series[baseline_start:index] if value is not None]
                if len(prior) < window:
                    continue
                scale = max(abs(float(current)), *(abs(float(value)) for value in prior))
                if scale == 0:
                    continue
                scaled_prior = [float(value) / scale for value in prior]
                mean_scaled = statistics.fmean(scaled_prior)
                deviation_scaled = statistics.pstdev(scaled_prior)
                if deviation_scaled == 0:
                    continue
                score = (float(current) / scale - mean_scaled) / deviation_scaled
                mean = mean_scaled * scale
                deviation = deviation_scaled * scale
                if not math.isfinite(score) or abs(score) < z_threshold:
                    continue
                anomalies.append(
                    {
                        "instrument": instrument,
                        "timeframe_seconds": bars[index]["timeframe_seconds"],
                        "timestamp": bars[index]["timestamp"],
                        "metric": metric,
                        "observed_value": float(current),
                        "baseline_mean": mean,
                        "baseline_stddev": deviation,
                        "z_score": score,
                    }
                )
    return anomalies


def detect_anomalies(
    dataset_version: str,
    *,
    window: int = 60,
    z_threshold: float = 4.5,
) -> AnomalyReport:
    """Find trailing return/volume outliers using prior bars only.

    For each instrument the comparison window excludes the current observation,
    preventing look-ahead in discovery. Constant baselines are skipped because
    a z-score is undefined when standard deviation is zero. Results are stored
    idempotently by dataset, detector version/configuration, bar and metric.
    """
    version = _nonempty(dataset_version, "dataset_version", 128)
    if isinstance(window, bool) or not isinstance(window, int) or not 5 <= window <= 10_000:
        raise MarketDataInputError("window must be an integer in 5..10000")
    if isinstance(z_threshold, bool) or not isinstance(z_threshold, (int, float)):
        raise MarketDataInputError("z_threshold must be a finite number in 1..20")
    threshold = float(z_threshold)
    if not math.isfinite(threshold) or not 1 <= threshold <= 20:
        raise MarketDataInputError("z_threshold must be a finite number in 1..20")
    config_sha256 = _config_hash(window, threshold)

    with db.tx() as cur:
        cur.execute(
            """
            SELECT instrument, timeframe_seconds, timestamp, close, volume
            FROM market_bars
            WHERE dataset_version = %s
            ORDER BY instrument, timestamp
            """,
            (version,),
        )
        rows = list(cur.fetchall())
        if not rows:
            cur.execute(
                "SELECT 1 FROM market_dataset_versions WHERE dataset_version = %s",
                (version,),
            )
            if cur.fetchone() is None:
                raise MarketDataInputError(f"unknown dataset_version {version!r}")
            return AnomalyReport(
                version, _DETECTOR_VERSION, config_sha256, 0, 0, 0, window, threshold
            )

        detected = _compute_anomalies(rows, window=window, z_threshold=threshold)
        anomalies = [
            (
                f"ANOM_{uuid4().hex}",
                version,
                item["instrument"],
                item["timeframe_seconds"],
                item["timestamp"],
                item["metric"],
                item["observed_value"],
                item["baseline_mean"],
                item["baseline_stddev"],
                item["z_score"],
                _DETECTOR_VERSION,
                config_sha256,
            )
            for item in detected
        ]

        inserted_count = 0
        for anomaly in anomalies:
            cur.execute(
                """
                INSERT INTO market_anomalies
                    (anomaly_id, dataset_version, instrument, timeframe_seconds,
                     timestamp, metric, observed_value, baseline_mean,
                     baseline_stddev, z_score, detector_version, config_sha256)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (dataset_version, instrument, timeframe_seconds,
                             timestamp, metric, detector_version, config_sha256)
                DO NOTHING
                """,
                anomaly,
            )
            inserted_count += max(cur.rowcount, 0)

    return AnomalyReport(
        dataset_version=version,
        detector_version=_DETECTOR_VERSION,
        config_sha256=config_sha256,
        bars_examined=len(rows),
        anomalies_detected=len(anomalies),
        anomalies_inserted=inserted_count,
        window=window,
        z_threshold=threshold,
    )


def anomaly_source_input(anomaly_id: str) -> SourceIn:
    """Build an explicit, low-tier research source from one stored anomaly.

    The text preserves algorithm, data and baseline provenance, and states
    that the anomaly is an observation rather than a causal explanation.
    """
    anomaly_id = _nonempty(anomaly_id, "anomaly_id", 128)
    with db.tx() as cur:
        cur.execute(
            """
            SELECT a.anomaly_id, a.dataset_version, a.instrument,
                   a.timeframe_seconds, a.timestamp, a.metric,
                   a.observed_value, a.baseline_mean, a.baseline_stddev,
                   a.z_score, a.detector_version, a.config_sha256,
                   d.content_sha256
            FROM market_anomalies a
            JOIN market_dataset_versions d USING (dataset_version)
            WHERE a.anomaly_id = %s
            """,
            (anomaly_id,),
        )
        row = cur.fetchone()
    if row is None:
        raise MarketDataInputError(f"unknown anomaly_id {anomaly_id!r}")

    title = f"Statistical {row['metric']} deviation: {row['instrument']}"
    content = (
        "This is an automatically detected statistical deviation in caller-supplied "
        "historical OHLCV data. It is a discovery lead, not a causal claim, a verified "
        "market fact, a trading signal, or evidence of profitability. Human review and "
        "independent data-quality checks are required before treating it as research "
        "evidence.\n\n"
        f"Anomaly ID: {row['anomaly_id']}\n"
        f"Dataset version: {row['dataset_version']}\n"
        f"Dataset SHA-256: {row['content_sha256']}\n"
        f"Instrument: {row['instrument']}\n"
        f"Timeframe seconds: {row['timeframe_seconds']}\n"
        f"Observation timestamp UTC: {row['timestamp'].isoformat()}\n"
        f"Metric: {row['metric']}\n"
        f"Observed value: {row['observed_value']}\n"
        f"Prior-window mean: {row['baseline_mean']}\n"
        f"Prior-window standard deviation: {row['baseline_stddev']}\n"
        f"Z-score: {row['z_score']}\n"
        f"Detector version: {row['detector_version']}\n"
        f"Detector configuration SHA-256: {row['config_sha256']}\n"
    )
    return SourceIn(
        source_type="note",
        title=title[:500],
        author="Layer 1 deterministic anomaly detector",
        url=f"market-anomaly://{row['dataset_version']}/{row['anomaly_id']}",
        content=content,
        date=row["timestamp"],
        tier=5,
    )


def list_anomalies(
    dataset_version: str | None = None,
    instrument: str | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    """Return stored anomaly observations, most recent first."""
    capped = max(1, min(int(limit), 1000))
    clauses: list[str] = []
    params: list[Any] = []
    if dataset_version is not None:
        clauses.append("dataset_version = %s")
        params.append(dataset_version)
    if instrument is not None:
        clauses.append("instrument = %s")
        params.append(instrument)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(capped)
    with db.tx() as cur:
        cur.execute(
            "SELECT anomaly_id, dataset_version, instrument, timeframe_seconds, "
            "timestamp, metric, observed_value, baseline_mean, baseline_stddev, "
            "z_score, detector_version, config_sha256, detected_at "
            f"FROM market_anomalies {where} "
            "ORDER BY timestamp DESC, anomaly_id DESC LIMIT %s",
            params,
        )
        return [dict(row) for row in cur.fetchall()]
