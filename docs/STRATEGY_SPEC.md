# Layer 2 Strategy Specification (`strategy/v1`)

Layer 1 hypotheses are research claims, not permission to trade. Before an experiment can start, Layer 2 validates the queued rule document as a complete `strategy/v1` contract. Missing values are errors; Layer 2 does not guess instruments, timeframe, risk, or execution behavior. This is a backtest specification only: the repository has no live execution path.

## Required blocks

- **Market:** asset class, a concrete universe, one or more unique instrument IDs, and a fixed bar timeframe (`30s`, `1m`, `4h`, etc.). Wildcards and placeholders are rejected.
- **Features:** every variable read by the strategy's conditions. Expressions referencing undeclared names fail validation.
- **Execution:** decisions occur at bar close; order type, fill policy (`next_bar_open`, `next_quote`, or `limit_touch`), and maximum decision latency must be explicit. The selected dataset/engine must implement the selected policy; a typed contract alone does not guarantee that it does.
- **Entry:** side (`long`, `short`, or `long_short`) and a boolean condition. A true condition creates an order under the stated execution policy.
- **Exit:** boolean condition and maximum holding duration in bars. Either condition firing or the bar limit closes the position, subject to execution policy.
- **Sizing:** per-trade equity risk budget fraction and maximum notional leverage. Both are mandatory and bounded. They are controls, not target returns.
- **Risk:** strategy drawdown limit, daily loss limit, and an executable stop condition.
- **Assumptions:** at least one uniquely keyed assumption with a statement and a verification method.
- **Invalidation:** at least one executable condition with an explicit `suspend` or `invalidate` action and rationale.

## Expression language

Expressions are parsed using Python's AST in `eval` mode but are **never passed to `eval` or `exec`**. Only numeric/boolean constants, declared feature names, parentheses, arithmetic (`+ - * / % **`), comparisons, boolean `and`/`or`/`not`, and these fixed calls are allowed:

| Function | Arity / interpretation |
|---|---|
| `abs(x)`, `log(x)`, `sign(x)`, `rank(x)` | One input |
| `clip(x, low, high)` | Three inputs |
| `diff(x, n)`, `lag(x, n)`, `mean(x, n)`, `std(x, n)`, `zscore(x, n)` | `n` is a positive integer number of bars |
| `min(x, y, ...)`, `max(x, y, ...)` | 2–20 inputs |

Attribute access, indexing, keyword arguments, arbitrary functions, strings, and undeclared feature references are rejected. Expression semantics still require a compatible engine implementation; Layer 2 records and validates the contract but does not implement the evaluator or a backtest engine.

## Boundary and validation

`layer2.strategy_spec.validate_strategy_spec(rule_spec)` validates the full shared `RuleSpec` and returns a typed `StrategySpecification`. `layer2.runner.start_run()` calls this validator before creating a run row or handing work to an adapter. Legacy/incomplete queued contracts fail closed with `RunStateError`. The canonical `RuleSpec.spec_sha256()` includes every strategy field, so changing an instrument, timeframe, expression, fill assumption, sizing, limit, assumption or invalidation condition creates a different specification hash.

The contract intentionally contains no expected-return, profit-target or Sharpe-target field. A passing schema does not imply that a strategy is profitable, safe, statistically valid, or ready for live use. Data rights, as-of correctness, cost-model identity, engine capability matching, lifecycle approval and durable strategy-version history remain separate work.
