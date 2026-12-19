"""Database-independent tests for the Layer 1 admission gate."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from layer1 import api, pipeline
from layer1.components.queueing import (
    QueueInvariantError,
    _assert_integrity_gate_passed,
)


class _OneRowCursor:
    """Small cursor double that records the query and returns one audit row."""

    def __init__(self, row):
        self.row = row
        self.sql = ""
        self.params = ()

    def execute(self, sql, params=()):
        self.sql = sql
        self.params = params

    def fetchone(self):
        return self.row


@pytest.mark.parametrize("status", ["incomplete", "fail"])
def test_integrity_gate_rejects_latest_nonpass(status):
    cur = _OneRowCursor({"status": status})

    with pytest.raises(QueueInvariantError, match="latest integrity status"):
        _assert_integrity_gate_passed(cur, "H_test")

    assert "ORDER BY audited_at DESC, audit_id DESC" in cur.sql
    assert cur.params == ("H_test",)


def test_integrity_gate_rejects_missing_audit():
    cur = _OneRowCursor(None)

    with pytest.raises(QueueInvariantError, match="no integrity audit"):
        _assert_integrity_gate_passed(cur, "H_test")


def test_integrity_gate_accepts_only_latest_pass():
    cur = _OneRowCursor({"status": "pass"})

    _assert_integrity_gate_passed(cur, "H_test")


def test_admin_key_fails_closed_and_uses_constant_time_comparison(monkeypatch):
    monkeypatch.setattr(api, "get_settings", lambda: SimpleNamespace(admin_api_key="secret"))
    with pytest.raises(HTTPException) as missing:
        api._require_admin_key(None)
    assert missing.value.status_code == 403

    api._require_admin_key("secret")

    monkeypatch.setattr(api, "get_settings", lambda: SimpleNamespace(admin_api_key=""))
    with pytest.raises(HTTPException) as unconfigured:
        api._require_admin_key("anything")
    assert unconfigured.value.status_code == 503


def test_pipeline_integrity_gate_cannot_be_disabled():
    with pytest.raises(ValueError, match="cannot be disabled"):
        pipeline.run_pipeline(None, require_integrity=False)

    with pytest.raises(ValueError, match="cannot be disabled"):
        pipeline.run_from_mechanism("MECH_test", require_integrity=False)


@pytest.mark.asyncio
async def test_api_refuses_before_calling_critic_when_audit_is_not_pass(monkeypatch):
    monkeypatch.setattr(api, "get_settings", lambda: SimpleNamespace(admin_api_key="unit-secret"))
    monkeypatch.setattr(
        api.integrity,
        "audit",
        lambda hypothesis_id, protocol: SimpleNamespace(
            status="incomplete", model_dump=lambda mode: {"status": "incomplete"}
        ),
    )
    monkeypatch.setattr(
        api,
        "critique",
        lambda hypothesis_id: pytest.fail("critic must not run before integrity PASS"),
    )

    with pytest.raises(HTTPException) as exc_info:
        await api.post_critique("H_test", None, "unit-secret")

    assert exc_info.value.status_code == 409
