"""Integration coverage for idempotent anomaly-to-hypothesis drafts."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from layer1 import db, discovery, market_data


def _anomaly_id(version: str) -> str:
    report = market_data.detect_anomalies(version, window=5, z_threshold=4.0)
    assert report.anomalies_detected > 0
    rows = market_data.list_anomalies(dataset_version=version)
    return rows[0]["anomaly_id"]


def test_anomaly_draft_is_idempotent_and_never_queues(dataset_version, monkeypatch):
    version, _, _ = dataset_version
    anomaly_id = _anomaly_id(version)
    calls = []
    monkeypatch.setattr(
        discovery,
        "get_settings",
        lambda: SimpleNamespace(prompt_version="unit-prompt"),
    )

    def fake_pipeline(source_in, **kwargs):
        calls.append(kwargs)
        return SimpleNamespace(
            queued=[],
            claim_ids=["CLAIM_test"],
            mechanisms=[SimpleNamespace(mechanism_id="MECH_test")],
            hypothesis_ids=["H_test"],
            rejected=[],
            integrity_blocked=["H_test"],
            audits={"H_test": "incomplete"},
            summary=lambda: {"queued": 0, "integrity_blocked": 1},
        )

    monkeypatch.setattr(discovery, "run_pipeline", fake_pipeline)

    first = discovery.draft_from_anomaly(anomaly_id, count=2)
    second = discovery.draft_from_anomaly(anomaly_id, count=2)

    assert first["status"] == "completed"
    assert first["integrity_blocked"] == ["H_test"]
    assert first["source_id"]
    assert second == first
    assert len(calls) == 1
    assert calls[0]["protocols"] is None
    assert calls[0]["require_integrity"] is True


def test_failed_anomaly_draft_is_persisted_and_not_replayed(dataset_version, monkeypatch):
    version, _, _ = dataset_version
    anomaly_id = _anomaly_id(version)
    monkeypatch.setattr(
        discovery,
        "get_settings",
        lambda: SimpleNamespace(prompt_version="unit-failure"),
    )
    monkeypatch.setattr(
        discovery,
        "run_pipeline",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("simulated interruption")),
    )

    with pytest.raises(discovery.AnomalyTaskError, match="RuntimeError"):
        discovery.draft_from_anomaly(anomaly_id)

    with pytest.raises(discovery.AnomalyTaskError, match="previously failed"):
        discovery.draft_from_anomaly(anomaly_id)

    with db.tx() as cur:
        cur.execute(
            "SELECT status, failure_code FROM anomaly_research_tasks "
            "WHERE anomaly_id = %s AND prompt_version = %s",
            (anomaly_id, "unit-failure"),
        )
        row = cur.fetchone()
    assert row["status"] == "failed"
    assert row["failure_code"] == "RuntimeError"
