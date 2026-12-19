# Layer-by-Layer Plan and End-to-End Framework

**Status:** Target product plan. This is a specification of the intended system, not a statement that the planned services are already implemented. Current state is called out per layer.

- [High-Level Design](HLD.md) defines the architecture and trust boundaries.
- [Low-Level Design](LLD.md) defines shared contracts, validation details, and failure semantics.
- [Layer-Level Feature Specifications](LLD_LAYERS.md) defines detailed features and acceptance tests for every layer.
- [README](../README.md#project-status) distinguishes implemented code from planned capabilities.

## 1. Product outcome

A continuously operating research fund simulator that gathers evidence, proposes falsifiable candidates, evaluates them under predeclared and reproducible protocols, rejects weak or invalid results, tests surviving candidates prospectively without capital, evaluates portfolio compatibility, and watches for edge or operational decay.

The system is autonomous in scheduling and performing **authorized research tasks**. It is not autonomous in changing its own controls or approving capital deployment. Human governance and deterministic policy remain authoritative.

## 2. Fourteen-layer capability plan

The layer number is the research-to-execution sequence; it is not a claim that implementation must be a strict waterfall. Shared services (L13/L14) support all other layers. Candidate lifecycle decisions require the relevant gates, regardless of service order.

| Layer | Purpose | Core features | Inputs → authoritative outputs | Gate / exit criteria | Current repository state |
|---|---|---|---|---|---|
| **L1 — Continuous intelligence** | Discover research questions from sources, data anomalies, literature, prior experiments and monitoring signals | Source catalog; rights-aware ingestion; evidence extraction; mechanism graph; hypothesis generation; duplicate/novelty search; contradiction handling; negative knowledge; research scheduler; source-quality provenance | Sources, prior evidence, failure history, observed anomalies → cited evidence, mechanism candidates, hypothesis drafts and research plans | **G1 Research validity:** testable claim, rationale, null, falsifier, scope, novelty/failure search and no known hidden discretion | **Implemented foundation.** Source → evidence/mechanism → hypothesis → formalization/critique → queue exists. Autonomous continuous scheduling and mature citation/context loop remain future work. |
| **L2 — Strategy specification and lifecycle** | Make every candidate unambiguous, versioned and stateful | Strict typed strategy schema; concrete instruments/timeframe; feature-bound entry/exit and stop conditions; risk-budget sizing and hard exposure/loss limits; declared assumptions and invalidation actions; lifecycle state machine and review actions | L1 hypothesis + explicit protocol intent → validated machine-readable strategy contract; lifecycle events and experiment proposal | Contract rejects unresolved references/placeholders and profitability targets; independent interpreters consume the same restricted expression grammar | **Partial.** The current contract and pre-run validation enforce the core strategy fields; persistence/version lifecycle, external data/execution references, human review and real engine integration remain incomplete. |
| **L3 — Data acquisition and quality** | Guarantee the exact data and knowledge-time used in each decision | Provider-neutral append-only event/known-time bars; UTC normalization; revisions; gaps/duplicates/outliers/latency report; bitemporal corporate actions and universe membership; immutable PIT snapshot manifest | Versioned series + interval/as-of/instrument or universe + explicit quality policy → hashed snapshot and quality report | **G2 Data validity:** snapshot resolvable by hash; timestamp/availability contract explicit; critical quality findings block use | **Foundation implemented.** No vendor adapter selected; automated adjustment, completeness certification, access tiers, and real live-feed deployment remain incomplete. |
| **L4 — Feature engineering and signal research** | Compute only reproducible features available at the decision time | Versioned feature registry; declarative transforms/DSL; dependency graph; lookback and warm-up; availability-time semantics; as-of joins; feature quality; leakage tests; feature artifacts and cache keyed by snapshot+definition hash | Snapshot + feature contract → versioned feature artifact and temporal-availability report | Every feature is computable from authorized point-in-time inputs; no future or revised information enters prior decisions | **Not implemented** beyond Layer 1 feature names and rule-spec references. |
| **L5 — Backtesting** | Execute strategy rules against historical data with auditable accounting | Event-driven run loop; portfolio/accounting ledger; orders and positions in simulation; signal/action timing; fees, spread, slippage, funding/borrow; order lifecycle; benchmarks; trade and equity-curve artifacts; deterministic seed and engine digest | Frozen strategy, dataset, feature artifact, execution/cost model → completed, failed, or invalid run with typed metrics and artifacts | **G3 Backtest validity:** reconcile accounting; document full assumptions; demonstrate temporal correctness; engine capability must meet protocol | **Partial foundation only.** Layer 2 has run/result persistence, adapter protocol and test stub. No production data adapter or real engine. |
| **L6 — Statistical validation** | Assess uncertainty and selection bias, not just in-sample fit | Chronological OOS and walk-forward; purging/embargo; confidence intervals/bootstrap; correct sampling unit; multiple-hypothesis ledger; PBO/Deflated Sharpe/Reality Check where applicable; stopping rules; sealed holdout custody; benchmark and effect-size analysis | Valid run series + predeclared analysis plan → statistical validation bundle and test-validity status | **G4 Statistical validity:** independent evidence, full search history accounted for, method/version and uncertainty present; no reuse of sealed confirmation data | **Not implemented as a complete subsystem.** Current analyst foundation is not a full selection-bias/confirmation authority. |
| **L7 — Robustness and stress testing** | Determine whether the measured relationship survives reasonable perturbations | Parameter neighborhoods; alternate periods/data; market regimes; cost and spread shocks; latency/delays; missingness/corruption; bootstrap/Monte Carlo scenarios; sensitivity surfaces; predeclared familywise summaries | Validated candidate + locked stress plan → robustness bundle including all cases, including failures | **G5 Robustness:** all required perturbations executed; no cherry-picked best-case summary; material failure has explicit disposition | **Not implemented.** |
| **L8 — Execution simulation** | Test whether theoretical signals survive realistic order/fill constraints | Venue-specific order types; market/limit orders; spread; queue/participation; partial fills; cancels/rejections; latency distributions; market impact; liquidity/capacity; funding and fees; reconciliation against reference market events | Candidate + historical market microstructure + venue model → execution report, fill/cost series, capability coverage | **G6 Execution validity:** assumptions validated against source data; fill/cost realism and capacity within predeclared scope | **Not implemented.** No exchange execution or realistic order-book simulator exists. |
| **L9 — Strategy-specific prospective dry run** | Measure live-forward behavior without risking capital | Shadow signals; immutable decision snapshots; paper order state machine; simulated fills; expected vs observed slippage; data/worker health; predeclared duration **and** minimum independent event count; cohort and regime tracking | G1–G6-qualified candidate + live/appropriately delayed data → paper-trial ledger, observation sufficiency and forward-validation report | **G7 Forward validation:** enough independent observations, credible conditions, signal-to-fill/cost consistency, no unresolved incidents | **Not implemented.** |
| **L10 — Portfolio intelligence and deterministic risk** | Evaluate candidates in context and propose simulated allocation under controls | Cross-strategy correlation; shared factor/exposure; drawdown overlap; concentration; liquidity/capacity; portfolio-level stresses; marginal risk; leverage/exposure limits; allocation proposals; limit breach and kill/suspend actions in simulation | Qualified candidate + versioned simulated portfolio + policy → portfolio compatibility/risk report and allocation proposal | Portfolio constraints pass and allocation proposal is reproducible; risk policy cannot be supplied or overridden by candidate's agent | **Not implemented.** |
| **L11 — Production execution infrastructure** | A future, separately governed boundary for real orders | Broker/exchange adapters; pre-trade validation; idempotent commands; reconciliation; retries/recovery; secrets isolation; rate limits; order-state event journal; operational kill switch; approval and rollback | Human-authorized deployment package + exact version/limits → externally acknowledged order states and audit events | **G8 Operational readiness** plus independent approval; must never be inferred from L9 or `QUALIFIED` status | **Explicitly out of current scope.** No live credentials, adapter, or order placement in this project. |
| **L12 — Monitoring, edge decay and governance** | Detect when data, execution, strategy behavior or operations change | Data freshness/schema drift; prediction/signal distribution drift; net-cost/slippage changes; realized-vs-expected diagnostics; drawdown/risk alerts; regime monitoring; incident records; suspend/revalidate/retire; rollback and policy versioning | Paper/approved production telemetry + frozen baselines/thresholds → health events, alerts, suspension and revalidation tasks | Revalidation trigger is deterministic and versioned; resume requires new evidence and authorized transition | **Not implemented end-to-end.** |
| **L13 — LLM orchestration and agent runtime** | Coordinate research agents safely and persist their context | BYO providers; roles/tools; durable task context; prompt/model versions; tool allow-list; quotas/budgets/concurrency; retries/timeouts; citation requirements; untrusted-input handling; human approvals for transitions | Research schedule + authorized context → typed proposals, tool requests and non-authoritative summaries | Agent cannot execute arbitrary code by default, change gate policy, access sealed holdouts or promote its own candidate | **Partial provider calls in L1 only.** No persistent multi-agent control plane or general tool scheduler. |
| **L14 — Experiment registry and reproducibility** | Preserve the complete research record and stop repeated rediscovery | Hypothesis/spec/strategy versions; all attempts and search spaces; dataset/feature/code/config/dependency hashes; seeds; costs; protocols; engine outputs; gate decisions; lineage DAG; artifacts; rejection reasons; holdout access ledger | Every proposal, run, evaluation, transition and approval → immutable, queryable, reproducible record and reports | No promotion if manifest is incomplete; conflicting results are quarantined; negative results are retained | **Partial Layer 2 persistence foundations** (runs, typed results, artifacts, trace and analyst verdicts). Full immutable registry, experiment manifests and sealed-data ledger remain planned. |

### 2.1 Cross-layer services

These are horizontal capabilities, not extra strategy stages:

- **Fund Orchestrator:** schedules tasks, enforces budgets and coordinates workers. It cannot decide evidence validity.
- **Gate Authority:** evaluates deterministic policies and persists gate decisions. Agents can request evaluation but not supply the result.
- **Experiment Registry:** canonical store for identities, artifacts, attempts, decisions and provenance.
- **Policy and Approval Service:** versioned rules and human authorization.
- **Tool Gateway:** typed, scoped, auditable agent tools.
- **Event and Job Bus:** durable delivery, idempotency, job leases and recovery.
- **Monitoring/Incident Service:** operational alerts and strategy-health triggers; actions can block or suspend, never promote.

## 3. Full end-to-end operating framework

### 3.1 Continuous control loop

```text
┌──────────────────── RESEARCH LOOP ──────────────────────┐
│ L12 health / L1 intelligence signals / scheduled review │
│                ↓                                         │
│ L13 agent proposes next bounded research task           │
│                ↓                                         │
│ L1 evidence → mechanism → hypothesis                     │
│                ↓                                         │
│ L2 immutable strategy/protocol candidate                  │
│                ↓                                         │
│ L14 register full trial intent + reserve data partitions │
│                ↓                                         │
│ L3 snapshot & quality → L4 point-in-time features         │
│                ↓                                         │
│ L5 backtest → L6 statistics → L7 robustness               │
│                ↓                                         │
│ L8 execution simulation → L10 portfolio/risk simulation  │
│                ↓                                         │
│ authorized candidate → L9 prospective paper trial        │
│                ↓                                         │
│ L12 monitor → continue / revalidate / suspend / retire   │
└────────────────┬────────────────────────────────────────┘
                 └──────── evidence/failures back to L1

L11 real-order execution is NOT in this loop. It is a separately
scoped future system requiring explicit legal, security, operational,
and human authorization decisions.
```

### 3.2 One candidate lifecycle, step by step

1. **Schedule and scope.** L13 proposes a research task from a citation-backed source, contradiction, observed anomaly or planned replication. The Orchestrator checks project permissions, budgets, concurrency and whether the task is exploration or confirmation. It cannot grant itself data or tool permissions.
2. **Record intent first.** L14 creates a hypothesis/experiment draft and records every search attempt. The candidate declares its primary claim, null, outcome, stopping rule, desired data partitions and candidate count before execution. Confirmation data are reserved and inaccessible to the proposal agent.
3. **Form and formalize.** L1 extracts attributed claims and mechanisms, checks failure/novelty history, and produces a falsifiable hypothesis. L2 converts it into a strict, immutable specification. Statistical prediction-only hypotheses remain distinct from trade rules.
4. **Research gate.** G1 runs deterministic completeness checks and, where policy requires, human review. Failures become typed negative knowledge; revisions create new versions linked to their parent.
5. **Resolve data.** L3 selects an authorized, immutable snapshot, verifies rights, coverage, event time and known-at time, and emits a quality report. The strategy cannot request `latest` during the run. G2 blocks on leakage, corruption, unsupported coverage or unresolved critical warnings.
6. **Build features.** L4 computes versioned features from only the pinned snapshot. Feature output includes input hash, transform/config hash, availability semantics and missingness. Temporal joins must be backward-safe relative to decision time. Future perturbation tests prove earlier outputs do not change.
7. **Run historical measurement.** L5 executes the exact spec using a capability-matched engine. It records decisions, simulated order events, accounting, benchmark, costs and artifacts. Engine exceptions and invalid tests are distinguished from a valid negative finding. G3 checks accounting, event order and complete costs.
8. **Validate evidence.** L6 receives run outputs and the locked analysis plan, not arbitrary candidate-specific success criteria. It evaluates out-of-sample/walk-forward splits, uncertainty, selection count and appropriate multiple-testing controls. G4 may return pass, fail, incomplete or inconclusive; no LLM chooses the state.
9. **Stress and execution-test.** L7 executes every preregistered robustness scenario; L8 evaluates realistic fills, impact, latency, capacity and order lifecycle. Missing capabilities fail closed, not replaced with silent proxies. G5 and G6 decisions are separate and persisted.
10. **Test portfolio fit.** L10 evaluates the candidate against the current simulated portfolio and policy, including interaction stress and risk contribution. It emits an allocation proposal, never an order. Risk caps are deterministic and independent of the candidate agent.
11. **Authorize prospective test.** After required gates and approvals, L9 creates a dry-run trial with a fixed protocol. It records each decision-time snapshot, signal, simulated order state, fills, expected/realized costs, data availability and infrastructure health. Observation duration alone is insufficient; minimum independent events and regime coverage are preregistered.
12. **Evaluate forward evidence.** G7 checks sample sufficiency, prospective integrity, cost/signal alignment, data health and incidents. If inadequate, remain in `DRY_RUN` or return `INCONCLUSIVE`; do not relax sample criteria after seeing results.
13. **Operational review.** G8 verifies monitoring, ownership, recovery, suspend/rollback and reproducibility. A human authorized reviewer signs the exact gate bundle hash. `QUALIFIED` is eligible for the next simulated portfolio policy only; it is not live deployment permission.
14. **Monitor and feed back.** L12 monitors candidate and platform health against versioned baselines. A breach emits a health event and can suspend the candidate immediately. Revalidation uses a new experiment identity and data window; the original confirmation set is not recycled. L1 receives both positive and negative findings with provenance.

### 3.3 Branches and failure outcomes

```text
Any stage
 ├─ invalid inputs / data / protocol → INVALIDATED (no scientific verdict)
 ├─ worker/system failure             → FAILED ATTEMPT (retry by new attempt ID)
 ├─ valid contrary evidence           → REFUTED / REJECTED (preserve evidence)
 ├─ insufficient evidence              → INCONCLUSIVE (extend only by preregistered plan)
 ├─ valid promising result             → next gate only; not automatic promotion
 └─ monitoring breach                  → SUSPENDED → investigate → revalidate
```

Every branch writes the reason, actor/service, timestamp, evidence hashes and parent version into L14. No failure disappears, no run status is used as a strategy verdict, and retries cannot overwrite the earlier attempt.

## 4. Layer dependency and delivery plan

The numeric layer sequence is logical; implementation sequence reflects dependencies and risk:

| Release wave | Build scope | Why this order | Exit criterion |
|---|---|---|---|
| **W0 — establish truth** | Audit existing L1/L2; finish L2 contract boundaries; schema/migration tests; initial L14 manifest, immutable identities and lifecycle events | All later work depends on trustworthy identity and provenance | Reproducible DB setup, all events traceable, and stub unmistakably non-evidentiary |
| **W1 — control plane** | Core Fund Orchestrator, L13 constrained tool runtime, policies, budgets, human approval records, durable job/outbox semantics | Prevent agents and retries from bypassing trust boundaries before automation grows | Adversarial tests show tools cannot access forbidden data/change gates; restart-safe task handling |
| **W2 — data integrity** | L3 snapshot catalog, point-in-time availability model, data-quality report; L4 feature registry and leakage tests | No backtest is meaningful until input correctness is demonstrable | Golden snapshots replay by hash; future-row perturbation does not alter past features |
| **W3 — measurable baseline** | L5 real engine adapter, accounting ledger and cost model; no live execution | Establish a minimal credible deterministic experiment | Hand-calculated fixture reconciliation, manifest replay equality, explicit capability rejection |
| **W4 — evidence validity** | L6 analysis plan, trial ledger, OOS/walk-forward, uncertainty and multiple-test methods; protected confirmation data; G1–G4 policies | A good engine can still overfit; test integrity must precede broad search | Search denominator complete; holdout access logged and sealed; policy replay deterministic |
| **W5 — realism** | L7 robustness suite; L8 execution simulation; G5/G6 and realistic event fills | Historical statistical edge can be erased by perturbation or implementation costs | Required stress matrix and fill-model golden fixtures pass; unsupported assumptions block |
| **W6 — forward/risk** | L10 portfolio simulation/risk controls; L9 paper-trial state, observation plan, G7/G8 and incident runbooks | Prospective observation needs portfolio context and operational safety | Paper decisions are auditable and no order reaches an exchange; suspension/resume paths tested |
| **W7 — continuous operation** | L12 drift/edge-health monitoring, feedback to L1, revalidation scheduling; evaluate optional third-party components | Continuous operation introduces change and incident risk | Reproducible restart/replay, observable drift events, bounded budgets, safe suspend/retire |
| **W8 — separate future program** | Assess L11 only after organizational/legal authorization, threat model, operational ownership and simulation maturity | Live order submission materially changes risk and legal scope | Separate ADR, security review, explicit human approval, kill/recovery drills; not assumed by W0–W7 |

L11 is intentionally not a committed milestone in the current project. The main target is a robust research and **simulated** portfolio system.

## 5. System-wide acceptance bar

The full system is not ready to call autonomous until all are true:

- Every proposed and executed trial is enumerable, including failures and discarded search branches.
- A strategy/run can be reproduced from immutable data, feature, code, configuration, dependency, engine, protocol and seed manifests.
- Agents cannot alter trusted code/policies, see unauthorized confirmation data, or create an approval.
- Each lifecycle advance has independent deterministic gate evidence; human approvals bind to exact hashes.
- An absent/invalid cost model, incomplete data, leakage warning, unsupported fill assumption or selection history blocks promotion.
- “Failed,” “invalid,” “refuted,” “inconclusive,” “suspended,” and “retired” remain separate persisted outcomes.
- Prospective dry runs meet predeclared independent-observation and operating-health requirements.
- Edge-decay alerts trigger investigation/suspension, not unsupervised strategy retuning against the same evaluation set.
- The default system has no credentials or capability to trade live capital.
