-- =====================================================================
-- Layer 3 -- bitemporal market-data lineage and point-in-time snapshots
--
-- Apply after schema.sql and schema_market_data.sql. This schema defines
-- provider-neutral storage. It does not select a vendor or connect to a feed.
-- =====================================================================

BEGIN;

CREATE TABLE IF NOT EXISTS l3_series (
    series_id          TEXT PRIMARY KEY,
    provider           TEXT NOT NULL,
    source_uri         TEXT NOT NULL,
    time_convention    TEXT NOT NULL CHECK (time_convention IN ('bar_start', 'bar_end', 'event_time')),
    timestamp_timezone TEXT NOT NULL DEFAULT 'UTC' CHECK (timestamp_timezone = 'UTC'),
    adjustment_basis   TEXT NOT NULL CHECK (adjustment_basis IN
        ('raw', 'split_adjusted', 'total_return_adjusted', 'unknown')),
    schema_version     TEXT NOT NULL,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS l3_observations (
    series_id          TEXT NOT NULL REFERENCES l3_series(series_id),
    instrument         TEXT NOT NULL,
    timeframe_seconds  INTEGER NOT NULL CHECK (timeframe_seconds BETWEEN 1 AND 31536000),
    event_time         TIMESTAMPTZ NOT NULL,
    known_at           TIMESTAMPTZ NOT NULL,
    source_sequence    BIGINT,
    source_revision    TEXT NOT NULL,
    open               NUMERIC NOT NULL,
    high               NUMERIC NOT NULL,
    low                NUMERIC NOT NULL,
    close              NUMERIC NOT NULL,
    volume             NUMERIC NOT NULL,
    content_sha256     TEXT NOT NULL CHECK (content_sha256 ~ '^[0-9a-f]{64}$'),
    recorded_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (series_id, instrument, timeframe_seconds, event_time, known_at),
    CHECK (known_at >= event_time),
    CHECK (open > 0 AND high > 0 AND low > 0 AND close > 0 AND volume >= 0),
    CHECK (high >= GREATEST(open, close, low) AND low <= LEAST(open, close, high)),
    CHECK (
        open::text NOT IN ('NaN', 'Infinity', '-Infinity') AND
        high::text NOT IN ('NaN', 'Infinity', '-Infinity') AND
        low::text NOT IN ('NaN', 'Infinity', '-Infinity') AND
        close::text NOT IN ('NaN', 'Infinity', '-Infinity') AND
        volume::text NOT IN ('NaN', 'Infinity', '-Infinity')
    )
);

CREATE INDEX IF NOT EXISTS l3_observations_pit_idx
    ON l3_observations (series_id, instrument, timeframe_seconds, event_time, known_at DESC);
CREATE INDEX IF NOT EXISTS l3_observations_known_idx
    ON l3_observations (series_id, known_at);

CREATE TABLE IF NOT EXISTS l3_corporate_actions (
    action_id          TEXT NOT NULL,
    series_id          TEXT NOT NULL REFERENCES l3_series(series_id),
    instrument         TEXT NOT NULL,
    action_type        TEXT NOT NULL CHECK (action_type IN
        ('split', 'dividend', 'symbol_change', 'listing', 'delisting', 'merger', 'other')),
    effective_at       TIMESTAMPTZ NOT NULL,
    known_at           TIMESTAMPTZ NOT NULL,
    split_ratio        NUMERIC,
    cash_amount        NUMERIC,
    currency           TEXT,
    successor_instrument TEXT,
    source_revision    TEXT NOT NULL,
    content_sha256     TEXT NOT NULL CHECK (content_sha256 ~ '^[0-9a-f]{64}$'),
    recorded_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (series_id, action_id, known_at),
    CHECK (split_ratio IS NULL OR split_ratio > 0)
);

CREATE INDEX IF NOT EXISTS l3_actions_pit_idx
    ON l3_corporate_actions (series_id, instrument, effective_at, known_at DESC);

CREATE TABLE IF NOT EXISTS l3_universe_membership (
    universe_id        TEXT NOT NULL,
    instrument         TEXT NOT NULL,
    valid_from         TIMESTAMPTZ NOT NULL,
    valid_to           TIMESTAMPTZ,
    known_at           TIMESTAMPTZ NOT NULL,
    member             BOOLEAN NOT NULL,
    source_revision    TEXT NOT NULL,
    content_sha256     TEXT NOT NULL CHECK (content_sha256 ~ '^[0-9a-f]{64}$'),
    recorded_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (universe_id, instrument, valid_from, known_at),
    CHECK (valid_to IS NULL OR valid_to > valid_from)
);

CREATE INDEX IF NOT EXISTS l3_membership_pit_idx
    ON l3_universe_membership (universe_id, instrument, valid_from, known_at DESC);

CREATE TABLE IF NOT EXISTS l3_snapshots (
    snapshot_id        TEXT PRIMARY KEY,
    series_id          TEXT NOT NULL REFERENCES l3_series(series_id),
    universe_id        TEXT,
    requested_instruments TEXT[] NOT NULL DEFAULT '{}',
    range_start        TIMESTAMPTZ NOT NULL,
    range_end          TIMESTAMPTZ NOT NULL,
    as_of              TIMESTAMPTZ NOT NULL,
    policy_sha256      TEXT NOT NULL CHECK (policy_sha256 ~ '^[0-9a-f]{64}$'),
    manifest           JSONB NOT NULL,
    content_sha256     TEXT NOT NULL CHECK (content_sha256 ~ '^[0-9a-f]{64}$'),
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (range_end > range_start)
);

CREATE TABLE IF NOT EXISTS l3_quality_reports (
    snapshot_id        TEXT PRIMARY KEY REFERENCES l3_snapshots(snapshot_id),
    status             TEXT NOT NULL CHECK (status IN ('pass', 'warn', 'fail')),
    observations_seen  INTEGER NOT NULL CHECK (observations_seen >= 0),
    missing_bars       INTEGER NOT NULL CHECK (missing_bars >= 0),
    duplicate_bars     INTEGER NOT NULL CHECK (duplicate_bars >= 0),
    outlier_bars       INTEGER NOT NULL CHECK (outlier_bars >= 0),
    out_of_order_bars  INTEGER NOT NULL CHECK (out_of_order_bars >= 0),
    stale_bars         INTEGER NOT NULL CHECK (stale_bars >= 0),
    details            JSONB NOT NULL,
    policy_sha256      TEXT NOT NULL CHECK (policy_sha256 ~ '^[0-9a-f]{64}$'),
    report_sha256      TEXT NOT NULL CHECK (report_sha256 ~ '^[0-9a-f]{64}$'),
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE OR REPLACE FUNCTION l3_block_mutation() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION '% is append-only; record a later known_at revision', TG_TABLE_NAME
        USING ERRCODE = 'restrict_violation';
END;
$$ LANGUAGE plpgsql;

DO $$
DECLARE tbl TEXT;
BEGIN
    FOREACH tbl IN ARRAY ARRAY[
        'l3_series', 'l3_observations', 'l3_corporate_actions',
        'l3_universe_membership', 'l3_snapshots', 'l3_quality_reports'
    ] LOOP
        EXECUTE format('DROP TRIGGER IF EXISTS %I_no_update ON %I', tbl, tbl);
        EXECUTE format('DROP TRIGGER IF EXISTS %I_no_mutation ON %I', tbl, tbl);
        EXECUTE format('DROP TRIGGER IF EXISTS %I_no_truncate ON %I', tbl, tbl);
        EXECUTE format(
            'CREATE TRIGGER %I_no_mutation BEFORE UPDATE OR DELETE ON %I FOR EACH ROW EXECUTE FUNCTION l3_block_mutation()',
            tbl, tbl
        );
        EXECUTE format(
            'CREATE TRIGGER %I_no_truncate BEFORE TRUNCATE ON %I FOR EACH STATEMENT EXECUTE FUNCTION l3_block_mutation()',
            tbl, tbl
        );
    END LOOP;
END $$;

COMMIT;
