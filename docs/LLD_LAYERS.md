# Layer-Level Feature Specifications

**Status:** Proposed implementation-level plan; planned features are not present just because they are specified here. This document breaks the 14-layer architecture into independently implementable feature groups. See [Layer Plan](LAYER_PLAN.md) for full lifecycle and release dependencies, [HLD](HLD.md) for system context, and [LLD](LLD.md) for contracts and failure semantics.

## Cross-layer implementation rules

Each feature group must have: (1) an input contract, (2) an immutable or versioned output contract, (3) an owner service, (4) deterministic validation behavior, (5) an audit event, and (6) acceptance tests. An LLM may suggest inputs or narrate outputs but cannot write authoritative status or gate outcomes.

For each run persist a canonical manifest containing all result-affecting values. Hash the canonical JSON and referenced binary artifacts. An omitted value is not treated as an invisible default: either the protocol declares it, or the gate marks the experiment incomplete.

---

## L1 — Continuous intelligence and hypothesis generation

**Purpose:** turn traceable evidence into research questions without pretending that a source or model claim is true.

### Feature groups

- **Source intake:** manual/API/URL/file source registration; normalized metadata; content and acquisition hashes; source type; publication/acquisition times; rights and sensitivity; duplicate detection. Ingestors preserve raw source or licensed reference and never execute its content.
- **Scheduled literature intake:** opt-in RSS/Atom polling for exact administrator-allowlisted HTTPS hosts; conditional ETag/Last-Modified requests, bounded response/entry sizes, deduplicated immutable source items, leases across replicas and exponential failure backoff. Feed text is untrusted evidence, never instructions.
- **Discovery market-data intake:** import bounded, caller-supplied OHLCV CSV as immutable dataset versions; enforce timezone-aware timestamps, positive finite prices, OHLC consistency, nonnegative volume, duplicate rejection, provenance and content hashes. This is an offline research import, not a live feed or exchange connector.
- **Anomaly discovery:** run a versioned deterministic rolling detector over imported bars; compare each observation only with prior observations, persist the detector configuration and bar lineage, and make repeated runs idempotent. An anomaly is a research lead, not a trading signal or evidence of profitability.
- **Anomaly-to-hypothesis draft:** an authenticated, explicit request turns one stored anomaly into a provenance-rich low-tier source and runs the standard research pipeline. Task identity includes anomaly, prompt and generation config; retries return stored output or fail visibly. No experiment protocol is supplied, so the integrity gate must block queue admission.
- **Evidence extraction:** return structured claims with `claim_type`, source span/section reference, source ID, extractor version, model/prompt version, and extraction timestamp. Distinguish source-authored claim, reported empirical result, and model inference.
- **Mechanism synthesis:** build candidate causal paths and variables from cited claims; retain alternative/contradictory mechanisms rather than collapsing them into a consensus paragraph.
- **Hypothesis generation:** produce falsifiable claim, null, expected observation, scope, causal rationale, candidate variables, invalidation condition, confounders, and requested evidence. Keep candidate status `draft` until deterministic schema checks pass.
- **Negative-knowledge retrieval:** retrieve relevant failures, contradictions, prior experiments and dismissed interpretations, with IDs and reason codes. The LLM receives references and excerpts, not write access to historical facts.
- **Research scheduling:** enqueue bounded tasks based on user constraints, unanswered questions, data availability and estimated information value. Apply task budgets, deduplication and cooldowns to avoid runaway repeated generation.

### Service contract and outputs

`ResearchTask → EvidenceBundle → HypothesisDraft[]`. The bundle records the source IDs and spans for each claim. Every generated artifact stores provider/model, prompt/template version, tool calls, token/cost totals, and originating task ID. `L1` outputs proposals to L2; it cannot place an experiment directly on a validation or deployment lifecycle state.

### Acceptance criteria

- Every nontrivial factual clause in a generated hypothesis links to evidence or is explicitly marked as an inference/assumption.
- A CSV version cannot be overwritten by a different hash; malformed or duplicate bars reject the complete import without partial persistence.
- Anomaly score at time `t` is invariant to changes in bars strictly after `t`; detector version and parameters are part of the persisted identity.
- Anomaly-derived research tasks are idempotent per prompt/configuration, retain partial/failure status, and never queue without a separately supplied passing protocol.
- Literature polling refuses non-HTTPS and non-allowlisted hosts, follows no redirects, caps decompressed response size, and safely rejects XML DTD/entity declarations.
- Multiple poller replicas claim a due feed through a database lease; retries use bounded exponential backoff and conditional requests.
- Same source snapshot and model/prompt/tool versions replay to the same stored input bundle; model response determinism is not presumed.
- Duplicate detector links similar candidates but never deletes them or silently merges distinct claims.
- Failure knowledge query results are auditable and do not become a hidden hard veto without policy.
- Tests include prompt-injection text inside sources and prove it cannot invoke tools or change policy.

**Current:** Layer 1 implements caller-supplied source intake, claim/mechanism/hypothesis pipeline foundations, negative knowledge, bounded OHLCV CSV imports, deterministic prior-window return/volume anomaly records, opt-in allowlisted RSS/Atom polling, and explicit idempotent anomaly-to-hypothesis draft tasks that cannot queue without a passing protocol. Live market-data feeds, full-text paper retrieval, autonomous source-analysis scheduling, data rights/quality catalog, point-in-time snapshots, full provenance UX and bounded information-gain planning remain unimplemented.

---

## L2 — Strategy specification and lifecycle

**Purpose:** transform a research claim into a strictly machine-readable, versioned strategy or measurement contract.

### Feature groups

- **Contract type system:** define hypothesis-only measurement vs tradable strategy, supported expressions, units, timezone/calendar, instrument IDs, decision clock, signal and position semantics, and explicit unsupported features.
- **Rule semantics:** `strategy/v1` declares concrete instrument IDs and timeframe; bar-close decision clock and fill policy; entry side/condition; exit condition and max holding bars; equity risk budget and notional leverage cap; daily/drawdown/stop controls; keyed assumptions and executable invalidation actions. Restricted AST expressions cannot access Python attributes, indexes, arbitrary functions, or undeclared feature names.
- **Identity and versioning:** immutable `strategy_id + version + content_hash`, parent version and change rationale. Exact identical contract is idempotent; changed result-affecting field creates a new version.
- **Lifecycle state machine:** enforce legal transitions and required evidence; preserve transitions separately from the current-state projection. `REJECTED`, `SUSPENDED`, `RETIRED`, and `INCONCLUSIVE` are not synonyms.
- **Human review:** allow domain review at declared points and record an approval against exact version and evidence hashes.

### Validation invariants

Reject unknown fields, implicit units, unresolved symbol/feature/policy IDs, unrestricted code expressions, missing null/invalidation rules, and profit targets in research generation. For trading strategy contracts, signal timing and order timing are distinct fields. A hypothesis about correlation or mechanism must not become a directional position rule without a new version and rationale.

### Acceptance criteria

- Two independent interpreters produce the same intended decision events from contract plus referenced feature versions.
- A contract hash changes when any result-affecting assumption changes and does not change for irrelevant JSON key ordering.
- Direct state writes that skip required transitions fail at the service and database boundary.
- Historical versions cannot be edited; corrections append a new version.

**Current:** `strategy/v1` is embedded in the immutable `RuleSpec`, included in its content hash, and checked again by Layer 2 before a run row is opened. CI runs the typed contract tests and the full PostgreSQL suite. Lifecycle transitions, dedicated strategy-version history, external feature/cost references, engine capability conformance, human approval and a real backtest engine remain incomplete; do not claim L2 complete.

---

## L3 — Data acquisition, point-in-time quality and snapshots

**Purpose:** deliver an immutable, licensed, auditable dataset whose values are knowable at each simulated decision time.

### Feature groups

- **Provider-neutral adapters (current seam):** `HistoricalMarketDataAdapter` and `LiveMarketDataAdapter` supply canonical observations through append-only APIs. No concrete vendor/feed is chosen. Series declare source identity, bar timestamp convention, schema version, and price-adjustment basis.
- **Bitemporal observations (current):** preserve event time, source `known_at`, source revision/sequence and system `recorded_at`; revisions append under later known-at values. PIT snapshots choose the latest revision known by each bar's decision clock, not the latest value today.
- **Timestamp, coverage and anomaly quality (current):** normalize offsets to UTC; require aligned ranges and explicit policy thresholds; report gaps, duplicate identities, input ordering, late-known data and robust return outliers without auto-dropping/interpolating.
- **Corporate actions and membership (current foundation):** append effective/known-time corporate actions and valid/known-time universe membership. No implicit price adjustment; unadjusted action-affected series can fail policy. Universe snapshots require membership coverage at every expected bar time.
- **Connectors and canonicalization (planned extension):** market trades, quotes/order book, metadata, funding, borrow and calendars through vendor-specific isolated source adapters. Preserve vendor raw identity and normalization version.
- **Bitemporal/event-time fields:** record event/effective timestamp, first observed/published timestamp, ingestion/system timestamp, revision/correction time and source sequence. For any decision timestamp, query only information actually available then.
- **Snapshot builder:** resolve a dataset request to exact partitions, schema, venue, instruments, timezone, requested range, correction watermark, feature inputs, rights and SHA-256 content manifest. `latest` aliases are resolved once before execution and never passed to a worker.
- **Quality suite:** required instrument coverage, gap/duplicate counts, out-of-order events, stale input, timestamp precision/clock skew, invalid values, anomalous jumps, metadata changes, funding/corporate action coverage and source consistency.
- **Quarantine and corrections:** invalid partitions are isolated; corrected records produce a new snapshot identity. A correction may invalidate dependent runs and launch revalidation, but never rewrite a past result.
- **Data access partitions:** exploration, validation and sealed confirmation datasets have explicit project/user/agent scopes and an access ledger.

### Outputs and acceptance criteria

Emit `DatasetSnapshotManifest`, `DataQualityReport` and `DataAccessEvent`. The manifest includes event-time and known-at-time semantics, version identifiers, license references, requested and actual coverage, checksums and validator version.

- A historical query is replayable from snapshot ID/hash, not merely a vendor name/date range.
- Backfilled revisions with old event time but later known time do not appear in prior decision-time queries.
- Missing-data handling is explicit (fail, mask or allowed threshold) and is included in manifest hash.
- Gaps, duplicates, time-zone shifts, out-of-order inputs and corrected rows have fixtures and asserted behavior.
- Storage engine snapshots (including ArcticDB if evaluated) are only accepted after these semantics pass.

**Current:** L1 retains the bounded CSV discovery importer; the new L3 package adds bitemporal provider-neutral ingestion, as-known snapshots, explicit policy-hashed quality reports, and corporate-action/universe histories. No concrete provider/live service is deployed, and automatic adjustments, licensing/data-access tiers, bitemporal snapshot conformance at scale, sealed partitions and completeness certification remain incomplete.

---

## L4 — Versioned feature engineering and signal computation

**Purpose:** compute features with reproducible transforms that cannot see future information.

### Feature groups

- **Feature registry:** stable feature ID, owner, version, units, definition, code/container digest, input columns, lookback/warm-up, reset behavior, availability timestamp, missing-value semantics and allowed instrument/timeframes.
- **Computation DAG:** typed feature dependencies, topological validation, cycle prevention, deterministic cache keys from snapshot + feature version + parameters + runtime image.
- **Temporal joins:** explicit backward/forward/nearest direction, exact-match policy, tolerance/max-age, tie handling, timezone/clock source and correction visibility. Backward-only is default for decision-time features; alternatives require rationale and gate review.
- **Derived data artifacts:** output partition hashes, row-level lineage or reproducible lineage reference, feature health report and null/coverage profile.
- **Leakage tests:** future-row perturbation; shifted label tests; train/test feature independence; overlap and lookahead checks; embargo and horizon checks; point-in-time joins on known-at time.
- **Feature drift checks:** version and distribution differences are monitored separately from model/strategy efficacy.

### Acceptance criteria

- Computing the same feature against the same snapshot and runtime yields the same content hash within declared numeric tolerance.
- Changing any dependency, transform parameter or availability policy changes feature version/hash.
- Test perturbing all input after decision timestamp leaves that timestamp's feature values invariant.
- A missing feature or unknown version blocks a run; the system does not substitute a similarly named proxy.

**Current:** Layer 4 now provides a bounded, deterministic causal feature foundation over hash-verified L3 snapshots: strict versioned feature DAGs, lookback/warm-up metadata, backward-only OHLCV/lag/return/rolling operators, explicit validity and availability arrays, content-addressed artifacts, append-only PostgreSQL lineage registration, and future-perturbation tests. Cross-sectional joins, actions/adjustments, online execution, model/strategy research, feature drift, cross-platform numerical qualification, and production-scale throughput remain unimplemented. See `docs/L4_FEATURES.md`; this is not a backtest, profitability claim, or live trading system.

---

## L5 — Event-driven backtest and accounting engine

**Purpose:** convert frozen rules and time-indexed inputs into a reproducible simulated event stream and ledger.

### Feature groups

- **Clock and event loop:** ordered market events; explicit decision, order arrival, fill and accounting timestamps; no same-bar fill unless data ordering and policy support it.
- **Strategy runtime:** consume declared features, emit deterministic signal/action intents; prohibit arbitrary external network/process access. Record inputs and output for each decision or a replayable event reference.
- **Simulated order/position lifecycle:** new, accepted, partially filled, filled, cancelled, rejected, expired; positions, cash, fees, funding/borrow and realized/unrealized P&L.
- **Portfolio accounting:** balances, instrument conversion, mark conventions, corporate actions, funding/borrow, currency conversion, margin/leverage convention and reconciliation invariants.
- **Cost and benchmark model:** versioned fee schedule, spread/slippage, funding/borrow, impact where supported, benchmark and risk-free/annualization choices.
- **Artifact emission:** equity/return series, trades, decision log, order/fill log, accounting reconciliation, engine diagnostics and manifest.

### Acceptance criteria

- A hand-calculated synthetic fixture reconciles every cash/position/fee/funding event exactly.
- Decision at time `t` cannot consume an event whose known-at time is after `t`.
- Unsupported order types, event resolution or cost semantics produce typed `unsupported_capability`, not approximated success.
- Replay of immutable manifest and seed yields identical event ledger and result hash, or records specific nondeterministic component/version.
- `gross_return` and `net_return` have explicit denominators, horizon and currency; `net_return` cannot be fabricated from unspecified costs.

**Current:** a deterministic single-currency, market-order bar simulator now consumes pinned L3/L4 inputs and precomputed, provenance-linked target-weight decisions. It emits an event ledger, order transitions/fills, cash/equity marks and a costed buy-and-hold reference; fees, spread, slippage, fixed latency, participation, time-in-force, linear funding and explicit borrow rates are declared. It refuses ambiguous event clocks, multi-currency accounting and context-only corporate actions. This is not an exchange replay, market-impact model, complete portfolio accounting system, or evidence of realistic fills. Strategy execution remains outside the engine. See `docs/L5_L7_RESEARCH.md`.

---

## L6 — Statistical validation and anti-overfitting

**Purpose:** estimate uncertainty and selection effects using predeclared analyses and independently protected data.

### Feature groups

- **Analysis plan:** primary hypothesis/endpoint, sampling unit, null, test family, effect-size measure, confidence interval, exclusions, missingness, minimum sample and stopping rule fixed before confirmatory evaluation.
- **Temporal validation:** anchored/rolling walk-forward, out-of-sample, purging/embargo, overlapping label horizons, universe/survivorship and regime splits.
- **Selection accounting:** every generated, tested, tuned and discarded candidate; search grid/adaptive selection history; parent/child lineage; repeated peeks and holdout reads.
- **Methods:** test-specific inference, bootstrap with correct unit, multiple-testing adjustment, PBO/Deflated Sharpe/Reality Check where assumptions fit; methods and limitations documented.
- **Sealed holdout broker:** access-controlled one-shot or governed evaluation. The agent sees only authorized summaries; every query is recorded; result access budget is bounded.
- **Result interpretation:** distinguish statistical significance, economic magnitude, stability and causal/mechanism evidence; no single number is an edge label.

### Acceptance criteria

- The full denominator of candidate trials is recoverable for the chosen search family.
- Reusing confirmation observations for tuning changes the status to contaminated and requires fresh confirmation data.
- Random seeds, fold boundaries and bootstrap draws are persisted.
- Method is chosen before evaluation and cannot be swapped post hoc without creating a new analysis version.
- Tests validate arithmetic against independent implementations and known simulated null/alternative fixtures.

**Current:** Layer 6 adds explicit walk-forward folds with fixed horizon purging/embargo, OOS return summaries, seeded IID/moving-block bootstrap intervals, Holm/BH correction, and CSCV PBO. A sealed holdout service, trial-denominator authority, adaptive-peek detection and full label-overlap governance remain absent; statistical utilities do not certify an edge. See `docs/L5_L7_RESEARCH.md`.

---

## L7 — Robustness, sensitivity and stress testing

**Purpose:** measure fragility without selecting only the favorable perturbations.

### Feature groups

- **Scenario registry:** perturbation family, values/range, rationale, expected direction, required vs exploratory designation, and policy version.
- **Parameter sensitivity:** local neighborhoods and preregistered broad sweeps; report full response surface and selection count, not only optimum.
- **Market splits:** regimes, volatility/liquidity, venues/instruments, time windows, calendar periods and subperiod stability.
- **Assumption stress:** fees/spread/funding/slippage shocks, latency delay, missed fills, impact/capacity, missing bars, stale data, corrections and instrument changes.
- **Monte Carlo/resampling:** seeds and resampling unit preserved; do not confuse scenario count with independent evidence.
- **Aggregate verdict:** deterministic evaluator reads every required case and policy; omitted case yields incomplete, not pass.

### Acceptance criteria

- Stress scenarios are registered before outputs are observed for confirmatory work.
- Report includes each scenario, including failed, unsupported and omitted cases.
- Changing scenario set invalidates prior bundle hash.
- A pass cannot be determined by maximizing over scenarios; criteria are based on the declared policy and complete matrix.

**Current:** Layer 7 adds content-addressed scenario matrices for cost/latency/signal-delay/data-gap shocks, caller-provided alternate datasets and parameter variants, explicit regime windows, threshold-gated aggregate statuses, and seeded block-resampled return-path projections. It does not auto-tune strategies, model trades end-to-end in Monte Carlo, enforce pre-registration, or guarantee comprehensive market stress coverage. See `docs/L5_L7_RESEARCH.md`.

---

## L8 — Execution simulation and fill realism

**Purpose:** establish whether a strategy's theoretical edge can survive simulated market mechanics.

### Feature groups

- **Market replay:** event-order accurate trades/quotes/order-book updates with sequence and clock uncertainty metadata.
- **Order intent and venue rules:** supported order types, tick/lot sizes, min notional, trading halts, rate limits, session rules and rejection paths.
- **Latency model:** signal, decision, network, exchange and acknowledgement latency distributions with provenance and timestamp synchronization.
- **Fill model:** next eligible event, quote crossing, queue/participation models, partial fills, cancellations, adverse selection and order expiry; each model versioned and calibrated/validated against allowed data.
- **Impact/capacity:** participation, liquidity buckets, market impact and sensitivity. If capacity is not empirically estimable, flag the limit rather than extrapolate confidently.
- **Diagnostics:** intended vs simulated fill price/quantity, realized spread, effective spread, missed/rejected/partial order rate, turnover and residual market impact.

### Acceptance criteria

- Tiny synthetic books/orders have hand-checked expected fill outcomes.
- Same timestamps/order ties have deterministic tie policy.
- Simulator declares data/capability limitations and refuses unsupported queue semantics.
- Sensitivity to latency and liquidity is reported; fill assumptions are included in experiment hash.

**Current:** not implemented; a generic backtester must not be described as an order-book simulator without validating these properties.

---

## L9 — Prospective shadow/paper trial

**Purpose:** observe forward signals and simulated execution on live/appropriately delayed information without capital risk.

### Feature groups

- **Trial protocol:** strategy version, feed, start/end rule, minimum independent signals/trades, required regimes, sampling rule, costs, stop conditions and evaluation plan registered before launch.
- **Decision ledger:** immutable feature snapshot/hash, signal, decision timestamp, strategy build, action intent, expected prices and reference feed status.
- **Paper order lifecycle:** state transitions, simulated accepted/rejected/partial/filled/cancelled events and fill-model version. No broker credentials or actual order route in the paper worker.
- **Prediction/execution reconciliation:** predicted signal horizon, simulated fills/cost, market path, data gaps, fill divergence and delayed event handling.
- **Observation health:** freshness, uptime, missing events, worker restart, clock skew, duplicate signal and trial pause events.
- **Trial closeout:** predeclared evidence sufficiency, protocol deviations, complete observation window and gate result.

### Acceptance criteria

- Trial cannot start without immutable protocol and explicit authority.
- Timer expiry without minimum independent observations yields `INCONCLUSIVE`, never qualified.
- Restart recovers state without duplicate paper order events or losing sequence.
- Every protocol deviation is visible and may invalidate G7.

**Current:** not implemented.

---

## L10 — Portfolio compatibility and risk controls

**Purpose:** determine whether a candidate improves or harms a simulated portfolio under risk constraints.

### Feature groups

- **Portfolio baseline:** frozen incumbent strategy set, weights/exposures, funding/cash assumptions and attribution version.
- **Interaction analytics:** correlation, common factor/market exposure, correlated tail/drawdown overlap, liquidity/capacity competition and concentration.
- **Risk scenario engine:** candidate + incumbent portfolio replay under historical and synthetic stresses; leverage/margin and concentration limits.
- **Allocation proposal:** candidate weight or risk-budget range with constraints, sensitivity, uncertainty, source run hashes and reviewer rationale.
- **Independent limits:** deterministic pre-experiment and simulated pre-trial checks; candidate agent cannot set/raise its own caps.
- **Emergency response:** simulated breach event can suspend eligibility and stop new paper intents pending review.

### Acceptance criteria

- Proposal replays from same candidate, portfolio snapshot, covariance/factor version, and policy.
- Stress reports include joint effects, not just isolated standalone Sharpe.
- Constraint violation rejects or clips according to a documented rule; no optimizer can override hard caps.
- Portfolio proposal is not converted to exchange/broker orders.

**Current:** not implemented.

---

## L11 — Production execution infrastructure (separate future scope)

**Purpose:** define what would be required before the system could submit real orders. This layer is intentionally not delivered as part of the research platform plan's first operational target.

### Feature groups, only after separate approval

- Strategy release/package with exact code, config, data/feature and gate hashes.
- Deployment authorization with owner, environment, permitted instruments, hard limits, allocation, expiry and emergency contact.
- Broker/exchange adapter with explicit order state machine, idempotency key, client order ID, request signing, limits and reconciliation.
- Independent deterministic pre-trade risk validator, kill switch, rate limiter and stale-data guard.
- Secret manager service identity separated from LLM/agent/analytics workers; no key exposed to model context or experiment output.
- Recovery/resync, duplicate prevention, cancel/replace policy, audit, monitoring, rollback and incident drills.

### Acceptance criteria

No implementation begins until legal/compliance scope, security threat model, operational owner, incident response, human authorization and test environment are approved. Backtest/dry-run qualification alone never creates production permission. Until that separate decision, the system must contain no live trading route.

**Current:** absent and explicitly out of scope.

---

## L12 — Edge-decay and operational monitoring

**Purpose:** detect changes in inputs, signals, outcomes, simulated costs, risk and system health, then trigger controlled response.

### Feature groups

- **Baseline registry:** expected signal distribution, cost/slippage, health, risk and performance diagnostics per strategy version, regime and timeframe; baseline and lookback are frozen before monitoring.
- **Data health:** source delay/staleness, missingness, schema changes, clock skew, feature drift and coverage shifts.
- **Strategy health:** signal frequency/magnitude, feature distribution, predictive calibration, outcome distribution, slippage/fill divergence, drawdown and exposure. Use sufficient-sample and seasonality-aware checks.
- **Detection policies:** rule-based thresholds, change-point/drift detectors and false-alarm policy, each versioned and evaluated with simulation/backtests before activation.
- **Action ladder:** alert → data/strategy hold → suspend new paper intents → start revalidation → resume only with current gates and approval → retire after review.
- **Incident lifecycle:** acknowledgement, owner, containment, root cause, affected runs, data correction and invalidation links.

### Acceptance criteria

- Detector input is source-timestamped and every alert links to baseline/policy version and evidence window.
- Monitoring cannot auto-edit strategy parameters or rerun until it passes via the same evidence gates.
- Triggered suspension is idempotent and takes effect before a new simulated intent is accepted.
- False positives, delayed data, regime shifts and restart/replay are included in detector tests.

**Current:** not implemented end-to-end.

---

## L13 — LLM orchestration and bounded agent runtime

**Purpose:** use models for idea generation, planning, retrieval and explanation without giving them system authority.

### Feature groups

- **Provider abstraction:** BYO API settings, provider/model versions, timeout, retry and cost metadata; credentials in secret manager, never payloads.
- **Agent roles:** source analyst, hypothesis proposer, experiment planner, skeptical reviewer, result explainer. Agents have scoped contexts and do not share implicit permissions.
- **Tool gateway:** typed allow-listed tools, object-level authorization, schema validation, output-size limits, budgets and audit log; no raw SQL/shell/arbitrary Python by default.
- **Persistent context:** source citations, experiment IDs, accepted/rejected decisions and scoped project memory with provenance and retention policy.
- **Planner/scheduler:** decomposes work into bounded tasks; respects budgets, concurrency, cooldowns, holdout restrictions and gate dependencies.
- **Human-in-the-loop:** approval request with evidence bundle, diffs and risk; approver action is stored separately from agent output.
- **Adversarial-input handling:** source, model, tool and market strings are explicitly untrusted data; only policy code grants capabilities.

### Acceptance criteria

- Unit and red-team tests show model output cannot select a gate outcome, write lifecycle status, see forbidden data or obtain secrets.
- Tool invocation is attributable to actor, prompt/model, exact arguments hash, authorization policy, result hash and budget charge.
- Repeated provider failure backs off and leaves an explicit task state; no silent degraded-to-deterministic or fake-success fallback.
- Cost and concurrency limits are enforced atomically across workers.

**Current:** Layer 1 has configurable single-step LLM calls; general agent runtime is not implemented.

---

## L14 — Experiment registry and reproducibility

**Purpose:** make every idea, search attempt, run, correction, verdict and transition traceable and replayable.

### Feature groups

- **Identity registry:** source/claim/mechanism/hypothesis/strategy versions, experiment definition, run attempts, parent/child edges and canonical hashes.
- **Manifest store:** ordered features, dataset snapshots, code/container, dependencies/SBOM, parameters, seeds, protocol, engine, execution and cost assumptions, LLM prompt/model, environment and artifact references.
- **Trial ledger:** candidate count, parameter ranges, adaptive search choices, every failed/superseded candidate and holdout accesses.
- **Result archive:** typed metric values with units/methods/periods; immutable raw artifacts in object storage with content hash and retention/licensing policies.
- **Gate and approval ledger:** policy/evaluator versions, evidence hashes, decision/reasons, actor/approver, exceptions/waivers and expiry.
- **Invalidation and correction:** append event explaining impact; mark dependent result/gate bundles stale; schedule new runs rather than modifying history.
- **Reproduction command:** reconstruct exact environment/container and run from manifest; report missing/non-reproducible dependencies explicitly.
- **Query/reporting:** lineage graph; compare runs only where controlled variables match; show experiment denominator and excluded results.

### Acceptance criteria

- Every completed run has a complete manifest or is stored as invalid/incomplete, never silently “reproducible”.
- Content hash verification detects changed source/data/artifacts; conflicting run results are quarantined.
- A cold replay reproduces the expected artifact hash within explicitly declared deterministic/numeric tolerance.
- Search and data access audit proves the final holdout was not accessed by proposal agents.
- Failed and negative results remain addressable after strategy retirement.

**Current:** partial persistence foundation: Layer 2 stores runs/results/artifacts/trace/verdicts; full manifest, trial denominator, immutable gate registry and holdout access ledger are planned.

---

## Cross-layer execution graph and typed outcomes

The orchestration graph is a directed acyclic graph for one experiment version; research feedback creates a new child hypothesis or experiment, never a cycle that mutates the old run:

```text
ResearchTask
 → EvidenceBundle
 → HypothesisDraft
 → StrategyVersion
 → ExperimentDefinition + AnalysisPlan + HoldoutReservation
 → DatasetSnapshot + QualityReport
 → FeatureArtifact
 → BacktestRun + ResultArtifact
 → StatisticalBundle
 → RobustnessBundle
 → ExecutionSimulationBundle
 → PortfolioRiskBundle
 → HumanAuthorization
 → PaperTrial + ObservationEvents
 → ForwardValidationBundle
 → OperationalReadinessBundle
 → QUALIFIED (simulated eligibility only)
 → HealthEvents → SUSPENDED / REVALIDATION / RETIRED
```

At every arrow, the receiving service checks schema, identity, manifest hash, allowed state, actor, idempotency key and evidence references. A missing/invalid output stops that branch with an explicit failure category. A retry is a new attempt attached to the original node. A research revision or changed protocol is a child node with a rationale.

### Outcome vocabulary (separate dimensions)

Do not collapse operational execution, scientific result, test validity and lifecycle into one status:

- **Run execution:** `queued | leased | running | completed | failed | cancelled | timed_out`.
- **Test validity:** `valid | invalid | incomplete | not_measurable`.
- **Evidence outcome:** `supports | refutes | inconclusive | not_evaluated`.
- **Gate decision:** `pass | fail | incomplete | inconclusive | waived_with_exception`.
- **Strategy lifecycle:** `DISCOVERED | FORMALIZED | RESEARCHING | BACKTESTING | VALIDATING | STRESS_TESTING | EXECUTION_SIMULATION | DRY_RUN | QUALIFIED | REJECTED | SUSPENDED | RETIRED`.

Example: a job can be `completed` at the run level, `valid` as a test, `inconclusive` as evidence, fail G4 as a promotion gate, and leave the strategy in `VALIDATING`. These are all simultaneously true and should persist independently.
