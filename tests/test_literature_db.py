"""Database integration tests for feed leases, deduplication and source linkage."""

from __future__ import annotations

import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from layer1 import db, literature

ROOT = Path(__file__).resolve().parents[1]
_RSS = b"""<rss version='2.0'><channel><item>
<title>Liquidity paper</title><link>https://papers.example.org/liquidity</link>
<description>Order book depth and information arrival.</description>
</item></channel></rss>"""


@pytest.fixture
def configured_feed(monkeypatch):
    for filename in (
        "schema.sql",
        "schema_evidence_ledger.sql",
        "schema_market_data.sql",
        "schema_literature.sql",
        "schema_layer3.sql",
    ):
        db.apply_schema((ROOT / "db" / filename).read_text(encoding="utf-8"))
    monkeypatch.setattr(
        literature,
        "get_settings",
        lambda: SimpleNamespace(
            literature_feed_allowlist="feeds.example.org",
            literature_max_feeds_per_cycle=4,
            literature_poll_interval_s=15,
        ),
    )
    label = f"feed-test-{uuid.uuid4().hex}"
    result = literature.register_feed(
        "https://feeds.example.org/research.xml",
        label,
        poll_interval_seconds=3600,
    )
    try:
        yield result
    finally:
        with db.tx() as cur:
            cur.execute(
                "SELECT source_id FROM literature_items WHERE feed_id = %s",
                (result["feed_id"],),
            )
            source_ids = [row["source_id"] for row in cur.fetchall()]
            cur.execute("DELETE FROM literature_items WHERE feed_id = %s", (result["feed_id"],))
            cur.execute("DELETE FROM literature_feeds WHERE feed_id = %s", (result["feed_id"],))
            if source_ids:
                cur.execute("DELETE FROM sources WHERE source_id = ANY(%s)", (source_ids,))


def test_feed_poll_is_idempotent_and_creates_immutable_source(configured_feed, monkeypatch):
    monkeypatch.setattr(
        literature,
        "_request_feed",
        lambda feed: (200, _RSS, '"etag-1"', None),
    )
    first = literature.poll_due(max_feeds=1)
    assert first[0].outcome == "success"
    assert first[0].entries_added == 1

    with db.tx() as cur:
        cur.execute(
            "UPDATE literature_feeds SET next_poll_at = now() WHERE feed_id = %s",
            (configured_feed["feed_id"],),
        )
    second = literature.poll_due(max_feeds=1)

    assert second[0].entries_seen == 1
    assert second[0].entries_added == 0
    with db.tx() as cur:
        cur.execute(
            "SELECT source_id, title FROM literature_items WHERE feed_id = %s",
            (configured_feed["feed_id"],),
        )
        row = cur.fetchone()
        assert row["title"] == "Liquidity paper"
        cur.execute("SELECT content FROM sources WHERE source_id = %s", (row["source_id"],))
        assert "unverified source material" in cur.fetchone()["content"]


def test_feed_registration_pause_and_resume(configured_feed):
    paused = literature.set_feed_enabled(configured_feed["feed_id"], False)
    resumed = literature.set_feed_enabled(configured_feed["feed_id"], True)

    assert paused["enabled"] is False
    assert resumed["enabled"] is True
