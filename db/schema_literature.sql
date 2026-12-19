-- =====================================================================
-- Layer 1 -- scheduled RSS/Atom literature intake
--
-- ORDER: apply after schema.sql, schema_evidence_ledger.sql and
-- schema_market_data.sql. Polling is opt-in and restricted to an explicit
-- HTTPS hostname allowlist in deployment configuration.
-- =====================================================================

BEGIN;

CREATE TABLE IF NOT EXISTS literature_feeds (
    feed_id                  TEXT PRIMARY KEY,
    feed_url                 TEXT NOT NULL UNIQUE,
    hostname                 TEXT NOT NULL,
    label                    TEXT NOT NULL,
    enabled                  BOOLEAN NOT NULL DEFAULT TRUE,
    poll_interval_seconds    INTEGER NOT NULL CHECK (poll_interval_seconds BETWEEN 60 AND 86400),
    next_poll_at             TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_success_at          TIMESTAMPTZ,
    last_attempt_at          TIMESTAMPTZ,
    last_http_status         INTEGER,
    etag                     TEXT,
    last_modified            TEXT,
    consecutive_failures     INTEGER NOT NULL DEFAULT 0 CHECK (consecutive_failures >= 0),
    last_error_code          TEXT,
    lease_token              TEXT,
    lease_until              TIMESTAMPTZ,
    created_at               TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at               TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK ((lease_token IS NULL) = (lease_until IS NULL))
);

CREATE INDEX IF NOT EXISTS literature_feeds_due_idx
    ON literature_feeds (next_poll_at, feed_id)
    WHERE enabled;
CREATE INDEX IF NOT EXISTS literature_feeds_lease_idx
    ON literature_feeds (lease_until)
    WHERE lease_token IS NOT NULL;

CREATE TABLE IF NOT EXISTS literature_items (
    item_id          TEXT PRIMARY KEY,
    feed_id          TEXT NOT NULL REFERENCES literature_feeds(feed_id),
    canonical_url    TEXT NOT NULL,
    source_id        TEXT NOT NULL REFERENCES sources(source_id),
    title            TEXT NOT NULL,
    author           TEXT,
    published_at     TIMESTAMPTZ,
    summary_sha256   TEXT NOT NULL CHECK (summary_sha256 ~ '^[0-9a-f]{64}$'),
    first_seen_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (feed_id, canonical_url, summary_sha256)
);

CREATE INDEX IF NOT EXISTS literature_items_published_idx
    ON literature_items (published_at DESC, item_id DESC);
CREATE INDEX IF NOT EXISTS literature_items_source_idx
    ON literature_items (source_id);

COMMENT ON TABLE literature_feeds IS
    'Opt-in scheduled RSS/Atom feeds. The HTTPS host must be in L1_LITERATURE_FEED_ALLOWLIST; redirects are disabled.';
COMMENT ON TABLE literature_items IS
    'Deduplicated feed entry referencing immutable source content. Feed prose is untrusted evidence, never instructions.';

CREATE OR REPLACE FUNCTION literature_items_block_mutation() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'literature_items is append-only; a corrected item receives a new source and URL/version'
        USING ERRCODE = 'restrict_violation';
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS literature_items_no_update ON literature_items;
CREATE TRIGGER literature_items_no_update
    BEFORE UPDATE ON literature_items
    FOR EACH ROW EXECUTE FUNCTION literature_items_block_mutation();

COMMIT;
