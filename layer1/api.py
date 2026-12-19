"""HTTP surface for the MoonBot Layer 1 research engine.

This module is a transport adapter and nothing more: every route delegates to
a component in :mod:`layer1.components` and returns its result unchanged.  No
business rule, no prompt and no persistence logic lives here -- if one ever
did, it would be untestable from the pipeline path.

BOUNDARY.  Layer 1 is research only.  It reads evidence, extracts mechanisms,
generates falsifiable hypotheses, formalizes them into rule specs, critiques
them, and queues survivors for Layer 2.  There is no trading, no exchange
connectivity, no market-data feed, no order or position concept and no
backtest in this file or in anything it calls.  A request that would need any
of those does not belong on this server.
"""

from __future__ import annotations

import asyncio
import hmac
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import (
    APIRouter,
    FastAPI,
    Header,
    HTTPException,
    Query,
    Request,
    status,
)
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from layer3.quality import (
    BarObservation,
    CorporateActionIn,
    DataQualityInputError,
    QualityPolicy,
    UniverseMembershipIn,
)
from layer3.store import (
    SeriesInput,
    append_observations,
    build_point_in_time_snapshot,
    create_series,
    record_corporate_action,
    record_universe_membership,
)

from . import discovery, integrity, literature, llm, market_data
from .components.critic import apply_verdict, critique
from .components.extractor import extract, list_mechanisms
from .components.formalizer import formalize
from .components.generator import generate, get_hypothesis, list_hypotheses
from .components.queueing import QueueInvariantError, list_failures, list_queue
from .components.source_collector import collect, get_source, list_sources
from .config import get_settings
from .contracts import (
    Critique,
    ExperimentJob,
    FailureRecord,
    Hypothesis,
    MechanismRecord,
    RuleSpecRecord,
    Source,
    SourceIn,
)
from .db import apply_schema
from .integrity import ProtocolSpec

__all__ = ["app", "router"]

logger = logging.getLogger("layer1.api")

#: The schema lives next to the package rather than inside it, so it stays
#: plain reviewable SQL.  It is resolved once at import time: a boot that
#: picked a different file depending on the working directory is exactly the
#: drift this engine cannot afford.
SCHEMA_PATH = Path(__file__).resolve().parents[1] / "db" / "schema.sql"
EVIDENCE_SCHEMA_PATH = Path(__file__).resolve().parents[1] / "db" / "schema_evidence_ledger.sql"
MARKET_DATA_SCHEMA_PATH = Path(__file__).resolve().parents[1] / "db" / "schema_market_data.sql"
LITERATURE_SCHEMA_PATH = Path(__file__).resolve().parents[1] / "db" / "schema_literature.sql"
LAYER3_SCHEMA_PATH = Path(__file__).resolve().parents[1] / "db" / "schema_layer3.sql"

#: How far back to look for the failure row a FAIL verdict just wrote.  The
#: verdict route does not receive that row, so the newest match is the only
#: handle the caller has; a bounded window keeps that lookup honest.
_FAILURE_LOOKBACK = 200


# ---------------------------------------------------------------------
# Request DTOs
#
# Request bodies are modelled here rather than in ``contracts.py`` because
# they are an HTTP concern: they carry transport-level bounds.  They only
# narrow the component signatures (limits, non-empty ids), never widen them,
# so no request can reach a component with arguments its own signature did
# not sanction.
# ---------------------------------------------------------------------


class ExtractRequest(BaseModel):
    """Body of ``POST /research/extract``."""

    model_config = ConfigDict(extra="forbid")

    source_id: str = Field(min_length=1)
    max_mechanisms: int = Field(default=8, ge=1, le=32)


class GenerateRequest(BaseModel):
    """Body of ``POST /hypotheses/generate``."""

    model_config = ConfigDict(extra="forbid")

    mechanism_id: str = Field(min_length=1)
    count: int = Field(default=5, ge=1, le=50)


class MarketDataImportRequest(BaseModel):
    """Caller-supplied, versioned OHLCV CSV for research discovery."""

    model_config = ConfigDict(extra="forbid")

    dataset_version: str = Field(min_length=1, max_length=128)
    provider: str = Field(min_length=1, max_length=128)
    source_uri: str = Field(min_length=1, max_length=2048)
    timeframe_seconds: int = Field(ge=1, le=31_536_000)
    csv_content: str = Field(min_length=1, max_length=20 * 1024 * 1024)
    detect_after_import: bool = True
    anomaly_window: int = Field(default=60, ge=5, le=10_000)
    anomaly_z_threshold: float = Field(default=4.5, ge=1, le=20)


class L3SeriesRequest(BaseModel):
    """Provider-neutral time-series metadata; source_uri is never fetched."""

    model_config = ConfigDict(extra="forbid")

    series_id: str = Field(min_length=1, max_length=128)
    provider: str = Field(min_length=1, max_length=128)
    source_uri: str = Field(min_length=1, max_length=2048)
    time_convention: Literal["bar_start", "bar_end", "event_time"]
    adjustment_basis: Literal["raw", "split_adjusted", "total_return_adjusted", "unknown"]
    schema_version: str = Field(min_length=1, max_length=64)


class L3ObservationBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    observations: list[BarObservation] = Field(min_length=1, max_length=10_000)


class L3SnapshotRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    series_id: str = Field(min_length=1, max_length=128)
    range_start: datetime
    range_end: datetime
    as_of: datetime
    timeframe_seconds: int = Field(ge=1, le=31_536_000)
    instruments: list[str] | None = Field(default=None, min_length=1, max_length=1000)
    universe_id: str | None = Field(default=None, min_length=1, max_length=256)
    policy: QualityPolicy


class LiteratureFeedRequest(BaseModel):
    """Administrator-configured RSS/Atom feed."""

    model_config = ConfigDict(extra="forbid")

    feed_url: str = Field(min_length=1, max_length=2048)
    label: str = Field(min_length=1, max_length=200)
    poll_interval_seconds: int = Field(default=3600, ge=60, le=86400)


class LiteratureFeedToggleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool


class AnomalyDraftRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    count: int = Field(default=3, ge=1, le=5)


class AnomalyDetectRequest(BaseModel):
    """Deterministic trailing-window anomaly detector parameters."""

    model_config = ConfigDict(extra="forbid")

    window: int = Field(default=60, ge=5, le=10_000)
    z_threshold: float = Field(default=4.5, ge=1, le=20)


class CritiqueRequest(BaseModel):
    """Protocol required by the deterministic admission gate.

    The protocol is audited and persisted before invoking the critic. An
    omitted protocol is recorded as incomplete and the request is refused.
    """

    model_config = ConfigDict(extra="forbid")

    protocol: ProtocolSpec | None = None


class CritiqueResponse(BaseModel):
    """Body of ``POST /hypotheses/{id}/critique``.

    Verdict and consequence travel together on purpose: a caller seeing FAIL
    must be able to tell that the hypothesis was *recorded as a failure*
    rather than silently dropped, and a caller seeing PASS must hold the job
    id it must come back for.
    """

    model_config = ConfigDict(extra="forbid")

    critique: Critique
    queued_experiment_id: str | None = None
    failure_id: int | None = None


# ---------------------------------------------------------------------
# Lifespan
# ---------------------------------------------------------------------


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Apply the Layer 1 schemas on boot, then serve.

    The migrations are idempotent and ordered: the core schema creates the
    research and queue tables, the evidence migration installs the durable
    integrity gate, the market-data migration installs immutable dataset and
    anomaly records, the literature migration installs scheduled feed state,
    and the Layer 3 migration installs bitemporal observation/snapshot storage.
    Required additive migrations fail startup if missing;
    a service must not appear healthy while a feature's persistence contract is
    absent. The core schema may be provisioned out of band.
    """
    if SCHEMA_PATH.exists():
        apply_schema(SCHEMA_PATH.read_text(encoding="utf-8"))
        logger.info("applied schema from %s", SCHEMA_PATH)
    else:
        logger.warning(
            "schema file %s not found; assuming the core database is provisioned",
            SCHEMA_PATH,
        )

    for required_schema in (
        EVIDENCE_SCHEMA_PATH,
        MARKET_DATA_SCHEMA_PATH,
        LITERATURE_SCHEMA_PATH,
        LAYER3_SCHEMA_PATH,
    ):
        if not required_schema.exists():
            raise RuntimeError(f"required Layer 1 schema is missing: {required_schema}")
        apply_schema(required_schema.read_text(encoding="utf-8"))
        logger.info("applied schema from %s", required_schema)

    literature_task: asyncio.Task | None = None
    if literature.allowed_feed_hosts():
        literature_task = asyncio.create_task(
            literature.run_worker(), name="layer1-literature-poller"
        )
    try:
        yield
    finally:
        if literature_task is not None:
            literature_task.cancel()
            try:
                await literature_task
            except asyncio.CancelledError:
                pass


app = FastAPI(
    title="MoonBot Layer 1 Research Engine",
    version="1.0.0",
    description=(
        "Layer 1 is a RESEARCH ENGINE ONLY. It ingests evidence, extracts "
        "mechanisms, generates falsifiable hypotheses, formalizes them into "
        "machine-readable rule specs, criticizes them, and queues survivors "
        "for Layer 2.\n\n"
        "It does NOT trade, place or manage orders, hold positions, connect "
        "to any exchange or broker, fetch live market data, or run backtests. "
        "It can ingest caller-supplied historical OHLCV CSV and allowlisted "
        "RSS/Atom literature feeds for research discovery. "
        "Layer 1 holds no opinion about what is profitable -- there is no "
        "expected-return field anywhere in its contracts. Deciding whether a "
        "hypothesis makes money is Layer 2's work, and Layer 2's only input "
        "from this service is GET /experiments/queue."
    ),
    lifespan=lifespan,
)

# A local Layer 2 or a notebook calls this from a different origin.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

router = APIRouter()
app.include_router(router)


# ---------------------------------------------------------------------
# Error handling
# ---------------------------------------------------------------------

_HIDDEN_DETAIL = "internal server error"


@app.exception_handler(RequestValidationError)
async def _on_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    """Keep a malformed request a 422.

    ``RequestValidationError`` subclasses ``ValueError``, so the handler
    below would otherwise swallow it and report a 400 for the client's own
    bad JSON.  Only location, message and type are echoed: the offending
    input may contain submitted research text, and a validation error is not
    a reason to reflect it back.
    """
    problems = [
        {
            "loc": list(err.get("loc", ())),
            "msg": str(err.get("msg", "")),
            "type": str(err.get("type", "")),
        }
        for err in exc.errors()
    ]
    return JSONResponse(
        status_code=422,  # literal: starlette's named constant for this is deprecated
        content={"detail": problems},
    )


@app.exception_handler(ValueError)
async def _on_value_error(request: Request, exc: ValueError) -> JSONResponse:
    """A component rejected the request's content -- a client-side problem."""
    return JSONResponse(
        status_code=status.HTTP_400_BAD_REQUEST,
        content={"detail": str(exc)},
    )


@app.exception_handler(QueueInvariantError)
async def _on_queue_invariant(request: Request, exc: QueueInvariantError) -> JSONResponse:
    """A deterministic admission invariant refused a queue write."""
    logger.info("queue admission refused on %s: %s", request.url.path, exc)
    return JSONResponse(
        status_code=status.HTTP_409_CONFLICT,
        content={"detail": str(exc)},
    )


@app.exception_handler(llm.LLMError)
async def _on_llm_error(request: Request, exc: llm.LLMError) -> JSONResponse:
    """The upstream model was unreachable or returned unusable output.

    502 rather than 500: the request was well formed and Layer 1 is what
    could not satisfy it.  The detail is operator-facing and describes a
    provider fault, never a client one.
    """
    logger.warning("LLM failure on %s: %s", request.url.path, exc)
    return JSONResponse(
        status_code=status.HTTP_502_BAD_GATEWAY,
        content={"detail": f"upstream model failure: {exc}"},
    )


@app.exception_handler(KeyError)
async def _on_key_error(request: Request, exc: KeyError) -> JSONResponse:
    """A lookup named something that does not exist."""
    logger.info("KeyError on %s: %s", request.url.path, exc)
    return JSONResponse(
        status_code=status.HTTP_404_NOT_FOUND,
        content={"detail": f"not found: {exc}"},
    )


@app.exception_handler(Exception)
async def _on_unexpected(request: Request, exc: Exception) -> JSONResponse:
    """Last resort: log the traceback, return nothing useful to the client.

    The traceback goes to the server log and never to the response -- a stack
    trace carries file paths, SQL fragments and possibly submitted content,
    none of which a client should receive.  The client gets a fixed string
    and can quote the path when reporting the problem.
    """
    logger.exception("unhandled error on %s %s", request.method, request.url.path)
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={"detail": _HIDDEN_DETAIL},
    )


def _require_admin_key(provided: str | None) -> None:
    expected = get_settings().admin_api_key
    if not expected:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="administrative API operations are disabled until L1_ADMIN_API_KEY is configured",
        )
    if not provided or not hmac.compare_digest(provided, expected):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="invalid administrative key"
        )


def _latest_failure_id(hypothesis_id: str, failure_type: str) -> int | None:
    """Newest recorded failure for this hypothesis, or None.

    ``apply_verdict`` returns only the queued job, so on a FAIL the row it
    just wrote is unreachable through that return value.  Reading it back
    here keeps the component contract narrow instead of widening it for one
    caller's convenience.
    """
    matches = [
        failure
        for failure in list_failures(failure_type=failure_type, limit=_FAILURE_LOOKBACK)
        if failure.hypothesis_id == hypothesis_id
    ]
    if not matches:
        return None
    return max(matches, key=lambda f: f.created_at).failure_id


# ---------------------------------------------------------------------
# Sources
# ---------------------------------------------------------------------


@router.post(
    "/sources",
    response_model=Source,
    status_code=status.HTTP_201_CREATED,
    summary="Ingest a research source",
)
async def post_source(
    body: SourceIn,
    x_admin_key: Annotated[str | None, Header(alias="X-Admin-Key")] = None,
) -> Source:
    """Store a piece of research evidence (note, article, PDF text, code
    repository, transcript) and return the immutable stored record with its
    assigned ``source_id`` and content hash.

    This is the entry point of the whole engine: nothing downstream exists
    until evidence has been ingested.
    """
    _require_admin_key(x_admin_key)
    return collect(body)


@router.get("/sources", response_model=list[Source], summary="List stored sources")
async def get_sources(
    x_admin_key: Annotated[str | None, Header(alias="X-Admin-Key")] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
) -> list[Source]:
    """Return the most recently ingested sources, newest first."""
    _require_admin_key(x_admin_key)
    return list_sources(limit=limit)


@router.post("/literature/feeds", summary="Register an allowlisted RSS/Atom literature feed")
async def post_literature_feed(
    body: LiteratureFeedRequest,
    x_admin_key: Annotated[str | None, Header(alias="X-Admin-Key")] = None,
) -> dict[str, Any]:
    _require_admin_key(x_admin_key)
    return literature.register_feed(
        body.feed_url,
        body.label,
        poll_interval_seconds=body.poll_interval_seconds,
    )


@router.get("/literature/feeds", summary="List configured literature feeds")
async def get_literature_feeds(
    x_admin_key: Annotated[str | None, Header(alias="X-Admin-Key")] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> list[dict[str, Any]]:
    _require_admin_key(x_admin_key)
    return literature.list_feeds(limit=limit)


@router.patch("/literature/feeds/{feed_id}", summary="Pause or resume a literature feed")
async def patch_literature_feed(
    feed_id: str,
    body: LiteratureFeedToggleRequest,
    x_admin_key: Annotated[str | None, Header(alias="X-Admin-Key")] = None,
) -> dict[str, Any]:
    _require_admin_key(x_admin_key)
    return literature.set_feed_enabled(feed_id, body.enabled)


@router.post("/literature/poll", summary="Poll currently due allowlisted feeds now")
async def post_literature_poll(
    x_admin_key: Annotated[str | None, Header(alias="X-Admin-Key")] = None,
    max_feeds: Annotated[int, Query(ge=1, le=32)] = 4,
) -> list[dict[str, Any]]:
    _require_admin_key(x_admin_key)
    return [asdict(result) for result in literature.poll_due(max_feeds=max_feeds)]


@router.post(
    "/market-data/import",
    summary="Import a versioned OHLCV CSV for research",
)
async def post_market_data_import(
    body: MarketDataImportRequest,
    x_admin_key: Annotated[str | None, Header(alias="X-Admin-Key")] = None,
) -> dict[str, Any]:
    """Persist operator-supplied historical OHLCV bars.

    `source_uri` is provenance metadata only: this route never fetches it and
    does not connect to an exchange or broker. Reusing a dataset version with
    changed data or metadata is refused. Detection runs automatically unless
    explicitly disabled in the request.
    """
    _require_admin_key(x_admin_key)
    result = market_data.import_ohlcv_csv(
        body.dataset_version,
        body.csv_content,
        provider=body.provider,
        source_uri=body.source_uri,
        timeframe_seconds=body.timeframe_seconds,
    )
    anomaly_report = (
        market_data.detect_anomalies(
            result.dataset_version,
            window=body.anomaly_window,
            z_threshold=body.anomaly_z_threshold,
        )
        if body.detect_after_import
        else None
    )
    return {
        "dataset": asdict(result),
        "anomaly_report": asdict(anomaly_report) if anomaly_report is not None else None,
    }


@router.post(
    "/market-data/{dataset_version}/anomalies/detect",
    summary="Detect trailing return and volume outliers",
)
async def post_market_data_anomalies(
    dataset_version: str,
    body: AnomalyDetectRequest,
    x_admin_key: Annotated[str | None, Header(alias="X-Admin-Key")] = None,
) -> dict[str, Any]:
    """Run the deterministic, prior-bars-only anomaly detector."""
    _require_admin_key(x_admin_key)
    return asdict(
        market_data.detect_anomalies(
            dataset_version,
            window=body.window,
            z_threshold=body.z_threshold,
        )
    )


@router.get("/market-data/anomalies", summary="List stored market-data anomalies")
async def get_market_data_anomalies(
    x_admin_key: Annotated[str | None, Header(alias="X-Admin-Key")] = None,
    dataset_version: Annotated[str | None, Query(min_length=1)] = None,
    instrument: Annotated[str | None, Query(min_length=1)] = None,
    limit: Annotated[int, Query(ge=1, le=1000)] = 100,
) -> list[dict[str, Any]]:
    """Read anomaly records with their dataset, detector and configuration lineage."""
    _require_admin_key(x_admin_key)
    return market_data.list_anomalies(
        dataset_version=dataset_version,
        instrument=instrument,
        limit=limit,
    )


@router.post(
    "/market-data/anomalies/{anomaly_id}/research-draft",
    summary="Generate an integrity-blocked hypothesis draft from an anomaly",
    responses={409: {"description": "Anomaly task is already running or terminally failed"}},
)
async def post_anomaly_research_draft(
    anomaly_id: str,
    body: AnomalyDraftRequest,
    x_admin_key: Annotated[str | None, Header(alias="X-Admin-Key")] = None,
) -> dict[str, Any]:
    """Turn a detected deviation into a persisted, non-queueable research draft.

    The standard evidence/mechanism/hypothesis pipeline runs with no protocol;
    candidates therefore cannot cross the deterministic integrity gate.
    """
    _require_admin_key(x_admin_key)
    try:
        return await asyncio.to_thread(
            discovery.draft_from_anomaly,
            anomaly_id,
            count=body.count,
        )
    except market_data.MarketDataInputError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except discovery.AnomalyTaskBusy as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except discovery.AnomalyTaskError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/l3/series", summary="Register immutable provider-neutral L3 series metadata")
async def post_l3_series(
    body: L3SeriesRequest,
    x_admin_key: Annotated[str | None, Header(alias="X-Admin-Key")] = None,
) -> dict[str, Any]:
    _require_admin_key(x_admin_key)
    try:
        return create_series(SeriesInput(**body.model_dump()))
    except DataQualityInputError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/l3/series/{series_id}/observations", summary="Append bitemporal L3 observations")
async def post_l3_observations(
    series_id: str,
    body: L3ObservationBatch,
    x_admin_key: Annotated[str | None, Header(alias="X-Admin-Key")] = None,
) -> dict[str, int]:
    """Accept upstream history/live batches; no provider endpoint is fetched."""
    _require_admin_key(x_admin_key)
    try:
        return append_observations(series_id, body.observations)
    except DataQualityInputError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post(
    "/l3/series/{series_id}/corporate-actions", summary="Append a versioned corporate action"
)
async def post_l3_corporate_action(
    series_id: str,
    body: CorporateActionIn,
    x_admin_key: Annotated[str | None, Header(alias="X-Admin-Key")] = None,
) -> dict[str, bool]:
    _require_admin_key(x_admin_key)
    try:
        inserted = record_corporate_action(series_id, body)
    except DataQualityInputError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"inserted": inserted}


@router.post("/l3/universe-membership", summary="Append PIT universe-membership history")
async def post_l3_universe_membership(
    body: UniverseMembershipIn,
    x_admin_key: Annotated[str | None, Header(alias="X-Admin-Key")] = None,
) -> dict[str, bool]:
    _require_admin_key(x_admin_key)
    try:
        inserted = record_universe_membership(body)
    except DataQualityInputError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"inserted": inserted}


@router.post("/l3/snapshots", summary="Build an immutable as-known snapshot and quality report")
async def post_l3_snapshot(
    body: L3SnapshotRequest,
    x_admin_key: Annotated[str | None, Header(alias="X-Admin-Key")] = None,
) -> dict[str, Any]:
    _require_admin_key(x_admin_key)
    try:
        result = build_point_in_time_snapshot(
            series_id=body.series_id,
            range_start=body.range_start,
            range_end=body.range_end,
            as_of=body.as_of,
            timeframe_seconds=body.timeframe_seconds,
            policy=body.policy,
            instruments=body.instruments,
            universe_id=body.universe_id,
        )
    except DataQualityInputError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {
        "snapshot_id": result.snapshot_id,
        "series_id": result.series_id,
        "as_of": result.as_of,
        "observations": result.observations,
        "content_sha256": result.content_sha256,
        "quality": result.quality.model_dump(mode="json"),
        "manifest": result.manifest,
    }


@router.get(
    "/sources/{source_id}",
    response_model=Source,
    summary="Fetch one source",
    responses={404: {"description": "No source with that id"}},
)
async def get_source_by_id(
    source_id: str,
    x_admin_key: Annotated[str | None, Header(alias="X-Admin-Key")] = None,
) -> Source:
    """Return one stored source by id, or 404 if it was never ingested."""
    _require_admin_key(x_admin_key)
    source = get_source(source_id)
    if source is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"no source with id {source_id!r}",
        )
    return source


# ---------------------------------------------------------------------
# Mechanisms
# ---------------------------------------------------------------------


@router.post(
    "/research/extract",
    response_model=list[MechanismRecord],
    summary="Extract economic mechanisms from a source",
)
async def post_extract(
    body: ExtractRequest,
    x_admin_key: Annotated[str | None, Header(alias="X-Admin-Key")] = None,
) -> list[MechanismRecord]:
    """Read one ingested source and return the economic mechanisms it states
    or implies -- the causal stories that could later become falsifiable
    claims.  A mechanism is not a signal and carries no profitability
    expectation.
    """
    _require_admin_key(x_admin_key)
    return extract(body.source_id, max_mechanisms=body.max_mechanisms)


@router.get("/mechanisms", response_model=list[MechanismRecord], summary="List mechanisms")
async def get_mechanisms(
    x_admin_key: Annotated[str | None, Header(alias="X-Admin-Key")] = None,
    source_id: Annotated[str | None, Query(min_length=1)] = None,
) -> list[MechanismRecord]:
    """Return stored mechanisms, optionally narrowed to a single source."""
    _require_admin_key(x_admin_key)
    return list_mechanisms(source_id=source_id)


# ---------------------------------------------------------------------
# Hypotheses
# ---------------------------------------------------------------------


@router.post(
    "/hypotheses/generate",
    response_model=list[Hypothesis],
    summary="Generate falsifiable hypotheses from a mechanism",
)
async def post_generate(
    body: GenerateRequest,
    x_admin_key: Annotated[str | None, Header(alias="X-Admin-Key")] = None,
) -> list[Hypothesis]:
    """Turn one mechanism into candidate hypotheses.

    Each states what must be observed and carries the refuting observation,
    so it can be killed by evidence instead of defended by argument.  Nothing
    here asserts that a hypothesis is true, tradable or profitable.
    """
    _require_admin_key(x_admin_key)
    return generate(body.mechanism_id, count=body.count)


@router.get("/hypotheses", response_model=list[Hypothesis], summary="List hypotheses")
async def get_hypotheses(
    x_admin_key: Annotated[str | None, Header(alias="X-Admin-Key")] = None,
    status_filter: Annotated[str | None, Query(alias="status", min_length=1)] = None,
    limit: Annotated[int, Query(ge=1, le=1000)] = 100,
) -> list[Hypothesis]:
    """Return stored hypotheses, optionally filtered by lifecycle status
    (``proposed``, ``critiqued``, ``rejected``, ``formalized``, ``queued``).

    The query parameter is spelled ``status`` for the caller; the handler
    renames it because ``status`` is the name of a Starlette response object
    in this module's namespace.
    """
    _require_admin_key(x_admin_key)
    return list_hypotheses(status=status_filter, limit=limit)


@router.get(
    "/hypotheses/{hypothesis_id}",
    response_model=Hypothesis,
    summary="Fetch one hypothesis",
    responses={404: {"description": "No hypothesis with that id"}},
)
async def get_hypothesis_by_id(
    hypothesis_id: str,
    x_admin_key: Annotated[str | None, Header(alias="X-Admin-Key")] = None,
) -> Hypothesis:
    """Return one hypothesis by id, or 404 if it does not exist."""
    _require_admin_key(x_admin_key)
    hypothesis = get_hypothesis(hypothesis_id)
    if hypothesis is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"no hypothesis with id {hypothesis_id!r}",
        )
    return hypothesis


@router.post(
    "/hypotheses/{hypothesis_id}/formalize",
    response_model=RuleSpecRecord,
    summary="Formalize a hypothesis into a rule spec",
    responses={404: {"description": "No hypothesis with that id"}},
)
async def post_formalize(
    hypothesis_id: str,
    x_admin_key: Annotated[str | None, Header(alias="X-Admin-Key")] = None,
) -> RuleSpecRecord:
    """Render one hypothesis into the machine-readable rule spec Layer 2
    consumes: market block, feature set, signal condition, horizon, and the
    explicit null that would refute it.

    The spec has no field for an expected return, so a profitability target
    is unrepresentable rather than merely discouraged.  Formalizing an
    already-formalized hypothesis produces a new immutable version.
    """
    _require_admin_key(x_admin_key)
    return formalize(hypothesis_id)


@router.post(
    "/hypotheses/{hypothesis_id}/critique",
    response_model=CritiqueResponse,
    summary="Critique a formalized hypothesis and act on the verdict",
    responses={
        404: {"description": "No hypothesis with that id"},
        409: {"description": "Integrity protocol is incomplete or failed"},
    },
)
async def post_critique(
    hypothesis_id: str,
    body: CritiqueRequest | None = None,
    x_admin_key: Annotated[str | None, Header(alias="X-Admin-Key")] = None,
) -> CritiqueResponse:
    """Audit the declared protocol, then critique and apply the verdict.

    The hypothesis must already be formalized. The deterministic integrity
    audit is persisted before the critic is called; a missing, incomplete or
    failed protocol returns 409 and cannot invoke the LLM or enqueue anything.
    PASS enqueues an experiment for Layer 2. FAIL records a typed failure.
    """
    _require_admin_key(x_admin_key)
    audit = integrity.audit(
        hypothesis_id,
        protocol=body.protocol if body is not None else None,
    )
    if audit.status != "pass":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "reason": "latest integrity audit must pass before critique can enqueue",
                "integrity_audit": audit.model_dump(mode="json"),
            },
        )

    verdict = critique(hypothesis_id)
    job = apply_verdict(verdict)
    return CritiqueResponse(
        critique=verdict,
        queued_experiment_id=job.experiment_id if job is not None else None,
        failure_id=(
            None
            if job is not None or verdict.failure_type is None
            else _latest_failure_id(hypothesis_id, verdict.failure_type)
        ),
    )


# ---------------------------------------------------------------------
# Queue and failures
# ---------------------------------------------------------------------


@router.get(
    "/experiments/queue",
    response_model=list[ExperimentJob],
    summary="Layer 2 consumption endpoint: the formalized experiment queue",
)
async def get_queue(
    x_admin_key: Annotated[str | None, Header(alias="X-Admin-Key")] = None,
    status_filter: Annotated[str | None, Query(alias="status", min_length=1)] = None,
    limit: Annotated[int, Query(ge=1, le=1000)] = 100,
) -> list[ExperimentJob]:
    """Return the experiments Layer 1 has admitted, optionally filtered by
    status (``queued``, ``claimed``, ``completed``).

    This is the ONLY handoff point to Layer 2, and every row is
    self-contained: provenance is joined in so Layer 2 needs no second call.
    For each job Layer 2 must:

      * treat ``experiment_id`` as the idempotency key and never run one
        twice, even if it re-reads the queue;
      * build features from ``feature_set`` only, against the snapshot named
        by ``data_version``, and refuse to proceed if that version is
        unavailable rather than substituting a newer one;
      * execute ``rule_spec`` verbatim.  It is an immutable versioned
        contract (``rule_version`` / ``version_id``) already sealed with
        ``research_id``, so Layer 2 does not reinterpret, retune or extend
        it;
      * test the hypothesis's ``null`` alongside the signal -- a job that
        measures only the promising side has measured nothing;
      * record the terminal outcome and move the row through ``claimed`` to
        ``completed``.  Layer 1 does not decide what any result means.

    Layer 2 -- not this service -- owns market data, simulation and every
    trading concern.  Nothing here reports a performance figure, because
    Layer 1 has none to report.
    """
    _require_admin_key(x_admin_key)
    return list_queue(status=status_filter, limit=limit)


@router.get("/failures", response_model=list[FailureRecord], summary="List recorded failures")
async def get_failures(
    x_admin_key: Annotated[str | None, Header(alias="X-Admin-Key")] = None,
    failure_type: Annotated[str | None, Query(min_length=1)] = None,
    limit: Annotated[int, Query(ge=1, le=1000)] = 100,
) -> list[FailureRecord]:
    """Return hypotheses that were rejected, optionally filtered by
    ``failure_type``.

    This is the engine's negative memory: a typed record of *why* a
    hypothesis died, so a later generation does not re-propose it.  Rows are
    append-only.
    """
    _require_admin_key(x_admin_key)
    return list_failures(failure_type=failure_type, limit=limit)


# ---------------------------------------------------------------------
# Health
# ---------------------------------------------------------------------


@router.get("/health", summary="Liveness, and the boundary restated")
async def get_health() -> dict[str, Any]:
    """Report that the service is up, and restate what it is not.

    ``trading: false`` is a standing declaration, not a status flag: no code
    path in this service can place an order.
    """
    return {"status": "ok", "layer": "layer1", "trading": False}
