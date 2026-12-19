-- =====================================================================
-- Layer 4 -- immutable feature definitions and reproducible artifact lineage
--
-- Apply after schema_layer3.sql. Numeric arrays are returned by the compute
-- API/caller; the registry stores the exact spec and content-addressed output
-- manifest so values can be verified or deterministically recomputed.
-- =====================================================================

BEGIN;

CREATE TABLE IF NOT EXISTS l4_feature_versions (
    feature_version      TEXT PRIMARY KEY CHECK (feature_version ~ '^[0-9a-f]{64}$'),
    definition_sha256    TEXT NOT NULL CHECK (definition_sha256 ~ '^[0-9a-f]{64}$'),
    engine_abi           TEXT NOT NULL,
    timeframe_seconds    INTEGER NOT NULL CHECK (timeframe_seconds BETWEEN 1 AND 31536000),
    definition           JSONB NOT NULL,
    created_at           TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS l4_feature_artifacts (
    artifact_sha256      TEXT PRIMARY KEY CHECK (artifact_sha256 ~ '^[0-9a-f]{64}$'),
    feature_version      TEXT NOT NULL REFERENCES l4_feature_versions(feature_version),
    snapshot_id          TEXT NOT NULL REFERENCES l3_snapshots(snapshot_id),
    snapshot_sha256      TEXT NOT NULL CHECK (snapshot_sha256 ~ '^[0-9a-f]{64}$'),
    row_count            INTEGER NOT NULL CHECK (row_count BETWEEN 0 AND 100000),
    feature_ids          TEXT[] NOT NULL CHECK (cardinality(feature_ids) BETWEEN 1 AND 64),
    runtime_manifest     JSONB NOT NULL,
    manifest             JSONB NOT NULL,
    created_at           TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS l4_feature_artifacts_snapshot_idx
    ON l4_feature_artifacts (snapshot_id, feature_version);

CREATE OR REPLACE FUNCTION l4_block_mutation() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION '% is append-only; create a new content-addressed version', TG_TABLE_NAME
        USING ERRCODE = 'restrict_violation';
END;
$$ LANGUAGE plpgsql;

DO $$
DECLARE tbl TEXT;
BEGIN
    FOREACH tbl IN ARRAY ARRAY['l4_feature_versions', 'l4_feature_artifacts'] LOOP
        EXECUTE format('DROP TRIGGER IF EXISTS %I_no_mutation ON %I', tbl, tbl);
        EXECUTE format('DROP TRIGGER IF EXISTS %I_no_truncate ON %I', tbl, tbl);
        EXECUTE format(
            'CREATE TRIGGER %I_no_mutation BEFORE UPDATE OR DELETE ON %I FOR EACH ROW EXECUTE FUNCTION l4_block_mutation()',
            tbl, tbl
        );
        EXECUTE format(
            'CREATE TRIGGER %I_no_truncate BEFORE TRUNCATE ON %I FOR EACH STATEMENT EXECUTE FUNCTION l4_block_mutation()',
            tbl, tbl
        );
    END LOOP;
END $$;

COMMIT;
