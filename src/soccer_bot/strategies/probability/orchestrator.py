from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from soccer_bot.adapters.statsbomb_loader import load_xg_priors, seed_elo_ratings
from soccer_bot.adapters.soccer_feed import ApiFootballClient, load_fixture_bindings
from soccer_bot.market_data.orderbook import OrderBookStore
from soccer_bot.persistence.writers import insert_decision
from soccer_bot.risk.manager import RiskConfig, RiskDecision, RiskManager, TradeIntent
from soccer_bot.strategies.probability.adapter import (
    FixtureBinding,
    FixtureBoundMatchResultModel,
)
from soccer_bot.strategies.probability.match_result import (
    MatchResultModel,
    form_adjustment_from_standings,
    parse_standings_form,
)
from soccer_bot.strategies.probability.recorder import FairValueRecorder

logger = logging.getLogger(__name__)

_OUTCOMES = ("home", "draw", "away")
DEFAULT_STATSBOMB_PATH = Path("data/statsbomb_priors.json")


@dataclass(frozen=True)
class ProbabilityRuntimeConfig:
    statsbomb_path: Path = DEFAULT_STATSBOMB_PATH
    fixture_map_path: Path = Path("config/fixture_map.yaml")
    scan_interval_sec: float = 5.0
    risk: RiskConfig = RiskConfig()


@dataclass(frozen=True)
class ProbabilityComponents:
    model: FixtureBoundMatchResultModel | None
    bindings: Mapping[int, FixtureBinding]
    ticker_to_fixture: Mapping[str, int]


def build_probability_components(
    conn: Any,
    config: ProbabilityRuntimeConfig,
    *,
    now_provider: Callable[[], datetime] | None = None,
    form_adjustments: Mapping[str, float] | None = None,
) -> ProbabilityComponents:
    del conn  # reserved for future DB-backed form snapshots
    bindings = load_fixture_bindings(config.fixture_map_path)
    ticker_to_fixture = _ticker_to_fixture_map(bindings)
    model = _build_model(
        config.statsbomb_path,
        bindings,
        now_provider=now_provider,
        form_adjustments=form_adjustments,
    )
    return ProbabilityComponents(
        model=model,
        bindings=bindings,
        ticker_to_fixture=ticker_to_fixture,
    )


async def load_form_adjustments_from_client(
    client: ApiFootballClient | None,
) -> dict[str, float]:
    if client is None or not client.api_key:
        return {}
    try:
        raw = await client.fetch_standings()
        form = parse_standings_form(raw)
        return form_adjustment_from_standings(form)
    except Exception:
        logger.warning("Failed to load API-Football form adjustments.", exc_info=True)
        return {}


def _build_model(
    statsbomb_path: Path,
    bindings: Mapping[int, FixtureBinding],
    *,
    now_provider: Callable[[], datetime] | None = None,
    form_adjustments: Mapping[str, float] | None = None,
) -> FixtureBoundMatchResultModel | None:
    if not bindings:
        logger.warning("No fixture bindings loaded; probability model unavailable.")
        return None
    if not statsbomb_path.exists():
        logger.warning(
            "StatsBomb priors file %s not found; probability model unavailable.",
            statsbomb_path,
        )
        return None

    priors = load_xg_priors(statsbomb_path)
    elos = seed_elo_ratings(priors)
    base_model = MatchResultModel(elos)
    return FixtureBoundMatchResultModel(
        base_model,
        bindings,
        form_adjustments=form_adjustments,
        now_provider=now_provider,
    )


def _ticker_to_fixture_map(bindings: Mapping[int, FixtureBinding]) -> dict[str, int]:
    mapping: dict[str, int] = {}
    for fixture_id, binding in bindings.items():
        for ticker in binding.tickers:
            mapping[ticker] = fixture_id
    return mapping


def _cluster_id(ticker: str) -> str:
    prefix, _, suffix = ticker.rpartition("-")
    if suffix.upper() in {"H", "D", "A"} and prefix:
        return prefix
    return ticker


def _broker_has_exposure(broker: Any | None, ticker: str) -> bool:
    if broker is None:
        return False
    has_open = getattr(broker, "has_open_exposure", None)
    if callable(has_open):
        return bool(has_open(ticker))
    position = getattr(broker, "position", None)
    if callable(position):
        return getattr(position(ticker), "qty", 0) != 0
    return False


async def probability_scan_loop(
    *,
    stop_event: Any,
    conn: Any,
    store: OrderBookStore,
    tickers: list[str],
    config: ProbabilityRuntimeConfig,
    execution_engine: Any | None = None,
    broker: Any | None = None,
    risk_manager: RiskManager | None = None,
    kill_switch: Any | None = None,
    soccer_client: ApiFootballClient | None = None,
    now_provider: Callable[[], datetime] | None = None,
) -> None:
    now = now_provider or (lambda: datetime.now(UTC))
    form_adjustments = await load_form_adjustments_from_client(soccer_client)
    components = build_probability_components(
        conn,
        config,
        now_provider=now,
        form_adjustments=form_adjustments,
    )
    recorder = FairValueRecorder(conn, now_provider=now)
    manager = risk_manager or RiskManager(config.risk)

    if components.model is None:
        logger.warning("Probability scan loop idle: model unavailable.")
        while not stop_event.is_set():
            try:
                await _wait_for_interval(stop_event, config.scan_interval_sec)
            except asyncio.CancelledError:
                raise
        return

    while not stop_event.is_set():
        if kill_switch is not None and kill_switch.is_triggered:
            try:
                await _wait_for_interval(stop_event, config.scan_interval_sec)
            except asyncio.CancelledError:
                raise
            continue

        if soccer_client is not None:
            form_adjustments = await load_form_adjustments_from_client(soccer_client)
            components = build_probability_components(
                conn,
                config,
                now_provider=now,
                form_adjustments=form_adjustments,
            )

        await run_probability_scan_once(
            conn=conn,
            store=store,
            tickers=tickers,
            components=components,
            recorder=recorder,
            risk_manager=manager,
            engine=execution_engine,
            broker=broker,
            kill_switch=kill_switch,
            now_provider=now,
        )
        try:
            await _wait_for_interval(stop_event, config.scan_interval_sec)
        except asyncio.CancelledError:
            raise


async def run_probability_scan_once(
    *,
    conn: Any,
    store: OrderBookStore,
    tickers: list[str],
    components: ProbabilityComponents,
    recorder: FairValueRecorder,
    risk_manager: RiskManager,
    engine: Any | None,
    broker: Any | None,
    kill_switch: Any | None = None,
    now_provider: Callable[[], datetime],
) -> None:
    if components.model is None:
        return
    if kill_switch is not None and kill_switch.is_triggered:
        return

    recorded_fixtures: set[int] = set()
    fixture_predictions: dict[int, Any] = {}

    for ticker in tickers:
        fixture_id = components.ticker_to_fixture.get(ticker)
        if fixture_id is None:
            await _log_skip(
                conn,
                ticker=ticker,
                action="skip:no_binding",
                reason={"ticker": ticker},
                now_provider=now_provider,
            )
            logger.info("probability_skip ticker=%s reason=no_binding", ticker)
            continue

        if fixture_id not in recorded_fixtures:
            prediction = components.model.predict(fixture_id)
            await recorder.record_batch(prediction)
            recorded_fixtures.add(fixture_id)
            fixture_predictions[fixture_id] = prediction
            await _log_decision(
                conn,
                ticker=ticker,
                action="recorded",
                reason={
                    "fixture_id": fixture_id,
                    "tickers": {
                        outcome: prediction[outcome] for outcome in _OUTCOMES
                    },
                },
                now_provider=now_provider,
            )

        prediction = fixture_predictions.get(fixture_id)
        if prediction is None:
            prediction = components.model.predict(fixture_id)
            fixture_predictions[fixture_id] = prediction

        outcome = _outcome_for_ticker(ticker, components.bindings[fixture_id])
        if outcome is None:
            await _log_skip(
                conn,
                ticker=ticker,
                action="skip:no_binding",
                reason={"ticker": ticker, "fixture_id": fixture_id},
                now_provider=now_provider,
            )
            logger.info("probability_skip ticker=%s reason=no_binding", ticker)
            continue

        try:
            book = store.get(ticker)
        except KeyError:
            await _log_skip(
                conn,
                ticker=ticker,
                action="skip:missing_book",
                reason={"ticker": ticker, "fixture_id": fixture_id},
                now_provider=now_provider,
            )
            logger.info("probability_skip ticker=%s reason=missing_book", ticker)
            continue

        yes_ask = book.yes_ask
        if yes_ask is None:
            await _log_skip(
                conn,
                ticker=ticker,
                action="skip:missing_book",
                reason={"ticker": ticker, "fixture_id": fixture_id, "detail": "no_yes_ask"},
                now_provider=now_provider,
            )
            logger.info("probability_skip ticker=%s reason=missing_book", ticker)
            continue

        p_fair = prediction["probs"][outcome]
        edge = p_fair - (yes_ask / 100.0)
        if edge <= 0.0:
            await _log_skip(
                conn,
                ticker=ticker,
                action="skip:no_edge",
                reason={
                    "ticker": ticker,
                    "fixture_id": fixture_id,
                    "outcome": outcome,
                    "p_fair": p_fair,
                    "yes_ask_cents": yes_ask,
                    "edge": edge,
                },
                now_provider=now_provider,
            )
            logger.info(
                "probability_skip ticker=%s reason=no_edge p_fair=%.4f yes_ask=%s",
                ticker,
                p_fair,
                yes_ask,
            )
            continue

        qty = risk_manager.size_position(p_fair, yes_ask)
        if qty <= 0:
            await _log_skip(
                conn,
                ticker=ticker,
                action="skip:zero_size",
                reason={
                    "ticker": ticker,
                    "fixture_id": fixture_id,
                    "p_fair": p_fair,
                    "yes_ask_cents": yes_ask,
                },
                now_provider=now_provider,
            )
            logger.info("probability_skip ticker=%s reason=zero_size", ticker)
            continue

        if _broker_has_exposure(broker, ticker):
            await _log_skip(
                conn,
                ticker=ticker,
                action="skip:existing_exposure",
                reason={"ticker": ticker, "fixture_id": fixture_id},
                now_provider=now_provider,
            )
            logger.info("probability_skip ticker=%s reason=existing_exposure", ticker)
            continue

        if engine is None:
            await _log_skip(
                conn,
                ticker=ticker,
                action="skip:no_execution",
                reason={"ticker": ticker, "qty": qty},
                now_provider=now_provider,
            )
            logger.info("probability_skip ticker=%s reason=no_execution", ticker)
            continue

        intent = TradeIntent(
            ticker=ticker,
            side="yes",
            qty=qty,
            price_cents=yes_ask,
            cluster_id=_cluster_id(ticker),
        )
        approval: RiskDecision = risk_manager.approve_trade(intent)
        if not approval.allowed:
            await _log_skip(
                conn,
                ticker=ticker,
                action="skip:risk_rejected",
                reason={
                    "ticker": ticker,
                    "fixture_id": fixture_id,
                    "reason": approval.reason,
                },
                now_provider=now_provider,
            )
            logger.info(
                "probability_skip ticker=%s reason=risk_rejected detail=%s",
                ticker,
                approval.reason,
            )
            continue

        if broker is not None:
            yes_size_at_price = book.no_bids[0].size if book.no_bids else 0
            no_size_at_price = book.yes_bids[0].size if book.yes_bids else 0
            broker.on_book_update(
                book.ticker,
                yes_ask=book.yes_ask,
                no_ask=book.no_ask,
                yes_size_at_price=yes_size_at_price,
                no_size_at_price=no_size_at_price,
            )

        order = await engine.place_limit(ticker, "yes", yes_ask, qty)
        await _log_decision(
            conn,
            ticker=ticker,
            action="executed",
            reason={
                "fixture_id": fixture_id,
                "outcome": outcome,
                "p_fair": p_fair,
                "yes_ask_cents": yes_ask,
                "edge": edge,
                "qty": qty,
                "order_status": getattr(order, "status", "unknown"),
            },
            now_provider=now_provider,
        )
        logger.info(
            "probability_executed ticker=%s qty=%d yes_ask=%s edge=%.4f",
            ticker,
            qty,
            yes_ask,
            edge,
        )


def _outcome_for_ticker(ticker: str, binding: FixtureBinding) -> str | None:
    by_outcome = binding.tickers_by_outcome
    for outcome, mapped_ticker in by_outcome.items():
        if mapped_ticker == ticker:
            return outcome
    return None


async def _log_skip(
    conn: Any,
    *,
    ticker: str,
    action: str,
    reason: dict[str, Any],
    now_provider: Callable[[], datetime],
) -> None:
    await _log_decision(
        conn,
        ticker=ticker,
        action=action,
        reason=reason,
        now_provider=now_provider,
    )


async def _log_decision(
    conn: Any,
    *,
    ticker: str,
    action: str,
    reason: dict[str, Any],
    now_provider: Callable[[], datetime],
) -> None:
    await insert_decision(
        conn,
        {
            "strategy": "probability",
            "ticker": ticker,
            "action": action,
            "reason_json": json.dumps(reason),
            "created_at": now_provider().isoformat(),
        },
    )


async def _wait_for_interval(stop_event: Any, interval_sec: float) -> None:
    await asyncio.wait_for(stop_event.wait(), timeout=interval_sec)
