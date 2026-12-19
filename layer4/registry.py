"""Append-only PostgreSQL registration for feature specs and artifact lineage."""

from __future__ import annotations

from typing import Any

from layer1 import db

from .engine import FeatureArtifact, FeatureEngineError

__all__ = ["register_artifact"]


def register_artifact(artifact: FeatureArtifact) -> dict[str, Any]:
    """Persist an immutable plan and artifact manifest; numeric arrays stay external.

    The referenced L3 snapshot must already have been persisted. Re-registering
    identical content is idempotent; a hash collision or mutated record fails
    closed rather than overwriting historical lineage.
    """
    if not isinstance(artifact, FeatureArtifact):
        raise FeatureEngineError("only a computed FeatureArtifact can be registered")
    definitions = [item.model_dump(mode="json") for item in artifact.definitions]
    plan_record = {
        "engine_abi": "layer4-feature-abi-v1",
        "timeframe_seconds": artifact.timeframe_seconds,
        "definitions": definitions,
    }
    manifest = artifact.manifest()
    inserted_artifact = False
    with db.tx() as cur:
        cur.execute(
            """
            INSERT INTO l4_feature_versions
                (feature_version, definition_sha256, engine_abi, timeframe_seconds, definition)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (feature_version) DO NOTHING
            """,
            (
                artifact.feature_plan_sha256,
                artifact.feature_plan_sha256,
                "layer4-feature-abi-v1",
                artifact.timeframe_seconds,
                db.Jsonb(plan_record),
            ),
        )
        cur.execute(
            """
            SELECT definition_sha256, engine_abi, timeframe_seconds, definition
            FROM l4_feature_versions WHERE feature_version = %s
            """,
            (artifact.feature_plan_sha256,),
        )
        registered = cur.fetchone()
        if registered is None or (
            registered["definition_sha256"] != artifact.feature_plan_sha256
            or registered["engine_abi"] != "layer4-feature-abi-v1"
            or registered["timeframe_seconds"] != artifact.timeframe_seconds
            or registered["definition"] != plan_record
        ):
            raise FeatureEngineError(
                "feature-version hash conflicts with a different registered definition"
            )

        cur.execute(
            """
            INSERT INTO l4_feature_artifacts
                (artifact_sha256, feature_version, snapshot_id, snapshot_sha256,
                 row_count, feature_ids, runtime_manifest, manifest)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (artifact_sha256) DO NOTHING
            RETURNING artifact_sha256
            """,
            (
                artifact.content_sha256,
                artifact.feature_plan_sha256,
                artifact.snapshot_id,
                artifact.snapshot_sha256,
                artifact.row_count,
                list(artifact.feature_ids),
                db.Jsonb(dict(artifact.runtime)),
                db.Jsonb(manifest),
            ),
        )
        inserted_artifact = cur.fetchone() is not None
        cur.execute(
            """
            SELECT feature_version, snapshot_id, snapshot_sha256, row_count,
                   feature_ids, runtime_manifest, manifest
            FROM l4_feature_artifacts WHERE artifact_sha256 = %s
            """,
            (artifact.content_sha256,),
        )
        registered_artifact = cur.fetchone()
        expected = (
            artifact.feature_plan_sha256,
            artifact.snapshot_id,
            artifact.snapshot_sha256,
            artifact.row_count,
            list(artifact.feature_ids),
            dict(artifact.runtime),
            manifest,
        )
        actual = (
            (
                registered_artifact["feature_version"],
                registered_artifact["snapshot_id"],
                registered_artifact["snapshot_sha256"],
                registered_artifact["row_count"],
                registered_artifact["feature_ids"],
                registered_artifact["runtime_manifest"],
                registered_artifact["manifest"],
            )
            if registered_artifact is not None
            else None
        )
        if actual != expected:
            raise FeatureEngineError("artifact hash conflicts with different persisted lineage")

    return {
        "feature_version": artifact.feature_plan_sha256,
        "artifact_sha256": artifact.content_sha256,
        "inserted": inserted_artifact,
    }
