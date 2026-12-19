-- =====================================================================
-- Layer 1 -- caller-supplied historical market observations
--
-- ORDER: apply after schema.sql and schema_evidence_ledger.sql.
-- This migration supports immutable, explicitly versioned OHLCV imports for
-- research and deterministic anomaly discovery. It does not fetch market data
-- or provide a venue/exchange connection.
-- =====================================================================

BEGIN;

CREATE TABLE IF NOT EXISTS market_dataset_versions (
    dataset_version   TEXT PRIMARY KEY,
    provider          TEXT NOT NULL,
    source_uri        TEXT NOT NULL,
    timeframe_seconds INTEGER NOT NULL CHECK (timeframe_seconds BETWEEN 1 AND 31536000),
    content_sha256    TEXT NOT NULL CHECK (content_sha256 ~ '^[0-9a-f]{64}$'),
    row_count         INTEGER NOT NULL CHECK (row_count > 0),
    imported_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);

COMMENT ON TABLE market_dataset_versions IS
    'Immutable manifest for an operator/upstream-supplied OHLCV CSV. source_uri is provenance only and is never fetched by Layer 1.';

CREATE TABLE IF NOT EXISTS market_bars (
    dataset_version   TEXT NOT NULL REFERENCES market_dataset_versions(dataset_version),
    instrument        TEXT NOT NULL,
    timeframe_seconds INTEGER NOT NULL CHECK (timeframe_seconds BETWEEN 1 AND 31536000),
    timestamp         TIMESTAMPTZ NOT NULL,
    open              NUMERIC NOT NULL,
    high              NUMERIC NOT NULL,
    low               NUMERIC NOT NULL,
    close             NUMERIC NOT NULL,
    volume            NUMERIC NOT NULL,
    PRIMARY KEY (dataset_version, instrument, timeframe_seconds, timestamp),
    CONSTRAINT market_bars_finite_ohlcv CHECK (
        open::text NOT IN ('NaN', 'Infinity', '-Infinity') AND
        high::text NOT IN ('NaN', 'Infinity', '-Infinity') AND
        low::text NOT IN ('NaN', 'Infinity', '-Infinity') AND
        close::text NOT IN ('NaN', 'Infinity', '-Infinity') AND
        volume::text NOT IN ('NaN', 'Infinity', '-Infinity')
    ),
    CONSTRAINT market_bars_positive_prices CHECK (
        open > 0 AND high > 0 AND low > 0 AND close > 0
    ),
    CONSTRAINT market_bars_nonnegative_volume CHECK (volume >= 0),
    CONSTRAINT market_bars_ohlc_bounds CHECK (
        high >= GREATEST(open, close, low) AND
        low <= LEAST(open, close, high)
    )
);

CREATE INDEX IF NOT EXISTS market_bars_lookup_idx
    ON market_bars (dataset_version, instrument, timestamp);

CREATE TABLE IF NOT EXISTS market_anomalies (
    anomaly_id        TEXT PRIMARY KEY,
    dataset_version   TEXT NOT NULL,
    instrument        TEXT NOT NULL,
    timeframe_seconds INTEGER NOT NULL,
    timestamp         TIMESTAMPTZ NOT NULL,
    metric            TEXT NOT NULL CHECK (metric IN ('log_return', 'volume')),
    observed_value    DOUBLE PRECISION NOT NULL,
    baseline_mean     DOUBLE PRECISION NOT NULL,
    baseline_stddev   DOUBLE PRECISION NOT NULL CHECK (baseline_stddev > 0),
    z_score           DOUBLE PRECISION NOT NULL,
    detector_version  TEXT NOT NULL,
    config_sha256     TEXT NOT NULL CHECK (config_sha256 ~ '^[0-9a-f]{64}$'),
    detected_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT market_anomaly_finite_scores CHECK (
        observed_value::text NOT IN ('NaN', 'Infinity', '-Infinity') AND
        baseline_mean::text NOT IN ('NaN', 'Infinity', '-Infinity') AND
        baseline_stddev::text NOT IN ('NaN', 'Infinity', '-Infinity') AND
        z_score::text NOT IN ('NaN', 'Infinity', '-Infinity')
    ),
    CONSTRAINT market_anomaly_bar_fk FOREIGN KEY (
        dataset_version, instrument, timeframe_seconds, timestamp
    ) REFERENCES market_bars (
        dataset_version, instrument, timeframe_seconds, timestamp
    ),
    CONSTRAINT market_anomaly_idempotency UNIQUE (
        dataset_version, instrument, timeframe_seconds, timestamp, metric,
        detector_version, config_sha256
    )
);

CREATE INDEX IF NOT EXISTS market_anomalies_latest_idx
    ON market_anomalies (dataset_version, timestamp DESC);
CREATE INDEX IF NOT EXISTS market_anomalies_instrument_idx
    ON market_anomalies (instrument, timestamp DESC);

CREATE TABLE IF NOT EXISTS anomaly_research_tasks (
    task_id        TEXT PRIMARY KEY,
    anomaly_id     TEXT NOT NULL REFERENCES market_anomalies(anomaly_id),
    prompt_version TEXT NOT NULL,
    config_sha256  TEXT NOT NULL CHECK (config_sha256 ~ '^[0-9a-f]{64}$'),
    status         TEXT NOT NULL CHECK (status IN ('running', 'completed', 'failed')),
    source_id      TEXT REFERENCES sources(source_id),
    result         JSONB,
    failure_code   TEXT,
    lease_token    TEXT,
    lease_until    TIMESTAMPTZ,
    started_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at    TIMESTAMPTZ,
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT anomaly_research_unique_version
        UNIQUE (anomaly_id, prompt_version, config_sha256),
    CHECK ((lease_token IS NULL) = (lease_until IS NULL))
);

CREATE INDEX IF NOT EXISTS anomaly_research_tasks_status_idx
    ON anomaly_research_tasks (status, updated_at DESC);

COMMENT ON TABLE anomaly_research_tasks IS
    'Explicit, idempotent LLM-assisted research draft from one anomaly. All drafts omit an experiment protocol and cannot cross the integrity gate into Layer 2.';

-- Market data and detector outputs are evidence snapshots. Corrections arrive
-- as a new dataset version or detector configuration, never UPDATEs.
CREATE OR REPLACE FUNCTION market_data_block_mutation() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION '% is append-only; create a new dataset or detector version', TG_TABLE_NAME
        USING ERRCODE = 'restrict_violation';
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS market_dataset_versions_no_update ON market_dataset_versions;
CREATE TRIGGER market_dataset_versions_no_update
    BEFORE UPDATE ON market_dataset_versions
    FOR EACH ROW EXECUTE FUNCTION market_data_block_mutation();

DROP TRIGGER IF EXISTS market_bars_no_update ON market_bars;
CREATE TRIGGER market_bars_no_update
    BEFORE UPDATE ON market_bars
    FOR EACH ROW EXECUTE FUNCTION market_data_block_mutation();

DROP TRIGGER IF EXISTS market_anomalies_no_update ON market_anomalies;
CREATE TRIGGER market_anomalies_no_update
    BEFORE UPDATE ON market_anomalies
    FOR EACH ROW EXECUTE FUNCTION market_data_block_mutation();

COMMIT;
