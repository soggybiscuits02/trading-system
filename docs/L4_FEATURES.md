# Layer 4 feature foundation

## Scope and point-in-time contract

Layer 4 currently computes a deliberately bounded set of deterministic, same-instrument bar transforms from an immutable `layer3.store.SnapshotResult`. It does not read live/latest tables or accept caller-provided dataframes. Inputs must have a supported, hash-valid L3 manifest, matching quality report, a passing/non-failing quality status, and the L3 per-bar `known_at` policy. Failed quality snapshots, unsupported timestamp conventions, altered manifests, late-known observations, duplicate instrument/bar identities, and timeframe mismatches fail closed.

For each input bar, the decision clock follows the L3 series convention:

- `bar_start`: event time plus the bar timeframe;
- `bar_end` or `event_time`: the event timestamp.

Every source observation must have `known_at <= decision_time`. Derived values are emitted on the current row only after all prior/current inputs are eligible at that row's decision clock. Operators are backward-only and have no forward fill, centered window, cross-instrument access, label access, or arbitrary expression execution. Missing and not-yet-warmed values are explicit nulls (validity mask false), never zero-imputed. A valid value carries an availability timestamp. Feature execution is independent by instrument and ordered by event time.

## Supported operator definitions

Each immutable `FeatureDefinition` requires a stable ID, explicit units and human-readable semantics. The strict allow-list is:

- `field`: one of `open`, `high`, `low`, `close`, `volume`;
- `lag`, `difference`, `log_return`: positive integer lag;
- `rolling_mean`, `rolling_std`, `rolling_zscore`: positive window, explicit minimum valid sample count, and explicit `ddof` for dispersion operations.

Parameters not relevant to the selected operation are rejected. Windows use the current row and at most `window - 1` earlier rows. Standard deviation uses the declared sample/population divisor (`count - ddof`); z-score uses the current value against its trailing window and is null when dispersion is zero. Log return is `ln(current) - ln(lagged)` and is null unless both prices are positive. Invalid source values propagate as missing observations; rolling minimum-count controls the output readiness.

`FeaturePlan.lookback_bars()` gives the transitive maximum raw-bar history for full-window readiness and `warmup_bars()` gives that span minus one. These are structural maximums; a rolling operation configured with `min_periods < window` may emit earlier when enough valid samples exist. Reset behavior is per instrument; a new instrument starts with an empty state.

## Reproducibility and persistence

The feature-plan SHA-256 hashes a canonical, sorted definition and ABI payload. Definition order therefore does not change the version. Artifact SHA-256 covers exact snapshot identity/hash, plan hash, engine/runtime details, row identities/decision clocks, definitions, values, validity masks, and availability timestamps. Arrays are immutable little-endian float64 with separate validity and UTC nanosecond availability arrays. Runtime metadata is included intentionally: floating-point reproducibility is asserted for the same runtime, not across arbitrary platforms or NumPy builds.

`register_artifact()` writes immutable definitions and artifact lineage to `db/schema_layer4.sql`. Re-registration is idempotent; a conflicting record for an existing hash fails closed. Numeric arrays remain caller-managed content-addressed data; the current PostgreSQL schema stores lineage/manifests, not a binary feature store. The caller must persist the referenced L3 snapshot before registering an L4 artifact.

## Limits and non-goals

The first release has no cross-sectional/temporal joins, corporate-action adjustment, calendar/session logic, online/incremental state, arbitrary custom operators, feature selection, model fitting, labels, strategy signal generation, backtesting, or execution. Corporate-action context is not silently applied. Runtime and numerical tolerances have not been benchmarked across architectures. The 1,000,000-cell cap is a synchronous safety boundary, not a demonstrated throughput target; large workloads need a separately designed chunked/distributed implementation. Feature-drift monitoring and research efficacy are outside this implementation.

No profitability, predictive power, live-trading readiness, or speedup claim is made. The future-perturbation tests check invariance of earlier output rows under appended future bars; they are assurance against a class of lookahead bugs, not a proof of every possible strategy's correctness.
