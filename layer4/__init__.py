"""Causal, content-addressed feature engineering for Layer 4."""

from .engine import (
    ENGINE_VERSION,
    FeatureArtifact,
    FeatureEngine,
    FeatureEngineError,
    FeatureRowKey,
)
from .registry import register_artifact
from .spec import FeatureDefinition, FeaturePlan, FeatureSpecError

__all__ = [
    "ENGINE_VERSION",
    "FeatureArtifact",
    "FeatureDefinition",
    "FeatureEngine",
    "FeatureEngineError",
    "FeaturePlan",
    "FeatureRowKey",
    "FeatureSpecError",
    "register_artifact",
]
