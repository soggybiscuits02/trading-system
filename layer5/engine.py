"""Causal event simulation with explicit orders, costs, funding and ledgers.

This is a bar-level research simulator, not a broker, market-impact model or
execution-quality guarantee. It never calls external services or strategy code.
"""

from __future__ import annotations

import hashlib
import json
import platform
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import ROUND_CEILING, ROUND_DOWN, ROUND_FLOOR, Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from layer3.quality import BarObservation
from layer4.engine import FeatureEngine
from layer4.spec import FeaturePlan

from .spec import BacktestRequest, StrategyDecision

__all__ = [
    "BacktestResult",
    "BacktestRunError",
    "BacktestRunner",
    "EquityPoint",
    "LedgerEntry",
    "OrderFill",
    "OrderRecord",
    "OrderTransition",
    "UnsupportedCapability",
]

ENGINE_VERSION = "layer5-bar-event-simulator/1.0.0"
_YEAR_SECONDS = Decimal(31557600)
_ZERO = Decimal(0)


class BacktestRunError(ValueError):
    """A simulation cannot satisfy its declared input/accounting contract."""


class UnsupportedCapability(BacktestRunError):
    """A requested market or simulation behavior is not approximated silently."""

    code = "unsupported_capability"


class OrderTransition(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    timestamp: datetime
    from_status: str
    to_status: str
    reason: str


class OrderFill(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    timestamp: datetime
    bar_event_time: datetime
    quantity: Decimal
    price: Decimal
    fee: Decimal
    cash_delta: Decimal


class OrderRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    order_id: str
    instrument: str
    created_at: datetime
    arrival_at: datetime
    expires_at: datetime
    target_weight: Decimal
    requested_quantity: Decimal
    filled_quantity: Decimal
    status: Literal[
        "new", "accepted", "partially_filled", "filled", "cancelled", "expired", "rejected"
    ]
    rejection_reason: str | None
    fills: tuple[OrderFill, ...]
    transitions: tuple[OrderTransition, ...]


class LedgerEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    sequence: int
    timestamp: datetime
    kind: Literal[
        "opening_balance",
        "order_accepted",
        "order_cancelled",
        "order_rejected",
        "order_expired",
        "fill",
        "funding",
        "borrow",
        "mark",
    ]
    instrument: str | None
    order_id: str | None
    quantity: Decimal
    price: Decimal | None
    fee: Decimal
    cash_delta: Decimal
    realized_pnl: Decimal
    cash_after: Decimal
    equity_after: Decimal
    detail: str


class EquityPoint(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    timestamp: datetime
    cash: Decimal
    equity: Decimal
    gross_exposure: Decimal
    benchmark_equity: Decimal | None


class BacktestResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    run_id: str
    snapshot_id: str
    snapshot_sha256: str
    feature_artifact_sha256: str
    config_sha256: str
    engine_version: str
    runtime: dict[str, str]
    status: Literal["synthetic_simulation"]
    ledger: tuple[LedgerEntry, ...]
    orders: tuple[OrderRecord, ...]
    equity_curve: tuple[EquityPoint, ...]
    initial_equity: Decimal
    final_equity: Decimal
    total_return: Decimal
    benchmark_final_equity: Decimal | None
    benchmark_return: Decimal | None
    excess_return: Decimal | None
    max_drawdown: Decimal
    content_sha256: str

    def manifest(self) -> dict[str, Any]:
        return {
            "artifact_version": "l5-backtest-result-v1",
            "run_id": self.run_id,
            "content_sha256": self.content_sha256,
            "snapshot_id": self.snapshot_id,
            "snapshot_sha256": self.snapshot_sha256,
            "feature_artifact_sha256": self.feature_artifact_sha256,
            "config_sha256": self.config_sha256,
            "engine_version": self.engine_version,
            "runtime": self.runtime,
            "status": self.status,
            "initial_equity": str(self.initial_equity),
            "final_equity": str(self.final_equity),
            "total_return": str(self.total_return),
            "benchmark_return": str(self.benchmark_return)
            if self.benchmark_return is not None
            else None,
            "excess_return": str(self.excess_return) if self.excess_return is not None else None,
            "max_drawdown": str(self.max_drawdown),
            "ledger_entries": len(self.ledger),
            "orders": len(self.orders),
            "equity_points": len(self.equity_curve),
        }


@dataclass(slots=True)
class _MarketBar:
    observation: BarObservation
    event_time: datetime
    index: int
    open_time: datetime
    close_time: datetime


@dataclass(slots=True)
class _Position:
    quantity: Decimal = _ZERO
    average_price: Decimal = _ZERO


@dataclass(slots=True)
class _OpenOrder:
    order_id: str
    instrument: str
    created_at: datetime
    arrival_at: datetime
    expires_at: datetime
    source_bar_index: int
    target_weight: Decimal
    requested_quantity: Decimal
    remaining_quantity: Decimal
    status: str = "new"
    rejection_reason: str | None = None
    fills: list[OrderFill] = field(default_factory=list)
    transitions: list[OrderTransition] = field(default_factory=list)


class BacktestRunner:
    """Run a deterministic single-currency, market-order-only bar simulation."""

    def run(self, request: BacktestRequest) -> BacktestResult:
        self._verify_request(request)
        observations = [
            BarObservation.model_validate(
                {key: value for key, value in item.items() if key != "content_sha256"}
            )
            for item in request.snapshot.manifest["observations"]
        ]
        timeframe = request.features.timeframe_seconds
        convention = request.snapshot.manifest["time_convention"]
        if convention == "event_time":
            raise UnsupportedCapability(
                "event_time snapshots do not specify an interval boundary for bar-open execution"
            )
        excluded = {
            (instrument, event_time) for instrument, event_time in request.excluded_bar_keys
        }
        grouped: dict[str, list[_MarketBar]] = {}
        for observation in observations:
            event = observation.event_time
            if convention == "bar_start":
                open_time = event
                close_time = event + timedelta(seconds=timeframe)
            else:
                open_time = event - timedelta(seconds=timeframe)
                close_time = event
            grouped.setdefault(observation.instrument, []).append(
                _MarketBar(observation, event, -1, open_time, close_time)
            )
        for instrument, bars in grouped.items():
            bars.sort(key=lambda bar: bar.event_time)
            for index, bar in enumerate(bars):
                bar.index = index

        active_bars = {
            instrument: [bar for bar in bars if (instrument, bar.event_time) not in excluded]
            for instrument, bars in grouped.items()
        }
        decisions_by_time: dict[datetime, list[StrategyDecision]] = {}
        for decision in request.decisions:
            if (decision.instrument, decision.source_event_time) in excluded:
                continue
            decisions_by_time.setdefault(decision.submitted_at, []).append(decision)

        events: dict[datetime, dict[int, list[tuple[str, _MarketBar]]]] = {}
        for instrument, bars in active_bars.items():
            for bar in bars:
                events.setdefault(bar.close_time, {}).setdefault(0, []).append((instrument, bar))
                events.setdefault(bar.open_time, {}).setdefault(2, []).append((instrument, bar))
        for timestamp in decisions_by_time:
            events.setdefault(timestamp, {}).setdefault(1, [])

        if not events:
            raise BacktestRunError("no simulation events remain after data-gap exclusions")
        rules = request.market_rules
        config = request.config
        if set(grouped) - set(rules):
            raise BacktestRunError("market rules are required for every snapshot instrument")
        quote_currencies = {rules[instrument].quote_currency for instrument in grouped}
        if len(quote_currencies) != 1:
            raise UnsupportedCapability(
                "multi-currency accounting requires an explicit FX event stream"
            )
        marks: dict[str, Decimal] = {}
        previous_close_time: dict[str, datetime] = {}
        last_known_volume: dict[str, tuple[datetime, Decimal]] = {}
        positions = {instrument: _Position() for instrument in grouped}
        cash = config.initial_cash
        benchmark_cash = config.initial_cash
        benchmark_quantity = _ZERO
        benchmark_initialized = False
        benchmark_instrument = config.benchmark_instrument
        active_orders: dict[str, _OpenOrder] = {}
        all_orders: list[_OpenOrder] = []
        ledger: list[LedgerEntry] = []
        equity_curve: list[EquityPoint] = []
        last_timestamp = min(events)
        ledger_sequence = 0

        def equity() -> Decimal:
            return cash + sum(
                (positions[instrument].quantity * price for instrument, price in marks.items()),
                _ZERO,
            )

        def gross_exposure() -> Decimal:
            return sum(
                (
                    abs(positions[instrument].quantity * price)
                    for instrument, price in marks.items()
                ),
                _ZERO,
            )

        def append_ledger(
            timestamp: datetime,
            kind: str,
            *,
            instrument: str | None = None,
            order_id: str | None = None,
            quantity: Decimal = _ZERO,
            price: Decimal | None = None,
            fee: Decimal = _ZERO,
            cash_delta: Decimal = _ZERO,
            realized_pnl: Decimal = _ZERO,
            detail: str = "",
        ) -> None:
            nonlocal ledger_sequence
            ledger_sequence += 1
            ledger.append(
                LedgerEntry(
                    sequence=ledger_sequence,
                    timestamp=timestamp,
                    kind=kind,
                    instrument=instrument,
                    order_id=order_id,
                    quantity=quantity,
                    price=price,
                    fee=fee,
                    cash_delta=cash_delta,
                    realized_pnl=realized_pnl,
                    cash_after=cash,
                    equity_after=equity(),
                    detail=detail,
                )
            )

        def transition(order: _OpenOrder, to_status: str, timestamp: datetime, reason: str) -> None:
            old = order.status
            order.status = to_status
            order.transitions.append(
                OrderTransition(
                    timestamp=timestamp,
                    from_status=old,
                    to_status=to_status,
                    reason=reason,
                )
            )

        def quantize_quantity(quantity: Decimal, instrument: str) -> Decimal:
            lot = rules[instrument].lot_size
            return (quantity / lot).to_integral_value(rounding=ROUND_DOWN) * lot

        def execution_price(mid: Decimal, instrument: str, side: int) -> Decimal:
            rule = rules[instrument]
            adjustment = (config.half_spread_bps + config.slippage_bps) / Decimal(10000)
            raw = mid * (Decimal(1) + Decimal(side) * adjustment)
            rounding = ROUND_CEILING if side > 0 else ROUND_FLOOR
            ticks = (raw / rule.tick_size).to_integral_value(rounding=rounding)
            price = ticks * rule.tick_size
            if price <= 0:
                raise BacktestRunError("declared costs produce a non-positive execution price")
            return price

        def append_equity(timestamp: datetime) -> None:
            portfolio_equity = equity()
            benchmark_value = None
            if benchmark_instrument is not None:
                benchmark_mark = marks.get(benchmark_instrument)
                benchmark_value = benchmark_cash + (
                    benchmark_quantity * benchmark_mark if benchmark_mark is not None else _ZERO
                )
            point = EquityPoint(
                timestamp=timestamp,
                cash=cash,
                equity=portfolio_equity,
                gross_exposure=gross_exposure(),
                benchmark_equity=benchmark_value,
            )
            if equity_curve and equity_curve[-1].timestamp == timestamp:
                equity_curve[-1] = point
            else:
                equity_curve.append(point)

        def handle_close(timestamp: datetime, instrument: str, bar: _MarketBar) -> None:
            nonlocal cash
            observation = bar.observation
            mark = observation.close
            marks[instrument] = mark
            prior_time = previous_close_time.get(instrument)
            funding_rate = config.funding_rate_annual.get(instrument, _ZERO)
            position = positions[instrument]
            if prior_time is not None and position.quantity:
                elapsed = Decimal(str((timestamp - prior_time).total_seconds()))
                if funding_rate:
                    funding = position.quantity * mark * funding_rate * elapsed / _YEAR_SECONDS
                    cash -= funding
                    append_ledger(
                        timestamp,
                        "funding",
                        instrument=instrument,
                        quantity=position.quantity,
                        price=mark,
                        cash_delta=-funding,
                        detail="positive annualized rate charges longs and credits shorts",
                    )
                borrow_rate = config.borrow_rate_annual.get(instrument, _ZERO)
                if borrow_rate and position.quantity < 0:
                    borrow = abs(position.quantity) * mark * borrow_rate * elapsed / _YEAR_SECONDS
                    cash -= borrow
                    append_ledger(
                        timestamp,
                        "borrow",
                        instrument=instrument,
                        quantity=position.quantity,
                        price=mark,
                        cash_delta=-borrow,
                        detail="positive annualized borrow rate charges short positions",
                    )
            previous_close_time[instrument] = timestamp
            last_known_volume[instrument] = (timestamp, observation.volume)
            append_ledger(
                timestamp,
                "mark",
                instrument=instrument,
                quantity=position.quantity,
                price=mark,
                detail="bar close mark; equity includes unrealized P&L",
            )

        def handle_open(timestamp: datetime, instrument: str, bar: _MarketBar) -> None:
            nonlocal cash
            # The open is an executable mark only at this event, never at decision sizing.
            marks[instrument] = bar.observation.open
            if benchmark_instrument == instrument and not benchmark_initialized:
                # A one-bar dataset may close before a benchmark mark is observed.
                open_px = execution_price(bar.observation.open, instrument, 1)
                benchmark_quantity = quantize_quantity(config.initial_cash / open_px, instrument)
                fee = abs(benchmark_quantity * open_px) * config.fee_bps / Decimal(10000)
                benchmark_cash_delta = -(benchmark_quantity * open_px + fee)
                # Nonlocal benchmark state is updated below through its owner.
                _set_benchmark(benchmark_quantity, benchmark_cash_delta)
            order = active_orders.get(instrument)
            if order is None or bar.index <= order.source_bar_index:
                return
            if timestamp < order.arrival_at:
                return
            if timestamp >= order.expires_at:
                transition(
                    order, "expired", timestamp, "time-in-force elapsed before an eligible fill"
                )
                active_orders.pop(instrument, None)
                append_ledger(
                    timestamp, "order_expired", instrument=instrument, order_id=order.order_id
                )
                return
            remaining = abs(order.remaining_quantity)
            # Use only the prior close's already-known volume as a conservative
            # capacity proxy; current-bar volume is future information at the open.
            prior_liquidity = last_known_volume.get(instrument)
            available_volume = (
                prior_liquidity[1]
                if prior_liquidity is not None and prior_liquidity[0] == timestamp
                else _ZERO
            )
            max_fill = quantize_quantity(available_volume * config.max_participation, instrument)
            fill_abs = min(remaining, max_fill)
            fill_abs = quantize_quantity(fill_abs, instrument)
            if fill_abs <= 0:
                return
            side = 1 if order.remaining_quantity > 0 else -1
            fill_quantity = fill_abs * side
            fill_price = execution_price(bar.observation.open, instrument, side)
            fee = abs(fill_quantity * fill_price) * config.fee_bps / Decimal(10000)
            cash_delta = -fill_quantity * fill_price - fee
            old_position = positions[instrument]
            realized = _apply_position_fill(old_position, fill_quantity, fill_price)
            cash += cash_delta
            order.remaining_quantity -= fill_quantity
            order.fills.append(
                OrderFill(
                    timestamp=timestamp,
                    bar_event_time=bar.event_time,
                    quantity=fill_quantity,
                    price=fill_price,
                    fee=fee,
                    cash_delta=cash_delta,
                )
            )
            filled = order.requested_quantity - order.remaining_quantity
            if order.remaining_quantity == 0:
                transition(order, "filled", timestamp, "requested quantity fully executed")
                active_orders.pop(instrument, None)
            else:
                transition(
                    order, "partially_filled", timestamp, "bar participation limit capped fill"
                )
            append_ledger(
                timestamp,
                "fill",
                instrument=instrument,
                order_id=order.order_id,
                quantity=fill_quantity,
                price=fill_price,
                fee=fee,
                cash_delta=cash_delta,
                realized_pnl=realized,
                detail=f"cumulative_fill={filled};remaining={order.remaining_quantity}",
            )

        # Closure-based state holder keeps benchmark handling local and explicit.
        def _set_benchmark(quantity: Decimal, cash_delta: Decimal) -> None:
            nonlocal benchmark_quantity, benchmark_cash, benchmark_initialized
            benchmark_quantity = quantity
            benchmark_cash += cash_delta
            benchmark_initialized = True

        append_ledger(
            last_timestamp,
            "opening_balance",
            cash_delta=cash,
            detail=f"initial cash in {next(iter(quote_currencies))}",
        )
        for timestamp in sorted(events):
            last_timestamp = timestamp
            priorities = events[timestamp]
            for instrument, bar in sorted(
                priorities.get(0, []), key=lambda item: (item[0], item[1].event_time)
            ):
                handle_close(timestamp, instrument, bar)
            if priorities.get(1) is not None:
                for decision in sorted(
                    decisions_by_time.get(timestamp, []),
                    key=lambda item: item.instrument,
                ):
                    self._handle_decision(
                        request,
                        decision,
                        timestamp,
                        grouped,
                        marks,
                        positions,
                        equity,
                        active_orders,
                        all_orders,
                        append_ledger,
                        transition,
                        quantize_quantity,
                        len(all_orders),
                    )
            for instrument, bar in sorted(
                priorities.get(2, []), key=lambda item: (item[0], item[1].event_time)
            ):
                handle_open(timestamp, instrument, bar)
            if priorities.get(0):
                append_equity(timestamp)

        for instrument, order in list(active_orders.items()):
            transition(
                order, "expired", last_timestamp, "simulation ended with an unfilled remainder"
            )
            append_ledger(
                last_timestamp, "order_expired", instrument=instrument, order_id=order.order_id
            )
        active_orders.clear()
        if not equity_curve:
            raise BacktestRunError("no eligible close events remain after data-gap exclusions")

        final_equity = equity()
        total_return = final_equity / config.initial_cash - Decimal(1)
        benchmark_final = None
        benchmark_return = None
        excess_return = None
        if benchmark_instrument is not None:
            benchmark_mark = marks.get(benchmark_instrument)
            if benchmark_mark is None:
                raise BacktestRunError("benchmark has no observed close mark")
            benchmark_final = benchmark_cash + benchmark_quantity * benchmark_mark
            benchmark_return = benchmark_final / config.initial_cash - Decimal(1)
            excess_return = total_return - benchmark_return
        max_drawdown = _max_drawdown(
            [config.initial_cash, *(point.equity for point in equity_curve)]
        )

        runtime = {
            "python": platform.python_version(),
            "decimal": "base-10 Decimal",
            "float_math": "not used for ledger",
        }
        config_payload = {
            "portfolio_config": request.config.model_dump(mode="json"),
            "market_rules": {
                instrument: rule.model_dump(mode="json")
                for instrument, rule in sorted(request.market_rules.items())
            },
            "decisions": [decision.model_dump(mode="json") for decision in request.decisions],
            "excluded_bar_keys": [
                [instrument, event_time.isoformat()]
                for instrument, event_time in request.excluded_bar_keys
            ],
            "run_label": request.run_label,
        }
        config_sha = _hash(config_payload)
        header = {
            "engine_version": ENGINE_VERSION,
            "snapshot_id": request.snapshot.snapshot_id,
            "snapshot_sha256": request.snapshot.content_sha256,
            "feature_artifact_sha256": request.features.content_sha256,
            "config_sha256": config_sha,
            "runtime": runtime,
            "ledger": [entry.model_dump(mode="json") for entry in ledger],
            "orders": [_order_record(order).model_dump(mode="json") for order in all_orders],
            "equity_curve": [point.model_dump(mode="json") for point in equity_curve],
        }
        content_hash = _hash(header)
        run_id = f"L5RUN_{content_hash[:32]}"
        return BacktestResult(
            run_id=run_id,
            snapshot_id=request.snapshot.snapshot_id,
            snapshot_sha256=request.snapshot.content_sha256,
            feature_artifact_sha256=request.features.content_sha256,
            config_sha256=config_sha,
            engine_version=ENGINE_VERSION,
            runtime=runtime,
            status="synthetic_simulation",
            ledger=tuple(ledger),
            orders=tuple(_order_record(order) for order in all_orders),
            equity_curve=tuple(equity_curve),
            initial_equity=config.initial_cash,
            final_equity=final_equity,
            total_return=total_return,
            benchmark_final_equity=benchmark_final,
            benchmark_return=benchmark_return,
            excess_return=excess_return,
            max_drawdown=max_drawdown,
            content_sha256=content_hash,
        )

    def _verify_request(self, request: BacktestRequest) -> None:
        if not isinstance(request, BacktestRequest):
            raise BacktestRunError("request must be a validated BacktestRequest")
        plan = FeaturePlan(
            timeframe_seconds=request.features.timeframe_seconds,
            definitions=request.features.definitions,
        )
        verified = FeatureEngine().compute(request.snapshot, plan)
        if verified.content_sha256 != request.features.content_sha256:
            raise BacktestRunError(
                "feature artifact does not reproduce from its pinned snapshot and plan"
            )
        if request.features.snapshot_id != request.snapshot.snapshot_id:
            raise BacktestRunError("feature artifact snapshot ID mismatch")
        if request.snapshot.manifest.get("time_convention") not in {"bar_start", "bar_end"}:
            raise UnsupportedCapability(
                "backtesting requires bar_start or bar_end timestamp semantics"
            )
        if request.snapshot.manifest.get("corporate_actions_context_only"):
            raise UnsupportedCapability(
                "corporate-action effects are context-only and no adjustment/accounting model is configured"
            )
        raw_instruments = {
            item["instrument"] for item in request.snapshot.manifest.get("observations", [])
        }
        if raw_instruments - set(request.market_rules):
            raise BacktestRunError("market rules are required for every input instrument")
        if (
            request.config.benchmark_instrument is not None
            and request.config.benchmark_instrument not in raw_instruments
        ):
            raise BacktestRunError("benchmark instrument is absent from the pinned snapshot")
        if request.snapshot.manifest.get("adjustment_basis") == "unknown":
            raise UnsupportedCapability(
                "unknown adjustment basis cannot be simulated as if it were raw"
            )
        currencies = {
            request.market_rules[instrument].quote_currency for instrument in raw_instruments
        }
        if len(currencies) > 1:
            raise UnsupportedCapability(
                "multi-currency accounting requires an explicit FX event stream"
            )
        if not request.config.allow_short and any(
            decision.target_weight < 0 for decision in request.decisions
        ):
            raise BacktestRunError("negative target weight is incompatible with allow_short=false")
        if request.config.allow_short and raw_instruments - set(request.config.borrow_rate_annual):
            raise BacktestRunError(
                "short-enabled runs require an explicit annual borrow rate, including explicit zero, for each instrument"
            )

        feature_rows = {
            (row.instrument, row.event_time): (index, row)
            for index, row in enumerate(request.features.rows)
        }
        seen: set[tuple[datetime, str]] = set()
        for decision in request.decisions:
            key = (decision.submitted_at, decision.instrument)
            if key in seen:
                raise BacktestRunError(
                    "only one target decision per instrument and submission time is allowed"
                )
            seen.add(key)
            source = feature_rows.get((decision.instrument, decision.source_event_time))
            if source is None or source[1].decision_time != decision.source_decision_time:
                raise BacktestRunError(
                    "decision does not reference a row in the pinned feature artifact"
                )
            if decision.feature_artifact_sha256 != request.features.content_sha256:
                raise BacktestRunError("decision references a different feature artifact")
            for feature_id in decision.feature_ids:
                if feature_id not in request.features.columns:
                    raise BacktestRunError(f"unknown decision feature {feature_id!r}")
                if request.features.value(feature_id, source[0]) is None:
                    raise BacktestRunError(
                        f"decision feature {feature_id!r} is null at decision time"
                    )
                available = request.features.available_at(feature_id, source[0])
                if available is None or available > decision.source_decision_time:
                    raise BacktestRunError(
                        f"decision feature {feature_id!r} was not available at decision time"
                    )
            if decision.submitted_at > max(
                row.decision_time for row in request.features.rows
            ) + timedelta(seconds=request.config.max_order_age_seconds):
                raise BacktestRunError(
                    "decision submission lies beyond the pinned snapshot horizon"
                )

    def _handle_decision(
        self,
        request: BacktestRequest,
        decision: StrategyDecision,
        timestamp: datetime,
        grouped: dict[str, list[_MarketBar]],
        marks: dict[str, Decimal],
        positions: dict[str, _Position],
        equity_fn,
        active_orders: dict[str, _OpenOrder],
        all_orders: list[_OpenOrder],
        append_ledger,
        transition,
        quantize_quantity,
        sequence: int,
    ) -> None:
        instrument = decision.instrument
        if instrument not in marks:
            raise BacktestRunError(
                "cannot size a position before the instrument has a causally known mark"
            )
        previous = active_orders.pop(instrument, None)
        if previous is not None:
            transition(previous, "cancelled", timestamp, "superseded by a newer target decision")
            append_ledger(
                timestamp, "order_cancelled", instrument=instrument, order_id=previous.order_id
            )
        current_equity = equity_fn()
        if current_equity <= 0:
            raise BacktestRunError("non-positive equity prevents target-weight sizing")
        desired = quantize_quantity(
            current_equity * decision.target_weight / marks[instrument], instrument
        )
        current = positions[instrument].quantity
        delta = quantize_quantity(desired - current, instrument)
        if delta == 0:
            return
        if not request.config.allow_short and desired < 0:
            raise BacktestRunError("target position would create a short while shorts are disabled")
        projected = {
            name: (desired if name == instrument else position.quantity)
            for name, position in positions.items()
        }
        for pending_instrument, pending_order in active_orders.items():
            if pending_instrument != instrument:
                projected[pending_instrument] += pending_order.remaining_quantity
        projected_gross = sum(
            (abs(quantity * marks[name]) for name, quantity in projected.items() if name in marks),
            _ZERO,
        )
        if projected_gross / current_equity > request.config.max_gross_leverage:
            self._create_rejected(
                request,
                decision,
                timestamp,
                delta,
                sequence,
                "projected gross exposure exceeds configured leverage limit",
                all_orders,
                append_ledger,
            )
            return
        source_index = next(
            bar.index for bar in grouped[instrument] if bar.event_time == decision.source_event_time
        )
        order_id = _hash(
            {
                "snapshot": request.snapshot.content_sha256,
                "features": request.features.content_sha256,
                "source_event_time": decision.source_event_time.isoformat(),
                "submitted_at": timestamp.isoformat(),
                "instrument": instrument,
                "sequence": sequence,
            }
        )[:32]
        order = _OpenOrder(
            order_id=order_id,
            instrument=instrument,
            created_at=timestamp,
            arrival_at=timestamp + timedelta(seconds=request.config.latency_seconds),
            expires_at=timestamp + timedelta(seconds=request.config.max_order_age_seconds),
            source_bar_index=source_index,
            target_weight=decision.target_weight,
            requested_quantity=delta,
            remaining_quantity=delta,
        )
        transition(order, "accepted", timestamp, "validated market order accepted")
        all_orders.append(order)
        active_orders[instrument] = order
        append_ledger(
            timestamp,
            "order_accepted",
            instrument=instrument,
            order_id=order_id,
            quantity=delta,
            detail=f"target_weight={decision.target_weight};arrival={order.arrival_at.isoformat()}",
        )

    def _create_rejected(
        self,
        request: BacktestRequest,
        decision: StrategyDecision,
        timestamp: datetime,
        quantity: Decimal,
        sequence: int,
        reason: str,
        all_orders: list[_OpenOrder],
        append_ledger,
    ) -> None:
        order_id = _hash(
            {
                "snapshot": request.snapshot.content_sha256,
                "features": request.features.content_sha256,
                "submitted_at": timestamp.isoformat(),
                "instrument": decision.instrument,
                "sequence": sequence,
                "rejected": reason,
            }
        )[:32]
        rejected = _OpenOrder(
            order_id=order_id,
            instrument=decision.instrument,
            created_at=timestamp,
            arrival_at=timestamp,
            expires_at=timestamp,
            source_bar_index=-1,
            target_weight=decision.target_weight,
            requested_quantity=quantity,
            remaining_quantity=quantity,
            rejection_reason=reason,
        )
        rejected.status = "new"
        rejected.transitions.append(
            OrderTransition(
                timestamp=timestamp, from_status="new", to_status="rejected", reason=reason
            )
        )
        rejected.status = "rejected"
        all_orders.append(rejected)
        append_ledger(
            timestamp,
            "order_rejected",
            instrument=decision.instrument,
            order_id=order_id,
            quantity=quantity,
            detail=reason,
        )


def _apply_position_fill(position: _Position, quantity: Decimal, price: Decimal) -> Decimal:
    old_quantity = position.quantity
    old_average = position.average_price
    if old_quantity == 0 or old_quantity * quantity > 0:
        new_abs = abs(old_quantity) + abs(quantity)
        position.average_price = (abs(old_quantity) * old_average + abs(quantity) * price) / new_abs
        position.quantity = old_quantity + quantity
        return _ZERO
    closing = min(abs(old_quantity), abs(quantity))
    realized = closing * (price - old_average) * (Decimal(1) if old_quantity > 0 else Decimal(-1))
    new_quantity = old_quantity + quantity
    if new_quantity == 0:
        position.quantity = _ZERO
        position.average_price = _ZERO
    elif old_quantity * new_quantity > 0:
        position.quantity = new_quantity
    else:
        position.quantity = new_quantity
        position.average_price = price
    return realized


def _order_record(order: _OpenOrder) -> OrderRecord:
    return OrderRecord(
        order_id=order.order_id,
        instrument=order.instrument,
        created_at=order.created_at,
        arrival_at=order.arrival_at,
        expires_at=order.expires_at,
        target_weight=order.target_weight,
        requested_quantity=order.requested_quantity,
        filled_quantity=order.requested_quantity - order.remaining_quantity,
        status=order.status,
        rejection_reason=order.rejection_reason,
        fills=tuple(order.fills),
        transitions=tuple(order.transitions),
    )


def _max_drawdown(values) -> Decimal:
    peak: Decimal | None = None
    max_dd = _ZERO
    for value in values:
        peak = value if peak is None or value > peak else peak
        if peak and peak > 0:
            drawdown = value / peak - Decimal(1)
            max_dd = min(max_dd, drawdown)
    return max_dd


def _hash(value: Any) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    return hashlib.sha256(encoded).hexdigest()
