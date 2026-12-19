# Trading System

**An open-source research-to-production platform for systematic trading research.**

The project is being built toward a continuously operating, AI-assisted quantitative research and portfolio-management system. Its purpose is not to have an LLM invent trades or to maximize a backtest metric. It is to help researchers formulate testable ideas, evaluate them with reproducible experiments, retain failed research, and move evidence through explicit, reviewable gates.

> **The system should be able to conclude that no demonstrable edge exists.**

## Project status

This repository is an active research-engineering project, not a production trading system.

| Area | Current state |
|---|---|
| **Layer 1: continuous intelligence and hypothesis formation** | Research pipeline plus bounded OHLCV CSV imports, deterministic anomaly detection, explicit anomaly-to-hypothesis research drafts, and opt-in allowlisted RSS/Atom intake; autonomous scheduling and live market feeds remain incomplete. |
| **Layer 2: strategy specification, experiment records and evaluation** | Strict typed strategy contracts now require concrete instruments/timeframe, entry/exit, sizing/risk limits, assumptions and invalidation rules; queued specs are rejected before execution if incomplete. Lifecycle, real engine and data catalog remain partial or absent. |
| **Market data and real backtesting** | Bounded caller-supplied OHLCV CSV imports support discovery; no live market-data connector, point-in-time snapshot service, or real backtest engine is implemented here. |
| **Autonomous lifecycle, paper trading, and portfolio management** | Product direction; not yet implemented as an end-to-end system. |
| **Live trading** | Out of scope for the current repository. No exchange execution or live-capital deployment is provided. |

A `completed` database row or a stub result is not evidence that a strategy works. No strategy should be promoted based only on a backtest result, and this project must not be used to make financial decisions.

## The vision

The target is a persistent, human-governed research loop:

```text
Research inputs
      │
      ▼
Evidence ledger → mechanisms → falsifiable hypotheses → formal strategy contracts
      │                                                            │
      └──────────── persistent research knowledge                    ▼
                                                data and feature validation
                                                               │
                                                               ▼
                                backtest → statistical validation → robustness
                                                               │
                                                               ▼
                                      execution simulation → prospective paper run
                                                               │
                                                               ▼
                          portfolio compatibility → risk/readiness review
                                                               │
                                            human-authorized simulated promotion
                                                               │
                                                               ▼
                                   monitoring → revalidation / suspension / retirement
                                                               │
                                                               └────── feedback to research
```

LLMs may propose hypotheses, plan experiments, call allow-listed tools, and summarize findings. Deterministic services own data and experiment execution, validation criteria, lifecycle transitions, risk checks, and audit records. An agent must never be able to change trusted engine code, bypass a gate, or authorize deployment of its own proposal.

### Fourteen-layer research-to-execution plan

The target framework is decomposed into explicit layers so each capability has a contract, owner, evidence output, and exit gate. **Only L1 and parts of L2/L14 exist today; L5 has persistence/adapter foundations, not a real engine.**

| Layer | Capability | Status |
|---|---|---|
| **L1** | Continuous intelligence, evidence, mechanisms, hypothesis generation | Implemented foundation |
| **L2** | Machine-readable strategy specification and lifecycle | Partial; formalization exists, full contract/lifecycle planned |
| **L3** | Point-in-time data acquisition, snapshots, quality and lineage | Provider-neutral bitemporal ingest, PIT snapshots and quality-gate foundation; no vendor adapter selected |
| **L4** | Versioned leakage-safe feature engineering | Planned |
| **L5** | Event-driven backtesting and accounting | Partial persistence/interface only; engine absent |
| **L6** | Statistical validation, selection-bias controls and confirmation | Planned |
| **L7** | Robustness and stress testing | Planned |
| **L8** | Order/execution simulation and fill realism | Planned |
| **L9** | Prospective strategy-specific dry run / paper lifecycle | Planned |
| **L10** | Portfolio compatibility, deterministic risk and allocation proposal | Planned |
| **L11** | Production execution infrastructure | Separate future authorization domain; not in current scope |
| **L12** | Edge-decay monitoring, revalidation and governance | Planned |
| **L13** | LLM agent orchestration, tools, budgets and approvals | Partial provider calls in L1; runtime planned |
| **L14** | Experiment registry, immutable lineage and reproducibility | Partial persistence foundations; full registry planned |

Promotion is controlled by independent gates: **G1** research validity, **G2** data validity, **G3** backtest validity, **G4** statistical validity, **G5** robustness, **G6** execution validity, **G7** forward validation, and **G8** operational readiness. Passing one does not imply passing the next. Rejected and inconclusive work remains in the registry as negative knowledge.

The [HLD](docs/HLD.md) defines trust boundaries; the [layer plan](docs/LAYER_PLAN.md) walks all 14 layers and the complete end-to-end operating loop; the [LLD](docs/LLD.md) specifies contracts, state transitions, failure behavior, and implementation-level acceptance tests.

## Design principles

- **Propose, do not self-authorize.** The LLM is an assistant, not the validation authority.
- **No return targets in idea generation.** Layer 1 does not optimize toward returns or Sharpe; that invites backtest gaming.
- **Evidence is not truth.** Preserve source claims, model inference, and empirical results as distinct kinds of knowledge.
- **No silent experiment edits.** Pin the rule, data, code, features, costs, assumptions, parameters, and random seeds for every run.
- **Keep every attempt.** Failed, invalid, inconclusive, and superseded experiments remain queryable.
- **Separate measurement from interpretation.** Engines produce typed measurements; deterministic validators and analysts evaluate them.
- **Fail closed.** Missing data, incomplete protocols, unresolved lineage, invalid identity, or failed controls must block promotion.
- **No implicit live authority.** Simulation and paper validation precede any future production-execution capability; live deployment is not part of this repository today.

## Reference components under evaluation

These projects are candidates and design references, **not current dependencies or an endorsement of their results**. The architecture docs describe where each could fit and what must be verified before adoption.

| Project | Potential role | Important constraint |
|---|---|---|
| [Microsoft Qlib](https://github.com/microsoft/qlib) + [RD-Agent](https://github.com/microsoft/RD-Agent) | Research workflows, factor/model experimentation, experiment artifacts | Not our gate authority or end-to-end fund lifecycle. Every search trial must enter our registry; rolling training is not edge-decay validation. |
| [Man Group ArcticDB](https://github.com/man-group/ArcticDB) | Candidate versioned time-series storage | Current upstream license is BSL 1.1; production terms and exact as-of semantics require review before adoption. |
| [Two Sigma Flint](https://github.com/twosigma/flint) | Candidate/reference for distributed temporal joins and time-series operations | Upstream README specifies Spark 2.3/2.4; compatibility and support for our timestamp/availability semantics require a spike. |
| [Jane Street Incremental](https://github.com/janestreet/incremental) | Optional incremental dependency-graph computation | OCaml library, not a feed handler, drift detector, or portfolio manager. Adopt only if measured needs justify a polyglot component. |
| [Goldman Sachs GS Quant](https://github.com/goldmansachs/gs-quant) | Candidate finance/risk analytics toolkit | Some API workflows require Goldman Sachs client access; verify service eligibility, terms, and data boundaries. |

No component in this list supplies the entire validation lifecycle, credible order-book execution simulation, prospective paper qualification, or our independent promotion authority. We will integrate through narrow adapters and keep the system's registry, policies, lifecycle, and audit trail authoritative.

## What is implemented today

### Layer 1 research pipeline

Layer 1 converts research material into structured hypotheses and an experiment queue. Its current components include:

- Source ingestion with content identity and provenance.
- Typed evidence and extracted research mechanisms.
- Hypothesis generation and machine-readable rule formalization.
- Adversarial critique and deterministic research-integrity checks.
- Negative-knowledge records and an experiment queue at the Layer 1 / Layer 2 boundary.
- Configurable LLM providers, including deterministic mode for reproducible plumbing tests.

Layer 1 does not consume live market prices, submit orders, or decide what to trade. Offline CSV anomaly detections are discovery leads only; they are neither trading signals nor evidence of profitability. An authenticated request to `POST /market-data/anomalies/{anomaly_id}/research-draft` runs a durable, idempotent research-draft task through the standard pipeline. It intentionally supplies no experiment protocol, so the integrity gate blocks candidate admission to Layer 2. Unknown anomaly IDs return 404; conflicting or previously failed tasks return 409 for review rather than silently replaying model work.

### Partial Layer 2 foundation

Layer 2 currently provides persistence and interface foundations: experiment/run records, typed metrics, an adapter contract, a stub that explicitly generates fabricated values for plumbing tests only, an analyst path, and an experiment trace. It does **not** provide the actual backtest engine, a validated dataset catalog, or operational paper trading. The adapter seam is not evidence that an engine is integrated.

The Layer 2 strategy contract rejects missing/placeholder instruments or timeframes, invalid entry/exit expressions, absent position sizing or risk limits, and missing assumptions/invalidation rules. Conditions use a restricted expression grammar; all referenced names must be declared features. The contract deliberately has no expected-return or profit-target field. This is a specification and validation boundary, not an execution engine or proof the strategy is viable. See the [strategy contract](docs/STRATEGY_SPEC.md) for the schema and expression rules.

See [Layer 2 contract](docs/LAYER2.md) for the existing data and handoff contract. See [HLD](docs/HLD.md) and [LLD](docs/LLD.md) for the intended end state and proposed component behavior; planned features are labeled as planned rather than presented as existing functionality.

### Layer 3 data foundation

Layer 3 now accepts provider-neutral historical or live-pushed observation batches with explicit event and source-known timestamps, stores corrections append-only, and builds immutable point-in-time snapshots with coverage/duplicate/order/outlier/latency reports. Corporate-action and universe-membership histories are bitemporal; snapshots fail closed on missing membership and can reject unadjusted corporate-action periods. There is no selected or implemented market-data vendor, no automatic corporate-action adjustment engine, and no claim of complete survivorship/PIT correctness without trustworthy upstream histories. See [Layer 3 contract](docs/LAYER3.md).

## Getting started

### Requirements

- Python 3.11 or later
- PostgreSQL 16 or compatible
- A supported LLM provider and its credentials for non-deterministic research runs (optional for deterministic examples)

### Install

```bash
python -m venv .venv

# Linux / macOS
source .venv/bin/activate

# Windows PowerShell
# .venv\Scripts\Activate.ps1

python -m pip install -e ".[dev]"
cp .env.example .env
```

Set `L1_DATABASE_URL`, provider settings, and a strong `L1_ADMIN_API_KEY` in `.env`. Keep `.env` and all credentials out of version control. The example configuration defaults to the local PostgreSQL DSN documented in `.env.example`.

For a local PostgreSQL container:

```bash
docker run --name trading-system-postgres --detach \
  -e POSTGRES_USER=moonbot \
  -e POSTGRES_PASSWORD=moonbot \
  -e POSTGRES_DB=moonbot \
  -p 5433:5432 postgres:16-alpine
```

Apply the SQL files in dependency order before running the full pipeline:

```bash
python - <<'PY'
from pathlib import Path
from layer1.db import apply_schema

for filename in (
    "schema.sql",
    "schema_evidence_ledger.sql",
    "schema_market_data.sql",
    "schema_literature.sql",
    "schema_layer3.sql",
    "schema_experiment.sql",
):
    apply_schema((Path("db") / filename).read_text(encoding="utf-8"))
    print(f"applied db/{filename}")
PY
```

Start the current API:

```bash
uvicorn layer1.api:app --host 0.0.0.0 --port 8000
```

The API exposes interactive documentation at `/docs` when running locally. API startup applies the core, evidence-ledger, market-data, literature and Layer 3 schemas. Apply `schema_experiment.sql` explicitly as above before using Layer 2 experiment persistence. Market data is supplied as bounded OHLCV CSV, then scanned by a deterministic trailing-window detector; it does not connect to exchanges. All data and write/API-operation routes except `/health` and documentation require `X-Admin-Key` matching `L1_ADMIN_API_KEY`; when unset they fail closed. RSS/Atom polling is opt-in: configure exact hostnames in `L1_LITERATURE_FEED_ALLOWLIST`; redirects are disabled and the worker uses conditional requests and bounded backoff.

### Run a deterministic Layer 1 example

```bash
L1_LLM_MODE=deterministic python examples/ofi_pipeline.py
```

On Windows PowerShell:

```powershell
$env:L1_LLM_MODE = "deterministic"
python examples/ofi_pipeline.py
```

Deterministic mode is for development and plumbing checks. Its outputs must not be interpreted as independent research findings. To use a hosted or OpenAI-compatible provider, configure the appropriate `L1_*` variables in `.env` and select the matching `L1_LLM_MODE`.

### Tests

The suite includes database-backed integration tests. Configure PostgreSQL, apply all three schemas, then run:

```bash
python -m pytest -q
```

Tests that exercise the database require a running database and the configured `L1_DATABASE_URL`.

## Repository map

```text
layer1/                    Research pipeline, contracts, integrity and evidence ledger
layer2/                    Experiment persistence, adapter port, analyst and trace
db/                        Ordered PostgreSQL schemas
docs/                       Architecture, Layer 2 contract, HLD and LLD
knowledge/                  Curated research and integrity methodology
examples/                   Deterministic and end-to-end examples
tests/                     Unit and database-backed integration tests
```

Key files:

- `layer1/pipeline.py` — orchestrates the current research pipeline.
- `layer1/contracts.py` — structured Layer 1 contracts.
- `layer1/integrity.py` — pre-queue protocol validation.
- `layer2/rbi_adapter.py` — current engine adapter interface.
- `layer2/runner.py` — current run lifecycle and result persistence.
- `layer2/analyst.py` — deterministic evaluation and negative-knowledge feedback.

## Documentation

- [Architecture overview](docs/ARCHITECTURE.md) — implemented research-loop behavior.
- [Layer 2 contract](docs/LAYER2.md) — current queue and result contract.
- [High-Level Design](docs/HLD.md) — target architecture and trust boundaries.
- [Layer-by-layer plan](docs/LAYER_PLAN.md) — all 14 layers, end-to-end lifecycle, release waves, and acceptance bar.
- [Low-Level Design](docs/LLD.md) — shared component contracts, state, gates, persistence, and failure handling.
- [Layer-level feature specifications](docs/LLD_LAYERS.md) — detailed features and acceptance criteria for each of L1–L14.

## Contributing

Contributions should preserve the research-integrity boundary and clearly distinguish implemented behavior from planned design. For significant changes, open an issue or discussion before investing in a large implementation. Include focused tests, migration notes for schema changes, reproducibility details for any experiment behavior, and documentation updates.

Do not include credentials, private datasets, vendor-licensed data, or generated research artifacts in pull requests. Never submit backtest metrics without the data and execution assumptions needed to reproduce them.

## Security and responsible use

Do not commit API keys, database passwords, broker credentials, or private datasets. Report security concerns through the repository's private vulnerability reporting channel if one is configured; otherwise contact the maintainers without disclosing details publicly.

This project is experimental software for research and education. It is not financial advice, an offer to trade, or a guarantee of performance. Trading involves substantial risk. Do not connect it to a funded account or rely on its outputs for investment decisions.

## License

A license has not yet been added to this repository. Until maintainers publish a `LICENSE` file, no permission to use, modify, or redistribute this project should be inferred from its public availability. See the repository owner before contributing code under a proposed license.
