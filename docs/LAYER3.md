# Layer 3 — Data acquisition, quality and point-in-time snapshots

## Current implementation boundary

Layer 3 now provides a provider-neutral append-only ingest store, historical/live adapter protocols, push API routes, bitemporal point-in-time snapshots, and deterministic quality reports. **No vendor or exchange feed has been selected or integrated.** An upstream adapter must be chosen and explicitly wired to `layer3.ingestion`; the live consumer does not start by default. The system does not assume provider rights, venue semantics, or adjustment policies.

## Time and revision semantics

- `event_time` is the market interval/event timestamp. A series must declare whether bars are timestamped at `bar_start`, `bar_end`, or `event_time`.
- Every observation must carry timezone-aware `known_at`: when this exact value/revision became available according to the source. Times are normalized to UTC; naive timestamps are rejected.
- `recorded_at` is the database audit clock. A changed value for the same event uses a later `known_at`; rows are append-only and conflicting content at the same event/known time is rejected.
- A snapshot's `as_of` must cover the requested interval. For each bar, selection uses the latest revision with `known_at` no later than both `as_of` and the bar's decision time (`bar_start + timeframe` for start-stamped bars; event timestamp otherwise). Later corrections cannot rewrite earlier observations.
- `known_at` is source-provided metadata and is not independently authenticated by this repository. Retain source evidence and audit/review provider timestamp semantics before relying on PIT results.

## Bounded work and ingestion throughput

The ingest API rejects batches above 10,000 records. PostgreSQL writes a batch using one JSONB recordset insert plus one set-based identity/hash verification inside a transaction, instead of per-row insert/select round trips; batch failure rolls the transaction back. A database-independent query-shape test locks this at three store calls for 1,000 records (series existence, bulk insert, verification). This is a round-trip count improvement, not a benchmarked throughput claim. Snapshot work is bounded to a maximum 100,000 expected or returned rows, with oversized instrument/range requests rejected before materializing the expected grid.

## Coverage, duplicates and outliers

`QualityPolicy` makes thresholds explicit: maximum missing/outlier fractions, robust modified-z threshold, optional maximum publication latency, tolerated duplicate/out-of-order counts, and corporate-action handling. No implicit interpolation, row deletion, winsorization, or stale-value carry-forward occurs. Exact duplicate records in one batch and conflicting identities fail ingestion; repeated identical persisted records are idempotent. Gaps are counted against an explicit instrument/timeframe grid. Robust log-return outliers are flagged and kept; gaps are not bridged when calculating one-bar return outliers. Source order is assessed from supplied sequence numbers when available, otherwise from batch order.

The report and policy are both hashed and included in an immutable snapshot manifest. A `fail` report remains queryable but indicates the snapshot should not be used for an experiment without an explicit remediation/new policy version.

## Corporate actions and survivorship

Corporate actions are append-only, bitemporal context records for splits, dividends, symbol changes, listings, delistings, mergers, and other events. The importer does **not** silently alter prices or total returns. Each series declares `adjustment_basis`; a quality policy can fail a raw/unknown snapshot when a relevant action affects its observations, or permit raw data with an explicit warning/context. Automatic split/dividend adjustment and per-vendor adjustment verification are not implemented yet.

Universe membership records carry both valid-time (`valid_from`, `valid_to`) and knowledge-time (`known_at`) intervals. PIT universe snapshots resolve the latest membership known at each bar's decision time, retaining delisted/historical constituents when the supplied membership history is complete. Missing membership coverage for any requested bar fails closed. This reduces survivorship leakage but cannot prove that the upstream membership history is complete or correct.

## API and adapter use

All `/l3/*` routes require `X-Admin-Key`:

- `POST /l3/series` registers immutable provenance, time convention, and adjustment basis.
- `POST /l3/series/{series_id}/observations` accepts up to 10,000 normalized observations in a batch. It is a push-ingest surface; no URI is fetched.
- `POST /l3/series/{series_id}/corporate-actions` appends a versioned action.
- `POST /l3/universe-membership` appends a point-in-time membership record.
- `POST /l3/snapshots` requests a concrete interval/as-of/instrument or universe set with a fully specified quality policy; it returns the immutable snapshot hash and report.

`HistoricalMarketDataAdapter` and `LiveMarketDataAdapter` are provider seams in `layer3.adapters`; `ingest_historical` and `consume_live` persist normalized observations through the same append-only path. They are interfaces/utilities only, not provider implementations.

Schema: `db/schema_layer3.sql` (API startup applies it). Database integration tests cover revision cutoffs, point-in-time membership, snapshot idempotence/quality and corporate-action fail-closed behavior; CI provisions PostgreSQL 16 to run them.
