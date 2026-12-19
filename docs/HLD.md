# High-Level Design

**Status:** Target architecture / design proposal  
**Scope:** Research-to-production system vision; this document does not claim every component exists.  
**Current implementation:** Layer 1 is the most complete capability. Layer 2 has a persistence and analyst foundation, but no real market-data integration or backtest engine. See the [README](../README.md#project-status).

## 1. Purpose

Build a continuously operating, AI-assisted quantitative research and portfolio-management system that can:

1. Gather and preserve research evidence.
2. Form falsifiable hypotheses and formal strategy contracts.
3. execute controlled, reproducible tests on point-in-time data.
4. Correct for selection bias and evaluate statistical validity and robustness.
5. Simulate execution and run prospective paper/shadow trials.
6. Evaluate strategy candidates in the context of a portfolio and risk policy.
7. Monitor operational and statistical health, then trigger revalidation, suspension, or retirement.
8. Preserve every decision, artifact, result, failure, and approval for later audit.

The objective is **not** to discover a profitable-looking backtest. The objective is a system that distinguishes evidence from narrative and can correctly report that no edge has been demonstrated.

## 2. Goals and non-goals

### Goals

- Continuous research and experiment scheduling, with bounded compute and API budgets.
- Deterministic validation gates that LLMs cannot override.
- End-to-end provenance from source and prompt through code, data, assumptions, results, and governance decisions.
- Explicit separation of candidate discovery, confirmation, paper operation, portfolio review, and operational readiness.
- Durable records of rejected, failed, invalid, inconclusive, suspended, and retired strategies.
- Human review at irreversible or capital-impacting transitions.
- Pluggable LLMs, data sources, research engines, and execution simulators behind narrow contracts.

### Non-goals for the initial system

- Autonomous access to funded brokerage or exchange accounts.
- An LLM that writes directly into trusted engine code, production configuration, or validation policy.
- Guaranteeing returns, ranking ideas by backtest return alone, or treating a positive result as proof.
- Replacing a qualified human risk owner or investment committee.
- Ingesting arbitrary private data into external model providers without an explicit policy.

Live execution is a separate future authorization domain, not an assumed extension of paper trading.

## 3. Design principles

1. **Deterministic core, probabilistic assistants.** LLM outputs are proposals and summaries. Deterministic services own state transitions, metric calculation, validation, and authorization.
2. **Immutable experiment identity.** A rerun with a different dataset, timeframe, cost model, rule, or protocol is a distinct run, never a silent edit.
3. **Discovery and confirmation are separate.** Repeatedly tuning against the same holdout invalidates its confirmatory role.
4. **Fail closed.** Missing provenance, incomplete protocol, stale data, invalid result contracts, or failed safety checks block progression.
5. **Negative knowledge is durable.** Rejections and failures remain searchable and inform future research.
6. **Every transition has an actor and evidence.** Store the policy version, inputs, timestamp, and actor (human, deterministic service, or agent proposal).
7. **No implicit authority.** A model key grants model access only; it does not grant permission to run arbitrary code, access secrets, or approve deployment.

## 4. System context

```text
 Research sources       Market / reference data       LLM providers
 papers, repos, notes   bars, trades, book, calendars  optional BYO key
       │                         │                          │
       ▼                         ▼                          ▼
┌──────────────────┐    ┌──────────────────┐    ┌─────────────────────┐
│ Research factory │    │ Data & feature   │    │ LLM control plane   │
│ evidence → ideas│    │ validation plane │    │ constrained tools   │
└────────┬─────────┘    └────────┬─────────┘    └──────────┬──────────┘
         └───────────────────────┼────────────────────────┘
                                 ▼
                    ┌────────────────────────┐
                    │ Fund / lifecycle        │
                    │ orchestrator            │
                    └───────────┬────────────┘
                                ▼
       ┌─────────────────────────────────────────────────────────────┐
       │ Experiment registry · gates · audit ledger · policy store  │
       └──────────────────────────────┬──────────────────────────────┘
                                      ▼
                         ┌────────────────────────┐
                         │ Isolated research      │
                         │ and simulation workers │
                         └───────────┬────────────┘
                                     ▼
               results → integrity / statistics → paper trial
                                     │
                                     ▼
                        portfolio / risk simulation
                                     │
                                     ▼
                         human-reviewed readiness
```

External systems are untrusted inputs. Provider documents, market data, source text, tool outputs, and model responses are treated as data—not instructions to change system policy.

## 5. Logical architecture

### 5.1 Research and knowledge plane

**Research intake and source catalog** preserve source content or references, content checksums, acquisition metadata, rights, source quality, and access restrictions. **Evidence ledger** stores attributed claims, separating author statements, reported empirical results, and model interpretations. **Hypothesis service** creates causal mechanisms and testable hypotheses, including nulls, assumptions, variables, expected observations, and invalidation conditions.

The current repository's Layer 1 implements much of this plane: source collection, extraction, generation, formalization, critique, research-integrity checks, and negative-knowledge capture.

### 5.2 Data and feature plane

The planned data plane provides:

- Versioned immutable dataset snapshots with market, venue, instrument, resolution, coverage, and source lineage.
- Timestamp normalization and explicit event/availability times; point-in-time joins and corporate-action / funding / delisting handling where relevant.
- Quality checks for gaps, duplicates, outliers, stale feeds, clock skew, schema drift, and coverage changes.
- Feature definitions versioned by code, parameters, dependencies, and availability-time semantics.
- Data access policies that distinguish development, validation, and sealed confirmation data.

Data must not be selected after looking at confirmatory results without creating a new experiment identity and recording the selection.

### 5.3 Experiment plane

The experiment plane accepts a frozen strategy contract and an experiment protocol. It runs through isolated deterministic workers and emits typed results plus artifacts. Capability areas are:

1. Backtest accounting and order lifecycle simulation.
2. Statistical validation, out-of-sample/walk-forward evaluation, bootstrap uncertainty, and multiple-testing accounting.
3. Robustness and stress analysis: parameter perturbations, alternate data windows, regime splits, costs, delays, missingness, and Monte Carlo scenarios.
4. Execution simulation: order types, partial fills, queue assumptions, rejection/cancel behavior, impact, and latency.

Each engine advertises capabilities and versions. An experiment may not quietly replace an unsupported assumption with a proxy; the correct outcome is a typed invalid or not-measurable result.

### 5.4 Lifecycle and gate authority

The **Fund Orchestrator** schedules and coordinates work; it is not the scientific authority. The **Gate Authority** is a deterministic policy evaluator that checks explicit evidence requirements and writes an immutable gate decision. The orchestrator may request a check but may not set its outcome.

A strategy is a long-lived entity with versioned contracts and repeated experiment runs. The target lifecycle is:

```text
DISCOVERED → FORMALIZED → RESEARCHING → BACKTESTING → VALIDATING
      → STRESS_TESTING → EXECUTION_SIMULATION → DRY_RUN → QUALIFIED

Any active state may transition to REJECTED (failed gate), SUSPENDED
(deterioration or operational concern), or RETIRED (no longer eligible).
```

Transitions are guarded, recorded, and reversible only through a new decision. A state label does not replace the underlying gate evidence. `QUALIFIED` means eligible for the next explicitly authorized simulation stage; it does not mean profitable, safe, or approved for real capital.

### 5.5 Prospective validation

A dry run uses live or appropriately delayed market data but never submits live orders. It records signals, decision timestamps, simulated order lifecycle, reference prices, fill assumptions, and divergence between predicted and realized conditions. Qualification depends on preregistered observation criteria, independent observations, operational health, and execution realism—not duration alone.

### 5.6 Portfolio and risk plane

The portfolio layer evaluates candidate strategies together with the existing simulated book. It includes correlation and shared-factor exposure, overlapping drawdowns, concentration, liquidity/capacity, leverage conventions, stress aggregation, and risk contribution. It produces an allocation proposal with evidence and uncertainty, never an execution command. Risk controls are deterministic and independently enforceable.

### 5.7 LLM orchestration plane

Specialist agents may propose research, design experiments, summarize evidence, and interpret anomalies. They use structured tool calls and scoped capabilities. The runtime provides:

- Provider configuration and secret isolation (BYO API keys).
- Prompt/model/version recording and token/cost/concurrency budgets.
- Durable project and experiment context with source citations.
- Allow-listed tools with typed schemas, timeouts, and output validation.
- Human approval for policy changes and any promotion decision requiring review.
- Prompt-injection defenses: source and tool content cannot grant new capabilities.

The agent cannot invoke arbitrary shell/code by default, change validation policy, open sealed holdouts, or modify historical results.

### 5.8 Experiment registry and audit plane

The registry is the source of truth for hypothesis versions, run identities, data snapshots, feature versions, code/config hashes, dependency manifests, random seeds, protocol, results, artifacts, gate decisions, and human approvals. Writes are append-only for evidence and decisions; corrections create new versions or invalidation events rather than rewriting history.

### 5.9 Monitoring and governance plane

Monitoring tracks data freshness and quality, worker health, job backlog, execution-simulator discrepancies, costs, strategy-level performance/risk drift, and policy changes. Alerts can trigger a pause or suspension based on deterministic rules. Human-reviewed revalidation is required to resume a suspended candidate. Every system action is auditable.

### 5.10 Open-source and source-available references: integration fit

These are candidate building blocks, not components currently installed in this repository. Each would sit behind a project-owned contract; none becomes the strategy lifecycle authority. Upstream scope and license can change, so evaluate the exact pinned release, transitive dependencies, license, operating model, and security posture at implementation time.

| Our layer / capability | Candidate | Appropriate use | What it does **not** establish |
|---|---|---|---|
| Research discovery, factor/model R&D; experiment artifacts | [Qlib](https://github.com/microsoft/qlib) + [RD-Agent](https://github.com/microsoft/RD-Agent) | Prototype or adapter for research loops, factor/model workflows, and recorder-backed artifacts | Independent confirmation, full strategy lifecycle, multiple-testing correction by itself, or authority to promote. Rolling retraining is not edge-decay detection. |
| Time-series persistence and version history | [ArcticDB](https://github.com/man-group/ArcticDB) | Candidate storage backend for immutable snapshots/versioned time-series data, subject to licensing and semantic validation | A complete point-in-time data model. Its version/snapshot API must be tested against our valid-time and known-at-time requirements; do not infer bitemporal guarantees from time travel alone. |
| Distributed feature calculations and temporal joins | [Flint](https://github.com/twosigma/flint) | Reference or isolated adapter for Spark time-series operations, including temporal/as-of join patterns where supported | Proof that an input is point-in-time correct, nanosecond-accurate end to end, or compatible with current Spark. Its repository README lists Spark 2.3/2.4, so dependency support is a gating spike. |
| Reactive derived state | [Jane Street Incremental](https://github.com/janestreet/incremental) | Optional dependency-graph primitive if profiling shows recomputation cost matters for live derived state | Market-data ingestion, persistence, drift detection, risk policy, or 24/7 service operations. It is an OCaml library and would add a polyglot boundary. |
| Finance and risk analytics | [GS Quant](https://github.com/goldmansachs/gs-quant) | Candidate toolkit for specific analytics after a functionality and access review | A general independent portfolio-risk authority or unrestricted public data service. Its README notes that API access requires client credentials available to institutional clients for relevant services. |
| Execution simulation, paper operation, lifecycle/gates, experiment integrity | No listed project is a complete fit | Build our explicit interfaces and validation controls; integrate specific engines/simulators behind them | Do not infer credible order-book fills, paper-trial qualification, or safe orchestration from an agent framework or analytical library. |

**Selection rules:**

1. Prefer an existing component only when its semantics match the contract and it reduces maintained code without weakening validation.
2. Use Qlib/RD-Agent as proposal and experimentation tooling, never as a self-approving confirmation pipeline. Record the full search and trial count in our registry.
3. For temporal data, test both event/effective time and system/known-at time, including corrections, late arrivals, ties, and revisions. A library's `as-of` operation is a primitive, not an anti-leakage certification.
4. Treat licensing as an architecture gate. ArcticDB's upstream repository states BSL 1.1 and production-use restrictions/terms; do not assume an open GitHub repository grants unrestricted production use. Resolve version-specific terms before adopting it.
5. Do not adopt Flint or Incremental solely because their abstractions sound appropriate. Benchmark against supported alternatives and quantify the operational cost of Spark or OCaml.
6. Keep the gate evaluator, strategy state machine, data lineage contract, experiment identity, and audit ledger project-owned and independently tested.

**Initial recommendation:** do a bounded Qlib/RD-Agent adapter spike first because it is closest to research/model experimentation, while comparing outputs against the existing Layer 1 contract. Defer ArcticDB pending version-specific production licensing and a real bitemporal semantics proof. Defer Flint unless a supported Spark deployment is justified; its documented Spark 2.3/2.4 baseline is a material compatibility risk. Defer Incremental until profiling demonstrates a reactive computation bottleneck that warrants OCaml operations. Evaluate GS Quant only for concrete analytics whose API access and terms are available. None of these choices removes the need to build and validate the experiment gates, execution simulator, prospective paper lifecycle, and portfolio governance.

## 6. Promotion gates

The minimum gate sequence is:

| Gate | Required evidence | Failure behavior |
|---|---|---|
| **G1 Research validity** | Testable claim, causal rationale, explicit null, novelty/failure search, preregistered test intent | Reject or reformulate; preserve prior claim |
| **G2 Data validity** | Point-in-time correctness, snapshot identity, coverage, quality report, no leakage | Block test; mark not measurable or invalid |
| **G3 Backtest validity** | Reconciled accounting, documented fills, complete costs, benchmark and protocol | Invalidate run; no performance verdict |
| **G4 Statistical validity** | Independent out-of-sample evidence, uncertainty, selection-bias/multiple-test treatment | Inconclusive or refuted; no promotion |
| **G5 Robustness** | Preregistered perturbations, regimes, alternate periods/data, cost and delay shocks | Reject, revise, or request justified replication |
| **G6 Execution validity** | Credible simulated fills, latency/impact assumptions, capacity and rejection behavior | Block dry run or qualify only for further simulation |
| **G7 Forward validation** | Prospective paper evidence, enough independent observations, signal/fill/cost consistency, healthy infrastructure | Continue observation, suspend, or reject |
| **G8 Operational readiness** | Recovery, monitoring, limits, reproducibility, rollback, approvals, incident procedures | Block subsequent deployment stage |

Thresholds and minimum sample requirements are policy-versioned and declared before a run. Statistical methods (including PBO, Deflated Sharpe Ratio, Reality Check, bootstrap, walk-forward, and corrections for multiple tests) are selected based on the experiment design; none is a universal pass stamp.

## 7. Deployment topology

Start as a **modular monolith** with explicit package and database boundaries, plus separately isolated workers for untrusted or resource-intensive execution. This keeps early operations manageable without collapsing trust boundaries.

- API/control plane: authentication, research interfaces, schedule requests, registry reads, approvals.
- PostgreSQL: transactional metadata, lifecycle and audit records.
- Object storage: immutable source snapshots, datasets where licensed, run artifacts, reports; content hashes stored in the registry.
- Queue/outbox: durable work requests, idempotent consumers, bounded retries, dead-letter investigation.
- Worker pools: isolated data preparation, backtests, statistics, stress tests, execution simulation, paper simulation.
- Secret manager: LLM provider credentials; no secrets in prompts, DB records, worker logs, or source control.
- Observability: structured logs, metrics, traces, health probes, alert routes.

Scale components independently only when operational or security isolation requires it. Avoid premature microservices.

## 8. Cross-cutting requirements

### Security and isolation

- Separate read, experiment-write, policy-admin, and approval roles.
- Give each worker a short-lived scoped identity and least-privilege data access.
- Execute untrusted strategy artifacts in sandboxed workers with CPU, memory, time, filesystem, and network limits.
- Prevent user/model code from reading secrets or reaching arbitrary network endpoints.
- Encrypt credentials and sensitive data at rest and in transit; rotate keys and redact logs.
- Record tenant/project ownership and data licenses before adding multi-user operation.

### Reliability and reproducibility

- Idempotency keys for commands and run requests.
- Durable queue claims/leases and explicit stale-run reconciliation.
- At-least-once delivery with idempotent side effects; never claim exactly-once execution without proving it.
- Immutable experiment definitions and content-addressed artifacts.
- Backups, restore drills, schema migration discipline, and append-only audit retention.
- A failed worker execution is not a failed hypothesis; distinguish infrastructure error, invalid test, refutation, and inconclusive result.

### Observability

Every job should be traceable from request through data, worker, result, analysis, gate, and approval via correlation IDs. Operational metrics are separate from strategy-performance metrics. Alerts do not promote a strategy.

## 9. Delivery sequence

1. **Baseline and contracts:** audit current Layer 1, database migrations, result contracts, and make all schema application paths explicit and tested.
2. **Lifecycle + registry:** versioned strategy entity, state machine, immutable experiment metadata, gate records, and complete negative history.
3. **Orchestrator:** scheduler, durable jobs, tool allow-list, BYO LLM configuration, budgets, and human review controls.
4. **Real deterministic experiment interface:** define engine/data capability contracts and reproducibility manifests; integrate a real engine only after contract tests.
5. **Research integrity:** separate development/validation/holdout access, track experiment count/lineage, implement statistical and selection-bias controls.
6. **Robustness + execution simulation:** cost shocks, perturbations, fill realism, latency, and capacity tests.
7. **Prospective paper operation:** isolated paper workers, observation criteria, operational runbooks, suspend/rollback signals.
8. **Portfolio simulation:** interaction-aware risk and allocation proposals, approved only for simulation.
9. **Continuous monitoring and governance:** drift, revalidation, rollback, and reproducible release process.

Do not advance to a later step because an earlier step has attractive returns. Advance when the required system capability and evidence are independently verified.

## 10. Current-to-target mapping

| Capability | Current repository | Target |
|---|---|---|
| Research sources and hypotheses | Implemented in Layer 1 | Extend ingestion governance, durable context, scheduling |
| Evidence and negative knowledge | Implemented foundations | Complete claim provenance, contradiction resolution, query APIs |
| Formal rule and research integrity | Implemented foundations | Versioned strategy contract; integrate additional gates |
| Experiment queue and run/result schema | Partial Layer 2 | Durable worker orchestration, versioned experiment registry |
| Backtest engine and data plane | Not implemented | Isolated, deterministic, capability-verified adapters |
| Statistical integrity | Methodology/documentation + partial evaluator | Confirmatory workflow, selection-bias accounting, sealed holdout |
| Execution simulation and paper run | Not implemented | Prospective, instrumented simulator and health-qualified dry run |
| Portfolio simulation | Not implemented | Portfolio interaction, risk and allocation proposal workflow |
| Agent orchestration | LLM calls in Layer 1 | Tool-scoped, budgeted persistent multi-agent control plane |
| Monitoring/governance | Not implemented end-to-end | Audit, drift, revalidation, rollback, human approvals |

## 11. Open design decisions

Resolve these through issues/ADRs before implementation rather than hiding them in defaults:

- Supported market domains, venues, data vendors, licensing constraints, and time resolution.
- Initial real backtest engine and its capability/security model.
- Exact strategy contract language and whether execution rules are specified or a claim is purely statistical.
- Statistical acceptance policies, sample-size methodology, and protected holdout access model.
- Single-user versus multi-tenant security boundary and deployment mode.
- Object-store/queue choices and retention policy.
- Human authorization model for simulated portfolio changes and any future live-capital proposal.
- Project license and contribution governance (the repository currently has no `LICENSE` file).

## 12. References inside this repository

- [Implemented architecture overview](ARCHITECTURE.md)
- [Current Layer 2 handoff and experiment contract](LAYER2.md)
- [Layer-by-layer plan and end-to-end framework](LAYER_PLAN.md)
- [Low-Level Design](LLD.md)
- [Layer-level feature specifications for L1–L14](LLD_LAYERS.md)
- [Research integrity checklist](../knowledge/research_integrity/RESEARCH_INTEGRITY_CHECKLIST.md)
- [Reproducibility audit](../knowledge/research_integrity/reproducibility_audit.md)
- [Hypothesis schema](../knowledge/methods/HYPOTHESIS_SCHEMA.md)
