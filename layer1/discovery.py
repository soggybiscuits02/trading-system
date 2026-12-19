"""Explicit, idempotent research drafts from deterministic anomalies.

A draft reuses Layer 1's normal evidence -> mechanism -> hypothesis pipeline.
It intentionally supplies no experimental protocol, so the integrity gate
blocks every candidate from Layer 2. Human-supplied protocol review is a
separate action.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any
from uuid import uuid4

from . import db, market_data
from .components import source_collector
from .config import get_settings
from .contracts import SourceIn
from .pipeline import run_pipeline

__all__ = ["AnomalyTaskBusy", "AnomalyTaskError", "draft_from_anomaly"]

LEASE_SECONDS = 7200


class AnomalyTaskError(RuntimeError):
    """A research-draft task is already complete or failed."""


class AnomalyTaskBusy(AnomalyTaskError):
    """Another worker currently owns this anomaly/prompt/config task."""


def _config_hash(count: int, prompt_version: str) -> str:
    config = json.dumps(
        {
            "count": count,
            "max_mechanisms": 1,
            "prompt_version": prompt_version,
            "protocol": None,
            "version": 1,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(config.encode("utf-8")).hexdigest()


def _claim(anomaly_id: str, prompt_version: str, config_hash: str) -> dict[str, Any]:
    token = uuid4().hex
    with db.tx() as cur:
        cur.execute(
            """
            INSERT INTO anomaly_research_tasks
                (task_id, anomaly_id, prompt_version, config_sha256, status,
                 lease_token, lease_until)
            VALUES (%s, %s, %s, %s, 'running', %s, now() + (%s * interval '1 second'))
            ON CONFLICT (anomaly_id, prompt_version, config_sha256) DO NOTHING
            RETURNING task_id
            """,
            (
                f"ANOMDRAFT_{uuid4().hex}",
                anomaly_id,
                prompt_version,
                config_hash,
                token,
                LEASE_SECONDS,
            ),
        )
        inserted = cur.fetchone()
        if inserted is not None:
            return {"task_id": inserted["task_id"], "lease_token": token, "cached": False}

        cur.execute(
            """
            SELECT task_id, status, source_id, result, failure_code,
                   lease_until > now() AS lease_active
            FROM anomaly_research_tasks
            WHERE anomaly_id = %s AND prompt_version = %s AND config_sha256 = %s
            FOR UPDATE
            """,
            (anomaly_id, prompt_version, config_hash),
        )
        row = cur.fetchone()
        if row is None:
            raise RuntimeError("anomaly task conflict disappeared")
        if row["status"] == "completed":
            return {"task_id": row["task_id"], "cached": True, "result": row["result"]}
        if row["status"] == "failed":
            raise AnomalyTaskError(
                f"anomaly research task {row['task_id']} previously failed "
                f"({row['failure_code'] or 'unknown'}); it was not retried to avoid duplicate artifacts"
            )
        if row["lease_active"]:
            raise AnomalyTaskBusy(f"anomaly research task {row['task_id']} is already running")

        # A crashed worker may have committed partial pipeline artifacts. Do not
        # replay a possibly non-idempotent model operation; mark it for review.
        cur.execute(
            """
            UPDATE anomaly_research_tasks
               SET status = 'failed', failure_code = 'worker_lease_expired',
                   lease_token = NULL, lease_until = NULL,
                   finished_at = now(), updated_at = now()
             WHERE task_id = %s
            """,
            (row["task_id"],),
        )
    raise AnomalyTaskError(
        f"anomaly research task {row['task_id']} expired before completion; "
        "partial artifacts require review and were not replayed"
    )


def _save_source(task_id: str, token: str, source_id: str) -> None:
    with db.tx() as cur:
        cur.execute(
            """
            UPDATE anomaly_research_tasks
               SET source_id = %s, lease_until = now() + (%s * interval '1 second'),
                   updated_at = now()
             WHERE task_id = %s AND status = 'running' AND lease_token = %s
            """,
            (source_id, LEASE_SECONDS, task_id, token),
        )
        if cur.rowcount != 1:
            raise AnomalyTaskBusy(f"anomaly research task {task_id} lost its lease")


def _finish(
    task_id: str,
    token: str,
    *,
    status: str,
    result: dict[str, Any] | None = None,
    failure_code: str | None = None,
) -> None:
    with db.tx() as cur:
        cur.execute(
            """
            UPDATE anomaly_research_tasks
               SET status = %s, result = %s, failure_code = %s,
                   lease_token = NULL, lease_until = NULL,
                   finished_at = now(), updated_at = now()
             WHERE task_id = %s AND status = 'running' AND lease_token = %s
            """,
            (
                status,
                db.Jsonb(result) if result is not None else None,
                failure_code,
                task_id,
                token,
            ),
        )
        if cur.rowcount != 1:
            raise AnomalyTaskBusy(f"anomaly research task {task_id} lost its lease")


def draft_from_anomaly(anomaly_id: str, *, count: int = 3) -> dict[str, Any]:
    """Create and persist one research draft batch from a stored anomaly.

    Calls are idempotent for an anomaly, prompt version and draft config. A
    completed call returns its stored result; failed or expired calls are not
    silently replayed because the pipeline has multiple durable write stages.
    No result can be queued: this operation always audits with protocol=None.
    """
    if isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= 5:
        raise ValueError("count must be an integer in 1..5")
    settings = get_settings()
    config_hash = _config_hash(count, settings.prompt_version)
    # Validate the referenced anomaly before creating a durable task so a
    # caller typo does not become a permanent failed task identity.
    source_in: SourceIn = market_data.anomaly_source_input(anomaly_id)
    task = _claim(anomaly_id, settings.prompt_version, config_hash)
    if task["cached"]:
        return {"task_id": task["task_id"], "status": "completed", **task["result"]}

    task_id, token = task["task_id"], task["lease_token"]
    try:
        source = source_collector.collect(source_in)
        _save_source(task_id, token, source.source_id)
        run = run_pipeline(
            source_in,
            max_mechanisms=1,
            hypotheses_per_mechanism=count,
            protocols=None,
            require_integrity=True,
        )
        if run.queued:
            raise RuntimeError("anomaly research draft unexpectedly crossed the integrity gate")
        result = {
            "source_id": source.source_id,
            "claim_ids": run.claim_ids,
            "mechanism_ids": [mechanism.mechanism_id for mechanism in run.mechanisms],
            "hypothesis_ids": run.hypothesis_ids,
            "critic_rejected": run.rejected,
            "integrity_blocked": run.integrity_blocked,
            "audit_statuses": run.audits,
            "summary": run.summary(),
        }
        _finish(task_id, token, status="completed", result=result)
        return {"task_id": task_id, "status": "completed", **result}
    except Exception as exc:
        _finish(task_id, token, status="failed", failure_code=type(exc).__name__)
        raise AnomalyTaskError(
            f"anomaly research draft {task_id} failed ({type(exc).__name__}); "
            "the durable task record contains the failure code"
        ) from exc
