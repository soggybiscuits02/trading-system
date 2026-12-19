# Low-Level Design

**Status:** Proposed target design, to be implemented in slices. Existing capabilities are marked **Current**; anything else is **Planned**. This specification is not a claim that data adapters, backtest execution, autonomous scheduling, dry-run deployment, or portfolio simulation exist today.

See [HLD](HLD.md) for system boundaries, [Layer-by-Layer Plan](LAYER_PLAN.md) for end-to-end dependencies and release waves, [Layer-Level Feature Specifications](LLD_LAYERS.md) for detailed behavior and acceptance criteria for L1–L14, and [README](../README.md) for project status.

## 1. LLD objectives

Specify the contracts and invariants that make the long-term design implementable:

- durable strategy lifecycle and experiment identity;
- deterministic promotion-gate evaluation;
- controlled and reproducible experiment requests;
- isolated agent-to-tool orchestration;
- evidence-safe results and analyst conclusions;
- concurrency, failure, recovery, and audit semantics.

The initial implementation should extend current contracts where compatible, not silently rewrite or discard existing Layer 1 and Layer 2 history.

## 2. Bounded contexts and modules

| Module | Responsibility | Current state |
|---|---|---|
| `research` | Sources, claims, mechanisms, hypotheses, formal specs, critique | **Current:** `layer1/` |
| `integrity` | Research protocol audit and leakage/validity checks | **Current foundation:** `layer1/integrity.py`, evidence ledger |
| `strategy` | Versioned strategy lifecycle and transition authority | **Planned** |
| `data_catalog` | Dataset discovery, immutable snapshots, quality and point-in-time guarantees | **Planned** |
| `features` | Versioned feature transforms and availability-time contracts | **Planned** |
| `experiments` | Protocol, experiment/run identity, worker jobs, artifacts | **Partial:** queue/run schema and `layer2/runner.py` |
| `engines` | Typed engine adapter and capability validation | **Partial:** `layer2/rbi_adapter.py`; no real engine included |
| `validation` | Statistical, robustness, execution, and gate evaluation | **Partial:** current analyst is not the full validation framework |
| `paper` | Prospective signal/fill simulation and observation qualification | **Planned** |
| `portfolio` | Portfolio simulation, exposures, risk contributions, allocation proposals | **Planned** |
| `orchestrator` | Durable schedule, task dependencies, agent runtime, budgets | **Planned** |
| `governance` | Audit, approvals, policy versions, suspend/retire, revalidation | **Partial:** existing result analyst and trace are foundations |

Start as explicit Python modules in a modular monolith. Database schemas, package interfaces, and worker identities define the boundaries. Extract services only when scaling or security isolation justifies it.

## 3. Core domain model

### 3.1 Entity relationships

```text
Source ──< EvidenceClaim ──< Mechanism ──< Hypothesis ──< StrategyVersion
                                       │                       │
                                       └──< FailureKnowledge  │
                                                               ▼
                                                      ExperimentDefinition
                                                               │
                                                 1 ───────────< Run
                                                               │
              DatasetSnapshot ─────────────────────────────────┤
              FeatureVersion ──────────────────────────────────┤
              Code/Config/Dependency Manifest ─────────────────┤
                                                               ▼
                                                  Results + Artifacts
                                                               │
                            GateEvaluation <── ValidationBundle
                                  │
                           ApprovalDecision
                                  │
                   StrategyLifecycleTransition
                                  │
                     PaperTrial / PortfolioProposal
```

A hypothesis is a research claim. A strategy version is an executable, fully specified candidate. An experiment definition is a frozen question and protocol. A run is one attempt to execute it. These are separate identities so changing test conditions does not rewrite the hypothesis or strategy.

### 3.2 Primary entities

**Source**

- `source_id`, source type, title/author/publisher, canonical URI or secure object reference.
- `content_sha256`, acquired timestamp, publication timestamp when known, source tier, license/rights, sensitivity classification.
- Immutable source body/snapshot where storage is permitted; references and excerpts where it is not.

**EvidenceClaim**

- `claim_id`, `source_id`, location/section reference, exact or normalized statement.
- `claim_type`: `fact`, `author_claim`, `empirical_result`, or `model_inference`.
- Confidence/strength is provenance metadata, not truth. Model inferences always identify model and prompt version.

**Hypothesis**

- `hypothesis_id`, parent mechanism, statement, causal rationale, predicted observation, null, scope, candidate variables, source/evidence links.
- `invalidation_conditions`, known confounders, novelty/search context, and lifecycle state.

**StrategyVersion**

- `strategy_id`, monotone `version`, immutable serialized strategy contract and content hash.
- Explicit market/universe, bar/event frequency, feature references, signal logic, entry/exit or measurement rule, sizing, exposure, horizon, instrument eligibility, and risk constraints.
- Must state whether it describes a tradable strategy or a predictive/mechanism test only. A relationship hypothesis must not be silently converted to a position rule.

**ExperimentDefinition**

- Stable `experiment_id`, `strategy_version_id`, hypothesis/research provenance, protocol version, purpose (`exploration`, `validation`, `confirmation`, `replication`, `stress`, or `paper`).
- Frozen dataset snapshot, date range and splits, feature version, engine and version, parameters, seed, execution and cost models, benchmark, and validation plan.
- Every field that affects results contributes to a canonical hash. A changed field creates a new definition or an explicitly linked replication.

**Run**

- `run_id`, `experiment_id`, attempt number, execution backend/version, worker identity, state, timestamps, lease/failure details.
- Data/code/config/dependency/feature/spec hashes and a complete run manifest.
- A failed infrastructure run is not a failed strategy. A completed test may still be invalid or inconclusive.

**ValidationBundle**

- Typed raw metrics, period/regime breakdowns, uncertainty, statistical adjustments, execution diagnostics, data-quality report, benchmark and attribution results.
- Validity findings and method/version metadata. Raw metrics are not a promotion decision.

**GateEvaluation / ApprovalDecision**

- Gate name, policy ID/version/hash, subject version and evidence references, deterministic outcome, reason codes, evaluator version, timestamp.
- Approval records actor, role, decision, rationale, expiration/scope, and exact gate bundle hash approved.

**PortfolioProposal**

- Candidate set, current simulated portfolio version, assumptions, stress set, target weights/risk contribution proposal, constraints and report hashes.
- Proposal only; never an order instruction.

### 3.3 Canonical identity

Use canonical JSON serialization (stable key order, normalized numeric representation, explicit units) before hashing. Hashes use SHA-256. A manifest hash covers all result-affecting inputs; a run cannot omit an input merely because its current value is a default.

The experiment identity includes at minimum:

```text
strategy_version_hash
hypothesis_id + research provenance
protocol and split definitions
universe + market/venue + instrument metadata snapshot
dataset_snapshot_hash + point-in-time policy
feature_definition_hash + dependency hashes
engine name/version + code/container digest
parameters + random_seed
execution_model + cost_model + benchmark
```

Two results are comparable only when the declared comparison protocol says which differences are intended and all other controlled fields match.

## 4. Strategy contract

### 4.1 Proposed typed shape

This is an illustrative payload shape, not the current `RuleSpec` schema:

```yaml
contract_version: strategy/v1
strategy_id: STR_...
version: 1
hypothesis_id: H...
research_provenance:
  research_id: R_...
  source_ids: [SRC...]
  model_id: provider/model
  prompt_version: prompt/v...
claim:
  statement: "A measurable claim with a bounded scope"
  mechanism: "Causal path expected to produce the observation"
  null: "Expected result under no claimed effect"
  invalidation_conditions: ["A predeclared falsifier"]
market:
  asset_class: crypto_perpetual
  venue_scope: [venue-id]
  instruments: [BTC-USDT-PERP]
  timeframe: 1h
  decision_clock: bar_close
features:
  - id: feature-name
    version: sha256:...
    available_at: bar_close
rule:
  kind: signal_or_relationship_test
  expression: typed-expression-or-registered-function
  parameters: {}
execution:
  order_type: market
  decision_to_order_latency_ms: 250
  fill_policy: next_eligible_event
costs:
  fee_schedule_id: venue-fees-v...
  spread_model: versioned-model-id
  slippage_model: versioned-model-id
  funding_or_borrow_model: versioned-model-id
risk:
  leverage_limit: explicit-value-or-not-applicable
  exposure_limits: {}
  sizing_rule: explicit-rule-or-not-applicable
```

### 4.2 Validation rules

- Strict schema: reject unknown keys and implicit units.
- No free-form executable Python in a strategy contract. Expressions refer to a versioned, allow-listed DSL or registered feature/rule implementation.
- All referenced instruments, features, calendars, and cost schedules must resolve to versioned registry entries.
- Every feature has `available_at` semantics; a feature unavailable at decision time fails validation.
- Strategy rules must distinguish indicator observation from actionable signal and position sizing.
- `null` and invalidation conditions are required; an expected return or target Sharpe is not a hypothesis field.
- A test-only relationship contract cannot be presented as a tradable strategy without a new strategy version and explicit transformation rationale.

## 5. Strategy lifecycle

### 5.1 States

Strategy state and run state are independent.

```text
DISCOVERED
  → FORMALIZED
  → RESEARCHING
  → BACKTESTING
  → VALIDATING
  → STRESS_TESTING
  → EXECUTION_SIMULATION
  → DRY_RUN
  → QUALIFIED

Any non-retired active candidate → REJECTED | SUSPENDED | RETIRED
SUSPENDED → VALIDATING (new evidence and explicit resume authorization)
REJECTED → FORMALIZED only by a new strategy version/research decision
RETIRED is terminal; revival creates a new strategy identity linked to history.
```

Implementation may combine adjacent work states initially, but the audit model must retain gate-by-gate evidence and must not imply that a skipped state passed.

### 5.2 Transition rules

| From | To | Required evidence / authorization | Owner |
|---|---|---|---|
| `DISCOVERED` | `FORMALIZED` | Valid contract, source provenance, mechanism, null, falsifier | Research service; optional human review |
| `FORMALIZED` | `RESEARCHING` | Integrity preflight and approved data access | Orchestrator after deterministic checks |
| `RESEARCHING` | `BACKTESTING` | G1 and G2 pass, frozen protocol and dataset | Gate Authority |
| `BACKTESTING` | `VALIDATING` | Run completed, result schema valid, no engine/data failures | Experiment service |
| `VALIDATING` | `STRESS_TESTING` | G3/G4 policy result permits further testing | Gate Authority |
| `STRESS_TESTING` | `EXECUTION_SIMULATION` | G5 pass; tested assumptions and capacity scope declared | Gate Authority |
| `EXECUTION_SIMULATION` | `DRY_RUN` | G6 pass, operational check, explicit human approval | Gate Authority + authorized reviewer |
| `DRY_RUN` | `QUALIFIED` | G7 and G8 pass; minimum sample criteria met; approval recorded | Gate Authority + authorized reviewer |
| Active | `SUSPENDED` | Drift, stale data, unexplained discrepancy, incident, or risk breach | Deterministic monitor; human notified |
| Active | `REJECTED` | Failed predeclared gate with reason and evidence | Gate Authority |
| Active | `RETIRED` | Explicit retirement rationale and actor | Authorized human |

No direct `BACKTESTING → QUALIFIED` transition. A new policy version must not be applied retroactively to make old runs pass without recording a new evaluation.

### 5.3 Transition transaction

A transition command writes in one transaction:

1. Lock strategy lifecycle row and verify expected state/version.
2. Resolve evidence and policy versions; verify all required gates.
3. Validate actor/role and approval scope if required.
4. Append a transition event and update the current projection using optimistic version checks.
5. Append an outbox event for downstream scheduling/notification.

On any failure, commit none of the writes. State update is idempotent by `command_id`.

## 6. Experiment protocol and validation

### 6.1 Required protocol sections

1. **Claim** — hypothesis ID, explicit null, predeclared primary endpoint/metric and falsifier.
2. **Population** — market, venue, instrument universe, inclusion/exclusion rules, survivorship policy.
3. **Temporal design** — train/validation/test windows, walk-forward scheme, purge/embargo, horizon, event ordering.
4. **Data** — immutable snapshot, checksums, coverage, correction policy, point-in-time guarantees, quality report.
5. **Features** — ordered feature definitions, parameters/lookback, code/dependency hashes, availability timestamps.
6. **Execution** — signal time, order type, fill model, partial/reject/cancel behavior, latency and capacity.
7. **Costs** — fees, spread, slippage/impact, funding/borrow, exchange constraints, currency conversion.
8. **Statistics** — primary test, sampling unit, null distribution, confidence interval method, selection count, multiple-testing method, stopping rule.
9. **Robustness** — preregistered parameter neighborhood, regimes, alternate periods/data, cost/delay/missingness stress.
10. **Reproducibility** — random seed, code/container, config, dependencies, engine version, artifact retention.

Unknown fields are rejected. A field may be explicitly not applicable with a rationale, but an empty object is not evidence that an assumption is controlled.

### 6.2 Data quality and point-in-time checks

The data-validation service emits a typed report:

```text
snapshot_id, snapshot_hash, schema_version, source_lineage
instruments_requested, instruments_present, coverage_by_instrument
missing_intervals, duplicate_count, timestamp_order_errors
staleness_summary, outlier_events, adjustment_policy
availability_time_checks, survivorship_policy, corrections_watermark
status: pass | warn | fail
findings[]: code, severity, interval/instrument, details_ref
validator_version, created_at
```

`fail` blocks the test. `warn` is allowed only by a policy that names the warning and the affected interpretation. The feature engine receives only data at or before the decision timestamp; future rows are not exposed through the worker interface.

### 6.3 Statistical policy

Statistics are selected and versioned per design. The report can include walk-forward folds, bootstrap confidence intervals, multiple-test correction, PBO, Deflated Sharpe Ratio, White's Reality Check, regime breakdowns, and sample-size diagnostics where appropriate.

The system must record all candidate trials and search dimensions, including failed runs and agent proposals that reached execution. Do not treat methods as interchangeable or claim that a single corrected p-value resolves arbitrary selection bias. Statistical policy defines eligibility criteria *before* the evaluation data is read.

### 6.4 Result contract

Use a strict, versioned Pydantic model for adapter outputs. Suggested top-level shape:

```json
{
  "result_contract_version": "run-result/v1",
  "status": "completed",
  "outcome": "inconclusive",
  "manifest_hash": "sha256:...",
  "metrics": {
    "gross_return": null,
    "net_return": null,
    "trade_count": 0,
    "max_drawdown": null,
    "sharpe": null,
    "p_value": null
  },
  "attribution": {
    "market_exposure": null,
    "factor_exposure": {},
    "mechanism_consistent": null
  },
  "diagnostics": [],
  "artifacts": [{"uri": "object://...", "sha256": "...", "media_type": "..."}]
}
```

Null means not measured, not zero. Every metric declares units, period, annualization, aggregation, cost treatment, and method. Store raw per-period series/artifacts separately from summary metrics. Reject NaN/Infinity, unknown required units, impossible type conversions, or an outcome inconsistent with run status. The current `RunOutcome` is a smaller existing contract and must be migrated deliberately if adopted.

## 7. Promotion gates

### 7.1 Gate evaluation interface

```python
class GatePolicy(Protocol):
    gate_id: str
    version: str
    def evaluate(self, subject: GateSubject, evidence: EvidenceBundle) -> GateDecision: ...

class GateDecision(BaseModel):
    gate_id: str
    policy_version: str
    outcome: Literal["pass", "fail", "incomplete", "inconclusive"]
    reason_codes: list[str]
    evidence_hashes: list[str]
    evaluator_version: str
    evaluated_at: datetime
```

The evaluator is deterministic, side-effect-free, and has no LLM dependency. It cannot fetch arbitrary evidence on its own. The Gate Authority validates referenced evidence and persists the decision. A human may approve a transition where policy requires it, but cannot edit a computed gate result; a waiver creates a clearly marked exception record and never changes the original decision.

### 7.2 Gate evidence mapping

- **G1 Research validity:** structured claim, plausible causal chain, null, falsifier, scoped literature/failure search, no hidden degrees of freedom.
- **G2 Data validity:** complete dataset identity and point-in-time report, feature availability, no unresolved quality failure.
- **G3 Backtest validity:** reproducible manifest, accounting reconciliation, declared complete costs, no lookahead or order-time contradiction.
- **G4 Statistical validity:** independent test provenance, uncertainty and selection correction, declared minimum independent observations, stopping rule obeyed.
- **G5 Robustness:** all preregistered stress dimensions run; aggregate result cannot hide failed required cases.
- **G6 Execution validity:** fill/latency/capacity diagnostics within declared bounds; simulator capability matches requested model.
- **G7 Forward validation:** fixed prospective window or event-count protocol, sufficient independent observations, signal-to-fill and cost reconciliation, no material operating incident.
- **G8 Operational readiness:** recovery drill, monitoring/alert coverage, risk limits, owner, rollback/suspend path, reproducible build, approval.

Gate thresholds are configuration, versioned and hashed. There are no universal numerical thresholds in this document; domain owners must specify them and preregister them before testing.

## 8. Engine and tool interfaces

### 8.1 Research engine adapter

The adapter is a process boundary, not merely a Python plugin when accepting third-party code. A production engine declares:

- stable engine ID/version and container or binary digest;
- supported data/feature interfaces, instruments, resolutions, execution models, cost models, and statistics;
- deterministic/reproducibility guarantees and any known nondeterminism;
- resource requirements and isolation class;
- input schema versions and output schema versions.

Invocation contract:

```text
RunRequest(manifest_ref, authorized_data_ref, result_contract_version)
    → RunAccepted(run_id, worker_job_id)
    → RunProgress(run_id, stage, timestamp) [optional]
    → RunCompleted(run_id, result_ref, result_hash)
      | RunFailed(run_id, typed_error, retryability)
```

The worker gets read-only access to only the declared input snapshots and a write-only artifact location for that run. It has no LLM credentials, production DB superuser, or unrestricted internet.

### 8.2 LLM tool contract

Agents call named tools, never arbitrary database or shell operations. Proposed tools include:

- `search_knowledge(query, project_scope)` — returns cited records and IDs.
- `propose_hypothesis(evidence_ids, structured_claim)` — writes a draft only.
- `request_experiment(hypothesis_id, experiment_plan)` — validates schema and queues a proposal; cannot run without gate clearance.
- `inspect_run(run_id)` — returns permitted summary, not sealed holdout data unless explicitly authorized.
- `request_replication(parent_run_id, rationale, changed_factor)` — creates a linked draft experiment.
- `summarize_validation(bundle_id)` — produces a non-authoritative narrative with citations.

Tool gateway enforces user/project authorization, schemas, rate/cost budgets, quotas, timeouts, output size, idempotency, and audit logging. Source text and tool responses are tagged as untrusted content and cannot alter tool permissions.

### 8.3 Human approval interface

Approval binds to an immutable tuple: subject ID/version hash, gate bundle hash, action, environment, limits, approver identity/role, timestamp, expiry, and optional rationale. Any changed artifact invalidates the approval for that changed subject. Revoke and emergency suspend are explicit actions.

### 8.4 Third-party component integration contracts

No listed project is a hard dependency until a compatibility, license, security, and reproducibility spike is accepted. Imports are hidden behind project-owned protocols; the core domain and gate package must run in tests without Qlib, ArcticDB, Spark/Flint, OCaml Incremental, or GS Quant installed.

#### Capability mapping

| Target layer | Candidate use | Integration status / explicit boundary |
|---|---|---|
| **L1 research** | RD-Agent research/factor proposal workflow | Proposal adapter only. Translate outputs to our hypothesis contract and preserve prompt, model, source, and trial lineage. No state promotion. |
| **L2 strategy specification** | Project-owned strict strategy contract | Keep our schema and validator authoritative. Do not treat another tool's config or generated Python as a vetted strategy. |
| **L3 data** | ArcticDB for versioned snapshots; Flint where Spark temporal processing is needed | Separate `DatasetSnapshotProvider` from transforms. ArcticDB versioning/time-travel is not accepted as bitemporal semantics until tested for valid/event time, known/system time, correction time, and exact snapshot replay. Flint is a Spark library whose upstream README lists Spark 2.3/2.4; support/build compatibility is an explicit stop/go decision. |
| **L4 features** | Qlib handlers or Flint time-series joins | Return feature values plus feature-definition hash and `available_at` policy. Check timestamp ties, backward-only semantics, tolerance, missingness, and corrected/revised source rows. An as-of join cannot certify upstream data correctness. |
| **L5 backtest** | Qlib as an experiment/backtest adapter for supported workflows | Capability-match the requested instrument, order, fills, costs, and accounting. Do not claim queue position, impact, latency, or partial-fill realism unless adapter tests establish it. |
| **L6 statistical validation** | Qlib experiment outputs may feed our validator | Gate implementation stays project-owned. Every trial/search dimension must be enumerated; Qlib Recorder is artifact provenance support, not proof of independent OOS validity. |
| **L7 robustness** | RD-Agent/Qlib generate candidate perturbations; project-owned stress policy evaluates them | Search generation may be adaptive; confirmatory evaluation must use preregistered criteria and protected data. Record all trial attempts. |
| **L8 execution simulation** | No listed project is accepted as a full fill simulator | Define and validate a dedicated event/fill-model adapter. A backtest framework is not presumed to simulate exchange microstructure correctly. |
| **L9 paper / dry run** | No listed project is the lifecycle authority | Project-owned prospective observation ledger records decision-time inputs, simulated orders/fills, market references, costs, health, and eligibility evidence. |
| **L10 risk / portfolio** | Qlib portfolio utilities; selected GS Quant analytics where accessible | Use as analytical inputs only. Enforce hard caps and portfolio gate in our deterministic risk service. Validate Goldman API access/terms per feature; no client secrets go to research agents or workers. |
| **L11 production execution** | None from this candidate set | No broker/exchange order adapter is in scope for this initial system. Keep research workers unable to submit orders. |
| **L12 monitoring / edge decay** | Incremental as an optional reactive computation primitive | Feed only validated, timestamped values into derived-state graph. It is not a drift detector or monitoring product; our monitor owns baselines, thresholds, alerts, suspend and revalidation. Incremental is OCaml, so use a sidecar boundary only if measured latency/compute benefit offsets operational cost. |
| **L13 LLM orchestration** | RD-Agent concepts or selected agent components | Integrate through typed, allow-listed tools. Our scheduler, credentials, policy, approvals, and gate authority remain separate. |
| **L14 experiment registry** | Qlib Recorder as an optional artifact adapter | Mirror immutable artifacts/metadata into our canonical experiment registry with hashes and stable IDs. Do not use a mutable external recorder as the only audit record. |

#### Project-owned protocols

```python
class DatasetSnapshotProvider(Protocol):
    def resolve(self, request: DatasetRequest) -> DatasetSnapshot: ...
    def verify(self, snapshot: DatasetSnapshot) -> DatasetVerification: ...

class FeatureEngine(Protocol):
    def build(self, snapshot: DatasetSnapshot, spec: FeatureSpec) -> FeatureArtifact: ...

class ResearchEngineAdapter(Protocol):
    def capabilities(self) -> EngineCapabilities: ...
    def submit(self, manifest: RunManifest) -> EngineSubmission: ...
    def collect(self, submission: EngineSubmission) -> EngineResult: ...
```

`DatasetSnapshot` must distinguish at least:

```text
snapshot_id, content_hash, storage_backend, backend_version
market_event_time range and timezone
source_published_at / event_time (valid time)
first_observed_at / ingested_at (system or known-at time)
revision/correction policy and snapshot/as-of selector
instrument metadata version, schema and coverage hash
```

The resolver pins exact version/snapshot identifiers before a run. Feature transforms receive the pinned immutable snapshot, never a “latest” alias. The feature artifact records both its input snapshot hash and feature code/config hash.

For every temporal join implementation, declare `direction` (typically backward-only for decision-time features), exact-match policy, maximum age/tolerance, duplicate/tie resolution, null behavior, and timestamp precision. Test backfilled/revised rows whose event time precedes the decision but whose known-at time follows it; those revisions must not appear in historical decision-time features.

#### Candidate-specific controls

- **Qlib + RD-Agent:** Pin repository/package version, scenario, configuration, prompt/model, and all artifact dependencies. Adapt only structured outputs. Disable direct access to the final holdout and register each proposed and executed candidate. Qlib's recorder can be mirrored; our registry remains canonical. Rolling retraining must be reported as retraining, not used as evidence of edge persistence.
- **ArcticDB:** Before selection, legal review the exact version/terms. Upstream currently describes its license as Business Source License 1.1 with production-use restrictions/terms; source availability is not equivalent to an unrestricted OSI open-source production license. Prove required snapshot immutability and event-time/known-at-time semantics in a prototype. If the license or semantics do not fit, use another storage layer without changing experiment contracts.
- **Flint:** Resolve Scala, Spark, JVM, Python-binding and data-format versions in a disposable integration spike. Pin the exact build. Compare join semantics against a small reference implementation and measure leap seconds/timezones, ties, tolerance, late data, corrections, and point-in-time behavior. Reject if the old Spark dependency cannot be safely supported.
- **Incremental:** Keep in-memory graph state non-authoritative and rebuildable from persisted events. A computation graph may update derived signals efficiently, but monitor decisions and strategy state transitions are persisted and evaluated independently. Assess OCaml serialization, process supervision, restart/replay, and operational ownership before adoption.
- **GS Quant:** Separate local/library-only calculations from endpoints that need Goldman credentials. Resolve API eligibility, data entitlements, service terms, and export restrictions before a prototype. Credentials live in a vault-backed service identity; they are never supplied in prompts, job payloads, or experiment artifacts.

#### Integration gate

A candidate adapter is eligible for a production trial only after it passes all of:

1. License/terms and data-rights review, including redistribution and hosted use.
2. Dependency and vulnerability review; pinned, reproducible build and SBOM.
3. Capability matrix proving the exact requested use case is supported.
4. Deterministic golden-fixture equivalence and failure-mode tests.
5. Provenance manifest and artifact-hash round-trip into our registry.
6. Isolation test proving the adapter cannot bypass a gate, access unrelated secrets, or write another run's result.
7. Operational runbook, upgrade policy, support owner, and exit strategy.

## 9. Persistence and migrations

### 9.1 Current schema foundations

Current SQL is split across `db/schema.sql`, `db/schema_evidence_ledger.sql`, and `db/schema_experiment.sql`. Existing records include sources, notes, hypotheses, versions, research identity, experiment queue, failures, evidence/integrity additions, experiment runs/results/artifacts, traces, analyst verdicts, and backend catalog.

### 9.2 Planned additions

Do not apply names below without a migration/ADR; these are logical tables, not implemented schema commitments:

- `strategies`, `strategy_versions`, `strategy_state_events`
- `dataset_snapshots`, `dataset_quality_reports`, `feature_versions`
- `experiment_definitions`, `experiment_protocols`, `experiment_manifests`
- `validation_bundles`, `gate_policies`, `gate_evaluations`, `approval_decisions`
- `paper_trials`, `paper_observations`, `portfolio_snapshots`, `portfolio_proposals`
- `job_outbox`, `worker_leases`, `idempotency_records`
- `agent_sessions`, `tool_invocations`, `budget_events`, where durable agent history is required

Use database migrations with checksums and compatibility tests instead of relying on ad hoc schema mutation. Prefer append-only event records for decisions and a rebuildable current-state projection. Apply retention and deletion rules to source bodies and market data consistent with licenses; keep non-sensitive provenance and hashes when the body must be deleted.

### 9.3 Database invariants

- Foreign keys bind a run to exactly one experiment definition, strategy version, hypothesis version, and data snapshot.
- Frozen identity fields cannot be updated after a run is accepted.
- One idempotency key maps to one canonical request hash; reuse with different content is rejected.
- Terminal run status cannot return to running. A retry creates a new attempt linked to its parent.
- Gate evidence and approval references cannot be edited after evaluation; corrections append a new version.
- `QUALIFIED` projection requires all required current-version gates and approvals; any newer invalidating event can suspend eligibility.
- `is_real_engine`/capability flags are operator-visible metadata, not sole proof of correctness. A result must pin the actual engine digest.

## 10. Job scheduling and failure semantics

### 10.1 Job envelope

```json
{
  "job_id": "JOB_...",
  "job_type": "backtest | validation | stress | paper_observation",
  "subject_id": "EXP_...",
  "subject_hash": "sha256:...",
  "requested_by": "actor-or-service-id",
  "idempotency_key": "...",
  "priority": "normal",
  "resource_class": "cpu-small",
  "attempt": 1,
  "created_at": "..."
}
```

Use transactional outbox: persist the command and outbox row in one transaction; dispatcher publishes at least once; consumer deduplicates by `job_id` and `subject_hash`.

### 10.2 Failure classification

| Kind | Example | Run result | Retry policy |
|---|---|---|---|
| `transient_infrastructure` | worker lost, temporary object-store outage | Failed attempt; no scientific conclusion | Bounded retry as a new attempt, retaining lineage |
| `permanent_input` | corrupt snapshot, invalid contract | Failed/invalid; gate blocked | No automatic retry until input/version changes |
| `engine_error` | adapter crashed, output malformed | Failed; no metrics promoted | Retry only under explicit engine/idempotency policy |
| `invalid_test` | leakage, incomplete costs, test protocol violated | Invalidated/inconclusive | Requires protocol/data correction and a new run |
| `refuted` | valid test contradicts claim | Completed, refuted evidence | No retry merely to seek a better result; new rationale required |
| `inconclusive` | inadequate sample or weak discrimination | Completed, inconclusive | Schedule only a preregistered extension/replication |

Do not conflate `failed` with `refuted`. Retry workers never overwrite prior outputs. Stale leases are reconciled into a typed event; they are not silently marked complete.

### 10.3 Retry and duplicate protection

- A job claim uses a lease with owner, heartbeat, expiry, and attempt ID.
- The database transaction marks the job accepted before execution starts.
- A lease expiry triggers reconciliation: inspect artifacts and engine idempotency, then either resume safely or create a new attempt.
- Result persistence validates run ID and manifest hash; a worker cannot write a result for another run.
- Duplicate result with identical hash is idempotent; a conflicting hash is a security/integrity incident and is quarantined.

## 11. API design (proposed)

Keep existing Layer 1 endpoints backward-compatible. New API groups should be versioned under `/api/v1` and use structured error responses.

| Endpoint | Purpose | Mutability |
|---|---|---|
| `POST /api/v1/strategies` | Create a strategy draft from a hypothesis | Append/version |
| `POST /api/v1/strategies/{id}/versions` | Create immutable strategy version | Append-only |
| `GET /api/v1/strategies/{id}` | Read lifecycle projection and evidence refs | Read |
| `POST /api/v1/experiments` | Validate and register frozen experiment definition | Idempotent append |
| `POST /api/v1/experiments/{id}/runs` | Request run, subject to gates and queue policy | Idempotent command |
| `GET /api/v1/runs/{id}` | Read status, manifest, typed result and artifact refs | Read |
| `POST /api/v1/runs/{id}/invalidations` | Withdraw result with typed reason and authority | Append-only |
| `POST /api/v1/strategies/{id}/gate-evaluations` | Request deterministic gate evaluation | Append-only |
| `POST /api/v1/approvals` | Record approval/denial bound to evidence hashes | Append-only |
| `POST /api/v1/strategies/{id}/suspend` | Emergency/reasoned suspension | Idempotent append |
| `POST /api/v1/portfolio-proposals` | Simulate proposed candidate set and allocation | Simulation only |

Every write requires actor, idempotency key, request hash, schema version, and audit context. Error codes distinguish validation, authorization, policy denial, stale version, and transient infrastructure. Avoid an API that lets an agent directly set a strategy state.

## 12. Security model

### Roles

- **Reader:** view permitted research and report artifacts.
- **Researcher:** create hypotheses, strategy drafts, and experiment proposals.
- **Worker:** claim only assigned jobs; read exact dataset references; write scoped artifacts/results.
- **Gate service:** evaluate policy and append gate results; cannot alter source evidence or strategy contracts.
- **Approver:** approve only specified action/environment/limit scopes.
- **Policy administrator:** version policies; cannot rewrite historical gate decisions.
- **Auditor:** read all authorized immutable events and verification evidence.

Separate service identities and DB roles. Approval and policy administration should not share ambient agent credentials.

### Sandbox

- Run engine code in a container/VM with non-root UID, read-only root filesystem, per-job temp volume, cgroups/resource quota, timeout, seccomp or equivalent, and restricted network egress.
- Mount only the run's authorized immutable inputs. Do not mount database socket, host credentials, LLM key, or unrelated project data.
- Scan images/dependencies, pin digests, preserve software bill of materials, and sign released worker images.
- Redact exception strings and command output for secret patterns before persistence; never put keys in prompts or URLs.

## 13. Observability and audit

Every request/job/run has a correlation ID propagated across API, queue, worker, storage, validator, analyst, and gate. Structured events include actor, action, subject/version hash, policy version, timestamp, result, reason code, and related artifact hashes.

Operational metrics include queue age, job duration, retries, stale leases, worker resource consumption, provider spend, data freshness, quality failures, tool invocation denials, and alert acknowledgement. Strategy metrics live in the experiment result store and are never mixed with service SLOs.

Required alerts include: data stale or quality failed; unexpected schema/feature drift; worker crash/lease expiry; result manifest mismatch; repeated adapter errors; budget overrun; gate policy changed; paper simulator divergence; candidate health breach; unauthorized tool/approval attempt. Alert actions may block, pause, or suspend; they never promote.

## 14. Test and verification strategy

### Unit tests

- Canonicalization and hashing are stable across process/platform versions.
- Contract validation rejects unknown fields, units, features, and missing nulls.
- Gate evaluators are pure and deterministic for fixed inputs/policy version.
- Statistical calculations have reference fixtures and independent numeric verification.
- LLM tool gateway refuses undeclared tools and malformed output; injection strings remain inert.

### Database integration tests

- Lifecycle transition race, optimistic version conflict, atomic outbox write, idempotency collision.
- Immutable run manifests and append-only result/gate/approval behavior.
- Failure rows persist without fabricated results; refutations write negative knowledge.
- New gate failures revoke eligible state; policy changes do not silently re-evaluate historical runs.
- Queue retry, lease expiry, conflicting result hashes, and recovery behavior.

### Engine and data contract tests

- Golden fixtures for timestamps, corporate actions, funding, delistings, gaps, duplicates, and point-in-time joins.
- No look-ahead: perturb future input values and prove earlier outputs unchanged.
- Accounting conservation and fee/slippage application on hand-calculated tiny examples.
- Adapter determinism for fixed manifest and seed; deterministic replay hashes match.
- Explicit expected failure for unsupported order types/features rather than silent substitution.

### End-to-end tests

A synthetic, non-market dataset exercises source → hypothesis → frozen experiment → worker → typed result → gates → simulated dry-run state. Fixtures are labeled synthetic; no synthetic outcome is presented as strategy evidence. Chaos tests kill workers at every boundary and verify no duplicate promotion, lost audit record, or false completion.

## 15. Acceptance criteria for the first implementation increments

1. **Lifecycle/registry:** every strategy/run has immutable identity, complete audit event, explicit current state, and tested legal transitions.
2. **Gate authority:** a model cannot change or bypass a deterministic gate; all evidence and policy versions are pinned.
3. **Experiment manifest:** a run can be reproduced from its stored manifest, or clearly reports which dependency/data is unavailable.
4. **Queue safety:** competing workers cannot execute the same attempt; expired work is reconciled visibly; retries create new attempts.
5. **Result honesty:** invalid, failed, refuted, inconclusive, and measured-zero outcomes are distinguishable and queryable.
6. **Anti-overfit controls:** every executed candidate trial is counted; confirmatory data access is controlled; selection correction and stopping rule are in the record.
7. **No accidental production trading:** no order-submission capability or credentials exist in research/simulation workers.
8. **Reproducible deployment:** schema migration, worker image, configuration, and rollback can be tested and audited.

## 16. Implementation order

1. Document and test current schema application, contracts, and existing Layer 1/Layer 2 boundaries.
2. Add immutable strategy version and lifecycle event model; define migration and compatibility strategy.
3. Add experiment definition/manifest and idempotent job/outbox lifecycle.
4. Add data snapshot and feature registry contracts; build validators before any engine integration.
5. Specify and test a real-engine adapter using synthetic fixtures; integrate only after capability and isolation tests pass.
6. Add statistical/selection-bias validation and gate evaluator policies.
7. Add robustness and execution-simulation workers.
8. Add paper trial, monitor, suspend/revalidate actions.
9. Add portfolio simulation and approved allocation proposals.
10. Add the constrained continuous LLM orchestrator, budgets, and human approval UX.

At every step, the implementation and deployment documentation must state what is real, simulated, stubbed, or still planned.
