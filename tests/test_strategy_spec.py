"""Contract tests for the Layer 2 hypothesis-to-strategy boundary."""

from __future__ import annotations

from copy import deepcopy
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from layer1.components.formalizer import ALLOWED_FUNCTIONS, FORMALIZER_SYSTEM_PROMPT, _build_spec
from layer1.contracts import Hypothesis, RuleSpec
from layer2.strategy_spec import StrategySpecificationError, validate_strategy_spec


def _rule_spec() -> dict[str, object]:
    return {
        "hypothesis_id": "HYP_CI_001",
        "name": "OFI_Reversal_Test",
        "source": "source:sha256:abc",
        "market": {
            "asset_class": "crypto_perpetual",
            "universe": "BTC perpetual contract",
            "instruments": ["BTC/USDT:PERP"],
            "timeframe": "5m",
        },
        "features": ["ofi_zscore", "mid_price", "entry_price"],
        "hypothesis": {
            "statement": "Extreme imbalance is followed by short-horizon reversal.",
            "signal": {"condition": "ofi_zscore > 2", "horizon": "5m"},
            "null": "Forward return is independent of current imbalance.",
        },
        "strategy": {
            "execution": {
                "decision_clock": "bar_close",
                "order_type": "market",
                "fill_policy": "next_bar_open",
                "max_decision_latency_ms": 250,
            },
            "entry": {"side": "short", "condition": "ofi_zscore > 2"},
            "exit": {"condition": "ofi_zscore < 0.5", "max_holding_bars": 12},
            "sizing": {
                "risk_budget_fraction": 0.005,
                "max_notional_leverage": 1.0,
            },
            "risk": {
                "max_strategy_drawdown_fraction": 0.1,
                "max_daily_loss_fraction": 0.02,
                "stop_condition": "abs(mid_price - entry_price) / entry_price > 0.01",
            },
            "assumptions": [
                {
                    "key": "point_in_time_features",
                    "statement": "Features are available no later than the bar close.",
                    "validation_method": (
                        "Compare feature availability timestamps to decision timestamps."
                    ),
                }
            ],
            "invalidation_conditions": [
                {
                    "condition": "ofi_zscore == 0",
                    "action": "suspend",
                    "reason": "No directional imbalance is present.",
                }
            ],
        },
        "expected_mechanism": "Liquidity replenishment follows one-sided aggressive flow.",
    }


def test_formalizer_prompt_formats_with_strategy_v1_schema() -> None:
    rendered = FORMALIZER_SYSTEM_PROMPT.format(functions=", ".join(ALLOWED_FUNCTIONS))
    assert '"contract_version":"strategy/v1"' in rendered
    assert '"invalidation_conditions"' in rendered


def test_complete_strategy_spec_is_strict_and_machine_readable() -> None:
    validated = validate_strategy_spec(_rule_spec())

    assert validated.market.instruments == ["BTC/USDT:PERP"]
    assert validated.market.timeframe == "5m"
    assert validated.strategy.entry.side == "short"
    assert validated.strategy.exit.max_holding_bars == 12
    assert validated.strategy.sizing.risk_budget_fraction == 0.005
    assert validated.strategy.risk.max_daily_loss_fraction == 0.02


def test_formalizer_converts_model_output_to_complete_strategy_contract() -> None:
    contract = RuleSpec.model_validate(_rule_spec())
    hypothesis = Hypothesis(
        hypothesis_id="HYP_CI_001",
        mechanism_id="MECH_CI_001",
        statement="Extreme imbalance is followed by short-horizon reversal.",
        expected_mechanism="Liquidity replenishment follows one-sided aggressive flow.",
        generator_model="deterministic/test",
        prompt_version="test-v1",
        created_at=datetime.now(UTC),
    )
    payload = {
        "name": contract.name,
        "market": contract.market.model_dump(),
        "features": contract.features,
        "condition": contract.hypothesis.signal.condition,
        "horizon": contract.hypothesis.signal.horizon,
        "notes": contract.hypothesis.signal.notes,
        "null": contract.hypothesis.null,
        "strategy": contract.strategy.model_dump(),
    }

    formalized = _build_spec(payload, hypothesis, "SRC_CI_001")

    assert formalized.strategy.entry.side == "short"
    assert formalized.market.instruments == ["BTC/USDT:PERP"]
    assert "entry_price" in formalized.features


def test_shared_rulespec_model_round_trips_the_complete_contract() -> None:
    spec = RuleSpec.model_validate(_rule_spec())
    assert RuleSpec.model_validate(spec.model_dump(mode="json")) == spec


def test_layer2_fails_closed_on_missing_strategy_contract() -> None:
    payload = _rule_spec()
    payload.pop("strategy")
    with pytest.raises(StrategySpecificationError, match="incomplete or invalid"):
        validate_strategy_spec(payload)


@pytest.mark.parametrize(
    ("path", "replacement"),
    [
        (("market", "instruments"), ["all"]),
        (("market", "timeframe"), "unspecified"),
        (("strategy", "entry", "side"), "whatever"),
        (("strategy", "exit", "max_holding_bars"), 0),
        (("strategy", "sizing", "risk_budget_fraction"), 0),
        (("strategy", "risk", "max_daily_loss_fraction"), 1.5),
        (("strategy", "assumptions"), []),
        (("strategy", "invalidation_conditions"), []),
    ],
)
def test_incomplete_or_ambiguous_contract_is_rejected(path, replacement) -> None:
    payload = deepcopy(_rule_spec())
    target = payload
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = replacement

    with pytest.raises((ValidationError, StrategySpecificationError)):
        validate_strategy_spec(payload)


def test_strategy_expressions_cannot_execute_arbitrary_python() -> None:
    payload = deepcopy(_rule_spec())
    payload["strategy"]["entry"]["condition"] = "__import__('os').system('id') > 0"
    payload["features"].extend(["__import__", "os", "system"])

    with pytest.raises((ValidationError, StrategySpecificationError)):
        validate_strategy_spec(payload)


def test_strategy_expression_function_arity_and_windows_are_checked() -> None:
    payload = deepcopy(_rule_spec())
    payload["strategy"]["entry"]["condition"] = "zscore(ofi_zscore) > 2"

    with pytest.raises((ValidationError, StrategySpecificationError), match="expects|window"):
        validate_strategy_spec(payload)


def test_strategy_expression_must_bind_to_declared_features() -> None:
    payload = deepcopy(_rule_spec())
    payload["strategy"]["entry"]["condition"] = "unregistered_signal > 2"

    with pytest.raises((ValidationError, StrategySpecificationError), match="undeclared"):
        validate_strategy_spec(payload)


@pytest.mark.parametrize("target_path", ["strategy", "root"])
def test_strategy_spec_forbids_profit_targets(target_path: str) -> None:
    payload = _rule_spec()
    if target_path == "strategy":
        payload["strategy"]["expected_return"] = 0.5
    else:
        payload["expected_return"] = 0.5

    with pytest.raises((ValidationError, StrategySpecificationError)):
        validate_strategy_spec(payload)
