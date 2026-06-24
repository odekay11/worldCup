from __future__ import annotations

import argparse
import asyncio
import inspect
import json
import logging
import os
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Awaitable, Callable

import yaml
import httpx

from soccer_bot.adapters.kalshi_rest import list_open_markets
from soccer_bot.adapters.kalshi_ws import KalshiWsClient
from soccer_bot.config import Settings
from soccer_bot.market_data.orderbook import OrderBookStore
from soccer_bot.market_data.subscription import filter_soccer_markets, tiered_subscription
from soccer_bot.market_graph.loader import load_market_graph
from soccer_bot.market_graph.models import MarketGraph
from soccer_bot.persistence.db import init_db
from soccer_bot.persistence.writers import insert_market_snapshots

logger = logging.getLogger(__name__)

DEFAULT_DB_PATH = Path("data/bot.db")
DEFAULT_SNAPSHOT_FLUSH_SEC = 3.0
DEFAULT_TOP_OF_BOOK_LOG_SEC = 5.0
DEFAULT_MARKET_GRAPH_REFRESH_SEC = 3600.0
DEFAULT_MARKET_GRAPH_OVERRIDES_PATH = Path("config/market_graph.yaml")


DEFAULT_FIXTURE_MAP_PATH = Path("config/fixture_map.yaml")
DEFAULT_KILL_SWITCH_PATH = Path("data/kill_switch.trigger")
DEFAULT_HIBERNATE_AUTO_AFTER = "2026-07-20"
FINISHED_MATCH_STATUSES = frozenset({"FT", "AET", "PEN", "AWD", "WO"})
_TRANSIENT_NETWORK_ERRORS = (httpx.ConnectError, httpx.TimeoutException, OSError)


@dataclass(frozen=True)
class SettlementConfig:
    enabled: bool = True
    poll_sec: float = 60.0
    fixture_map_path: Path = DEFAULT_FIXTURE_MAP_PATH
    league_id: int = 1
    season: int = 2026


@dataclass
class SettlementState:
    settled_tickers: set[str]
    calendar: Any
    reconciler: Any


@dataclass(frozen=True)
class ProbabilityConfig:
    statsbomb_path: Path = Path("data/statsbomb_priors.json")
    fixture_map_path: Path = DEFAULT_FIXTURE_MAP_PATH
    scan_interval_sec: float = 5.0


@dataclass(frozen=True)
class StrategyConfig:
    arbitrage: bool = True
    probability: bool = False


@dataclass(frozen=True)
class HibernateConfig:
    enabled: bool = False
    auto_after: str | None = DEFAULT_HIBERNATE_AUTO_AFTER


@dataclass(frozen=True)
class MainConfig:
    db_path: Path = DEFAULT_DB_PATH
    paper_fill_model: str | None = None
    tier1_max_tickers: int = 50
    tier1_hours_before_kickoff: int = 24
    snapshot_flush_sec: float = DEFAULT_SNAPSHOT_FLUSH_SEC
    top_of_book_log_sec: float = DEFAULT_TOP_OF_BOOK_LOG_SEC
    market_graph_refresh_sec: float = DEFAULT_MARKET_GRAPH_REFRESH_SEC
    market_graph_overrides_path: Path = DEFAULT_MARKET_GRAPH_OVERRIDES_PATH
    strategies: StrategyConfig = StrategyConfig()
    probability: ProbabilityConfig = ProbabilityConfig()
    default_order_mode: str = "maker"
    partial_basket_timeout_sec: float = 30.0
    taker_slippage_cap_cents: int = 5
    settlement: SettlementConfig = SettlementConfig()


@dataclass
class ExecutionComponents:
    engine: Any | None = None
    broker: Any | None = None
    basket_executor: Any | None = None


@dataclass
class MarketGraphHolder:
    graph: MarketGraph | None = None


def load_optional_yaml_config(config_path: str | Path | None) -> dict[str, Any]:
    if config_path is None:
        return {}

    path = Path(config_path)
    if not path.exists():
        logger.warning("Config file %s not found; using defaults/env.", path)
        return {}

    loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    return loaded if isinstance(loaded, dict) else {}


def resolve_hibernate_config(yaml_config: dict[str, Any]) -> HibernateConfig:
    hibernate = yaml_config.get("hibernate")
    enabled = _bool_config(hibernate, "enabled", False)
    auto_after = _str_config(hibernate, "auto_after") or DEFAULT_HIBERNATE_AUTO_AFTER
    return HibernateConfig(enabled=enabled, auto_after=auto_after)


def is_hibernate_active(config: HibernateConfig, *, now: datetime) -> bool:
    if config.enabled:
        return True
    if not config.auto_after:
        return False
    try:
        auto_after = date.fromisoformat(config.auto_after)
    except ValueError:
        logger.warning("Invalid hibernate.auto_after date: %s", config.auto_after)
        return False
    return now.date() >= auto_after


def open_position_tickers(broker: Any) -> set[str]:
    positions = getattr(broker, "_positions", {})
    tickers: set[str] = set()
    for ticker, position in positions.items():
        if getattr(position, "qty", 0) != 0:
            tickers.add(str(ticker))
    return tickers


def apply_kill_switch_trigger_file(kill_switch: Any, path: Path) -> str | None:
    if not path.exists():
        return None
    if kill_switch.is_triggered:
        return None
    reason = path.read_text(encoding="utf-8").strip() or "operator"
    kill_switch.trigger(reason)
    return reason


async def _notify_hibernate_entered(alert_service: Any | None, *, reason: str) -> None:
    logger.info("hibernate_entered reason=%s", reason)
    if alert_service is None:
        return
    notify = getattr(alert_service, "hibernate_entered", None)
    if notify is not None:
        await notify(reason=reason)


def resolve_main_config(yaml_config: dict[str, Any]) -> MainConfig:
    subscription = yaml_config.get("subscription")
    paper = yaml_config.get("paper")
    persistence = yaml_config.get("persistence")
    market_graph = yaml_config.get("market_graph")
    strategies = yaml_config.get("strategies")
    probability_yaml = yaml_config.get("probability")
    execution = yaml_config.get("execution")
    kill_switch = yaml_config.get("kill_switch")
    soccer_feed = yaml_config.get("soccer_feed")
    settlement_yaml = yaml_config.get("settlement")

    tier1_max = _int_config(subscription, "tier1_max_tickers", 50)
    tier1_hours = _int_config(subscription, "tier1_hours_before_kickoff", 24)
    fill_model = _str_config(paper, "fill_model")
    db_path = Path(_str_config(persistence, "db_path") or str(DEFAULT_DB_PATH))
    snapshot_flush_sec = _float_config(
        persistence,
        "snapshot_flush_sec",
        DEFAULT_SNAPSHOT_FLUSH_SEC,
    )
    top_of_book_log_sec = _float_config(
        persistence,
        "top_of_book_log_sec",
        DEFAULT_TOP_OF_BOOK_LOG_SEC,
    )
    market_graph_refresh_sec = _float_config(
        market_graph,
        "refresh_sec",
        DEFAULT_MARKET_GRAPH_REFRESH_SEC,
    )
    overrides_path = Path(
        _str_config(market_graph, "overrides_path") or str(DEFAULT_MARKET_GRAPH_OVERRIDES_PATH)
    )
    strategy_config = StrategyConfig(
        arbitrage=_bool_config(strategies, "arbitrage", True),
        probability=_bool_config(strategies, "probability", False),
    )
    probability_config = ProbabilityConfig(
        statsbomb_path=Path(
            _str_config(probability_yaml, "statsbomb_path")
            or "data/statsbomb_priors.json"
        ),
        fixture_map_path=Path(
            _str_config(probability_yaml, "fixture_map_path")
            or _str_config(settlement_yaml, "fixture_map_path")
            or str(DEFAULT_FIXTURE_MAP_PATH)
        ),
        scan_interval_sec=_float_config(probability_yaml, "scan_interval_sec", 5.0),
    )
    default_order_mode = _str_config(execution, "default_order_mode") or "maker"
    partial_basket_timeout_sec = _float_config(paper, "partial_basket_timeout_sec", 30.0)
    taker_slippage_cap_cents = _int_config(kill_switch, "max_unwind_slippage_cents", 5)
    settlement_config = SettlementConfig(
        enabled=_bool_config(settlement_yaml, "enabled", True),
        poll_sec=_float_config(soccer_feed, "in_play_poll_seconds", 60.0),
        fixture_map_path=Path(
            _str_config(settlement_yaml, "fixture_map_path") or str(DEFAULT_FIXTURE_MAP_PATH)
        ),
        league_id=_int_config(soccer_feed, "league_id", 1),
        season=_int_config(soccer_feed, "season", 2026),
    )

    return MainConfig(
        db_path=db_path,
        paper_fill_model=fill_model,
        tier1_max_tickers=tier1_max,
        tier1_hours_before_kickoff=tier1_hours,
        snapshot_flush_sec=snapshot_flush_sec,
        top_of_book_log_sec=top_of_book_log_sec,
        market_graph_refresh_sec=market_graph_refresh_sec,
        market_graph_overrides_path=overrides_path,
        strategies=strategy_config,
        probability=probability_config,
        default_order_mode=default_order_mode,
        partial_basket_timeout_sec=partial_basket_timeout_sec,
        taker_slippage_cap_cents=taker_slippage_cap_cents,
        settlement=settlement_config,
    )


def resolve_risk_config(yaml_config: dict[str, Any]) -> Any:
    from soccer_bot.risk.manager import RiskConfig

    risk = yaml_config.get("risk")
    return RiskConfig(
        starting_capital_usd=_float_config(risk, "starting_capital_usd", 2000.0),
        max_single_market_usd=_float_config(risk, "max_single_market_usd", 100.0),
        max_portfolio_deployed_usd=_float_config(risk, "max_portfolio_deployed_usd", 1600.0),
        max_cluster_usd=_float_config(risk, "max_cluster_usd", 300.0),
        max_long_dated_pct=_float_config(risk, "max_long_dated_pct", 0.40),
        long_dated_days=_int_config(risk, "long_dated_days", 7),
        daily_loss_halt_usd=_float_config(risk, "daily_loss_halt_usd", 100.0),
        drawdown_halt_pct=_float_config(risk, "drawdown_halt_pct", 0.15),
        kelly_fraction=_float_config(risk, "kelly_fraction", 0.25),
    )


async def _maybe_flatten_on_kill_switch(
    kill_switch: Any | None,
    broker: Any | None,
    *,
    state: dict[str, bool],
    alert_service: Any | None = None,
) -> None:
    if kill_switch is None or broker is None or state.get("flattened"):
        return
    if not kill_switch.is_triggered:
        return

    state["flattened"] = True
    from soccer_bot.risk.kill_switch import OpenPosition

    positions: list[OpenPosition] = []
    orders_by_ticker = getattr(broker, "_orders_by_ticker", {})
    position_map = getattr(broker, "_positions", {})
    for ticker, position in position_map.items():
        qty = getattr(position, "qty", 0)
        if qty == 0:
            continue
        side = "yes" if qty > 0 else "no"
        entry_prices = _entry_prices_for_broker(broker)
        entry_price = entry_prices.get(str(ticker), 50)
        positions.append(
            OpenPosition(
                ticker=str(ticker),
                side=side,
                qty=abs(int(qty)),
                entry_price_cents=entry_price,
            )
        )

    if not positions:
        return

    def _on_alert(message: str) -> None:
        if alert_service is not None:
            asyncio.create_task(
                alert_service.risk_limit_breach("kill_switch_flatten", message=message)
            )

    result = await kill_switch.flatten(positions, broker, on_alert=_on_alert)
    logger.warning("kill_switch_flatten action=%s unwound=%s held=%s", result.action, result.legs_unwound, result.legs_held)


async def discover_tier1_tickers(
    settings: Settings,
    config: MainConfig,
    *,
    rest_list_markets: Callable[[Settings], list[dict[str, Any]] | Awaitable[list[dict[str, Any]]]] = list_open_markets,
    now_provider: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> list[str]:
    markets: list[dict[str, Any]]
    try:
        maybe_markets = rest_list_markets(settings)
        markets = await maybe_markets if inspect.isawaitable(maybe_markets) else maybe_markets
    except Exception:
        logger.exception("Failed to list open markets from Kalshi REST.")
        return _fallback_tickers_from_env()

    soccer_markets = filter_soccer_markets(markets)
    tiers = tiered_subscription(
        soccer_markets,
        now=now_provider(),
        open_position_tickers=set(),
        tier1_max_tickers=config.tier1_max_tickers,
        tier1_hours_before_kickoff=config.tier1_hours_before_kickoff,
    )
    tier1 = [ticker for ticker in tiers["tier1"] if ticker]
    if tier1:
        return tier1
    return _fallback_tickers_from_env()


def _fallback_tickers_from_env() -> list[str]:
    raw = os.getenv("KALSHI_SUBSCRIBE_TICKERS", "")
    return [ticker.strip() for ticker in raw.split(",") if ticker.strip()]


async def run(
    *,
    config_path: str | Path | None = "config/default.yaml",
    settings: Settings | None = None,
    ws_client_factory: Callable[[Settings, OrderBookStore], Any] = KalshiWsClient,
    rest_list_markets: Callable[[Settings], list[dict[str, Any]] | Awaitable[list[dict[str, Any]]]] = list_open_markets,
    run_duration_sec: float | None = None,
    now_provider: Callable[[], datetime] = lambda: datetime.now(UTC),
    market_graph_holder: MarketGraphHolder | None = None,
    load_market_graph_fn: Callable[..., MarketGraph] = load_market_graph,
    market_graph_overrides_path: Path | None = None,
    kill_switch_path: Path | None = None,
) -> int:
    settings_obj = settings or Settings()
    yaml_config = load_optional_yaml_config(config_path)
    main_config = resolve_main_config(yaml_config)
    hibernate_config = resolve_hibernate_config(yaml_config)
    now = now_provider()
    hibernate_active = is_hibernate_active(hibernate_config, now=now)

    alert_service: Any | None = None
    try:
        from soccer_bot.alerts import AlertService

        alert_service = AlertService.from_dict(yaml_config.get("alerts"))
    except Exception:
        logger.info("AlertService unavailable; continuing without alerts.")

    kill_switch: Any | None = None
    try:
        from soccer_bot.risk.kill_switch import KillSwitch, KillSwitchConfig

        kill_switch_yaml = yaml_config.get("kill_switch")
        kill_switch = KillSwitch(
            KillSwitchConfig(
                flatten_on_trigger=_bool_config(kill_switch_yaml, "flatten_on_trigger", True),
                max_unwind_slippage_cents=_int_config(
                    kill_switch_yaml,
                    "max_unwind_slippage_cents",
                    main_config.taker_slippage_cap_cents,
                ),
                hold_if_slippage_exceeded=_bool_config(
                    kill_switch_yaml,
                    "hold_if_slippage_exceeded",
                    True,
                ),
            )
        )
    except Exception:
        logger.info("KillSwitch unavailable; continuing without kill switch.")

    trigger_path = kill_switch_path or DEFAULT_KILL_SWITCH_PATH
    if kill_switch is not None:
        trigger_reason = apply_kill_switch_trigger_file(kill_switch, trigger_path)
        if trigger_reason and alert_service is not None:
            await alert_service.kill_switch_triggered(trigger_reason, source="trigger_file")

    conn = await init_db(main_config.db_path)
    store = OrderBookStore()
    ws_client = ws_client_factory(settings_obj, store)

    from soccer_bot.risk.calendar import CapitalCalendar
    from soccer_bot.risk.manager import RiskManager

    capital_calendar = CapitalCalendar()
    risk_manager = RiskManager(
        resolve_risk_config(yaml_config),
        calendar=capital_calendar,
        kill_switch=kill_switch,
        now=now_provider,
    )

    live_broker: Any | None = None
    if settings_obj.trading_mode == "live":
        from soccer_bot.execution.live_broker import LiveBroker

        live_broker = LiveBroker(settings_obj)
        await live_broker.__aenter__()

    execution = _wire_execution_engine(
        settings_obj,
        main_config,
        store,
        conn=conn,
        live_broker=live_broker,
    )
    kill_switch_state = {"flattened": False}

    monitor_tickers: list[str]
    if hibernate_active:
        position_tickers = sorted(open_position_tickers(execution.broker)) if execution.broker else []
        monitor_tickers = position_tickers
        await _notify_hibernate_entered(
            alert_service,
            reason="enabled" if hibernate_config.enabled else f"auto_after:{hibernate_config.auto_after}",
        )
        logger.info(
            "Hibernate mode active; monitoring %d open position ticker(s).",
            len(monitor_tickers),
        )
    else:
        monitor_tickers = await discover_tier1_tickers(
            settings_obj,
            main_config,
            rest_list_markets=rest_list_markets,
            now_provider=now_provider,
        )
        if not monitor_tickers:
            logger.warning("No tier1 tickers discovered; continuing without subscriptions.")

    await ws_client.connect()
    if monitor_tickers:
        await ws_client.subscribe_orderbook(monitor_tickers)
        logger.info("Subscribed to %d ticker(s).", len(monitor_tickers))

    graph_holder = market_graph_holder or MarketGraphHolder()
    graph_overrides_path = market_graph_overrides_path or main_config.market_graph_overrides_path

    stop_event = asyncio.Event()
    recv_task = asyncio.create_task(
        _recv_loop(
            ws_client,
            stop_event,
            store=store,
            broker=execution.broker,
            tickers=monitor_tickers,
            alert_service=alert_service,
            kill_switch=kill_switch,
            kill_switch_path=trigger_path,
            kill_switch_state=kill_switch_state,
            on_kill_switch_triggered=(
                (lambda reason: alert_service.kill_switch_triggered(reason, source="trigger_file"))
                if alert_service is not None
                else None
            ),
        )
    )
    snapshot_task = asyncio.create_task(
        _snapshot_flush_loop(
            stop_event=stop_event,
            conn=conn,
            store=store,
            tickers=monitor_tickers,
            interval_sec=main_config.snapshot_flush_sec,
        )
    )
    log_task = asyncio.create_task(
        _top_of_book_log_loop(
            stop_event=stop_event,
            store=store,
            tickers=monitor_tickers,
            interval_sec=main_config.top_of_book_log_sec,
        )
    )
    market_graph_task: asyncio.Task[None] | None = None
    if not hibernate_active:
        market_graph_task = asyncio.create_task(
            _market_graph_refresh_loop(
                stop_event=stop_event,
                settings=settings_obj,
                holder=graph_holder,
                rest_list_markets=rest_list_markets,
                load_market_graph_fn=load_market_graph_fn,
                overrides_path=graph_overrides_path,
                interval_sec=main_config.market_graph_refresh_sec,
            )
        )
    arbitrage_task: asyncio.Task[None] | None = None
    if (
        not hibernate_active
        and main_config.strategies.arbitrage
        and not main_config.strategies.probability
    ):
        arbitrage_task = asyncio.create_task(
            _arbitrage_scan_loop(
                stop_event=stop_event,
                conn=conn,
                store=store,
                tickers=monitor_tickers,
                graph_holder=graph_holder,
                config=main_config,
                execution=execution,
                kill_switch=kill_switch,
            )
        )

    probability_task: asyncio.Task[None] | None = None
    if not hibernate_active and main_config.strategies.probability:
        probability_task = asyncio.create_task(
            _probability_scan_loop(
                stop_event=stop_event,
                conn=conn,
                store=store,
                tickers=monitor_tickers,
                config=main_config,
                execution=execution,
                settings=settings_obj,
                yaml_config=yaml_config,
                risk_manager=risk_manager,
                kill_switch=kill_switch,
            )
        )
        logger.info(
            "Probability scan loop enabled (statsbomb=%s, fixture_map=%s).",
            main_config.probability.statsbomb_path,
            main_config.probability.fixture_map_path,
        )

    settlement_task: asyncio.Task[None] | None = None
    settlement_state: SettlementState | None = None
    if (
        main_config.settlement.enabled
        and settings_obj.api_football_key
        and execution.broker is not None
    ):
        settlement_state = await _init_settlement_state(conn, calendar=capital_calendar)
        settlement_task = asyncio.create_task(
            _settlement_loop(
                stop_event=stop_event,
                conn=conn,
                settings=settings_obj,
                config=main_config,
                broker=execution.broker,
                state=settlement_state,
                rest_list_markets=rest_list_markets,
            )
        )
        logger.info(
            "Settlement loop enabled (poll_sec=%.1f, fixture_map=%s).",
            main_config.settlement.poll_sec,
            main_config.settlement.fixture_map_path,
        )
    elif main_config.settlement.enabled and not settings_obj.api_football_key:
        logger.warning(
            "Settlement enabled but API_FOOTBALL_KEY is missing; settlement loop not started."
        )

    try:
        if run_duration_sec is None:
            await asyncio.Event().wait()
        elif run_duration_sec > 0:
            await asyncio.sleep(run_duration_sec)
    except asyncio.CancelledError:
        logger.info("Received cancellation; shutting down.")
    finally:
        stop_event.set()
        tasks = [recv_task, snapshot_task, log_task]
        if market_graph_task is not None:
            tasks.append(market_graph_task)
        if arbitrage_task is not None:
            tasks.append(arbitrage_task)
        if probability_task is not None:
            tasks.append(probability_task)
        if settlement_task is not None:
            tasks.append(settlement_task)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await ws_client.close()
        if live_broker is not None:
            await live_broker.__aexit__(None, None, None)
        await conn.close()
    return 0


async def _market_graph_refresh_loop(
    *,
    stop_event: asyncio.Event,
    settings: Settings,
    holder: MarketGraphHolder,
    rest_list_markets: Callable[[Settings], list[dict[str, Any]] | Awaitable[list[dict[str, Any]]]],
    load_market_graph_fn: Callable[..., MarketGraph],
    overrides_path: Path,
    interval_sec: float,
) -> None:
    while not stop_event.is_set():
        await _refresh_market_graph(
            settings=settings,
            holder=holder,
            rest_list_markets=rest_list_markets,
            load_market_graph_fn=load_market_graph_fn,
            overrides_path=overrides_path,
        )
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=interval_sec)
        except asyncio.TimeoutError:
            continue


async def _refresh_market_graph(
    *,
    settings: Settings,
    holder: MarketGraphHolder,
    rest_list_markets: Callable[[Settings], list[dict[str, Any]] | Awaitable[list[dict[str, Any]]]],
    load_market_graph_fn: Callable[..., MarketGraph],
    overrides_path: Path,
) -> None:
    try:
        maybe_markets = rest_list_markets(settings)
        markets = await maybe_markets if inspect.isawaitable(maybe_markets) else maybe_markets
        soccer_markets = filter_soccer_markets(markets)
        holder.graph = load_market_graph_fn(soccer_markets, overrides_path=overrides_path)
        logger.info(
            "Market graph refreshed: %d partition sets, %d implication edges from %d soccer markets.",
            len(holder.graph.partition_sets),
            len(holder.graph.implication_edges),
            len(soccer_markets),
        )
    except _TRANSIENT_NETWORK_ERRORS as exc:
        logger.warning("Failed to refresh market graph (network): %s", exc)
    except Exception:
        logger.exception("Failed to refresh market graph.")


async def _recv_loop(
    ws_client: Any,
    stop_event: asyncio.Event,
    *,
    store: OrderBookStore,
    broker: Any | None = None,
    tickers: list[str] | None = None,
    alert_service: Any | None = None,
    kill_switch: Any | None = None,
    kill_switch_path: Path | None = None,
    kill_switch_state: dict[str, bool] | None = None,
    on_kill_switch_triggered: Callable[[str], Awaitable[Any] | Any] | None = None,
) -> None:
    flatten_state = kill_switch_state if kill_switch_state is not None else {}
    while not stop_event.is_set():
        if kill_switch is not None and kill_switch_path is not None:
            trigger_reason = apply_kill_switch_trigger_file(kill_switch, kill_switch_path)
            if trigger_reason and on_kill_switch_triggered is not None:
                maybe_awaitable = on_kill_switch_triggered(trigger_reason)
                if inspect.isawaitable(maybe_awaitable):
                    await maybe_awaitable
            await _maybe_flatten_on_kill_switch(
                kill_switch,
                broker,
                state=flatten_state,
                alert_service=alert_service,
            )

        try:
            await ws_client.recv_one(timeout=10.0)
            if alert_service is not None:
                alert_service.record_feed_success()
        except asyncio.TimeoutError:
            if alert_service is not None:
                await alert_service.check_feed_disconnect("kalshi-ws")
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("WebSocket receive loop error.")
            await asyncio.sleep(1.0)
            continue

        if broker is not None:
            sync_paper_broker_tickers(store, broker, tickers or [])


async def _snapshot_flush_loop(
    *,
    stop_event: asyncio.Event,
    conn: Any,
    store: OrderBookStore,
    tickers: list[str],
    interval_sec: float,
) -> None:
    while not stop_event.is_set():
        await _flush_snapshots(conn=conn, store=store, tickers=tickers)
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=interval_sec)
        except asyncio.TimeoutError:
            continue


async def _flush_snapshots(*, conn: Any, store: OrderBookStore, tickers: list[str]) -> None:
    rows: list[dict[str, Any]] = []
    received_at = datetime.now(UTC).isoformat()
    for ticker in tickers:
        try:
            book = store.get(ticker)
        except KeyError:
            continue
        rows.append(
            {
                "ticker": book.ticker,
                "seq": book.seq,
                "book_json": json.dumps(
                    {
                        "yes_bids": [
                            {"price_cents": level.price_cents, "size": level.size}
                            for level in book.yes_bids
                        ],
                        "no_bids": [
                            {"price_cents": level.price_cents, "size": level.size}
                            for level in book.no_bids
                        ],
                    }
                ),
                "received_at": received_at,
            }
        )
    if rows:
        await insert_market_snapshots(conn, rows)


async def _top_of_book_log_loop(
    *,
    stop_event: asyncio.Event,
    store: OrderBookStore,
    tickers: list[str],
    interval_sec: float,
) -> None:
    while not stop_event.is_set():
        await asyncio.sleep(interval_sec)
        for ticker in tickers:
            try:
                book = store.get(ticker)
            except KeyError:
                continue
            yes_bid = book.yes_bids[0].price_cents if book.yes_bids else None
            no_bid = book.no_bids[0].price_cents if book.no_bids else None
            logger.info(
                "top_of_book ticker=%s yes_bid=%s no_bid=%s yes_ask=%s no_ask=%s seq=%s",
                ticker,
                yes_bid,
                no_bid,
                book.yes_ask,
                book.no_ask,
                book.seq,
            )


def _wire_execution_engine(
    settings: Settings,
    config: MainConfig,
    store: OrderBookStore,
    *,
    conn: Any | None = None,
    live_broker: Any | None = None,
) -> ExecutionComponents:
    try:
        from soccer_bot.execution.basket import BasketExecutor
        from soccer_bot.execution.engine import ExecutionEngine
        from soccer_bot.execution.paper_broker import PaperBroker
    except Exception:
        logger.info("Execution modules unavailable in this branch; skipping execution wiring.")
        return ExecutionComponents()

    candidates = {
        "settings": settings,
        "store": store,
        "fill_model": config.paper_fill_model,
    }
    try:
        broker = _construct_from_signature(PaperBroker, candidates)
        engine = _construct_from_signature(
            ExecutionEngine,
            {
                **candidates,
                "broker": broker,
                "paper_broker": broker,
                "conn": conn,
                "live_broker": live_broker,
            },
        )
        basket_executor = BasketExecutor(
            engine,
            broker,
            partial_timeout_sec=config.partial_basket_timeout_sec,
            slippage_cap_cents=config.taker_slippage_cap_cents,
        )
        logger.info("ExecutionEngine and PaperBroker initialized for paper trading.")
        return ExecutionComponents(
            engine=engine,
            broker=broker,
            basket_executor=basket_executor,
        )
    except Exception:
        logger.exception("Failed to initialize execution components; running without execution.")
        return ExecutionComponents()


def _collect_books(
    store: OrderBookStore,
    tickers: list[str],
    graph: MarketGraph | None,
) -> dict[str, Any]:
    from soccer_bot.types import OrderBook

    candidate_tickers = set(tickers)
    if graph is not None:
        for partition in graph.partition_sets:
            candidate_tickers.update(partition.tickers)
        for edge in graph.implication_edges:
            candidate_tickers.add(edge.narrow_ticker)
            candidate_tickers.add(edge.broad_ticker)

    books: dict[str, OrderBook] = {}
    for ticker in candidate_tickers:
        try:
            books[ticker] = store.get(ticker)
        except KeyError:
            continue
    return books


def sync_paper_broker_from_book(broker: Any, book: Any) -> None:
    yes_size_at_price = book.no_bids[0].size if book.no_bids else 0
    no_size_at_price = book.yes_bids[0].size if book.yes_bids else 0
    broker.on_book_update(
        book.ticker,
        yes_ask=book.yes_ask,
        no_ask=book.no_ask,
        yes_size_at_price=yes_size_at_price,
        no_size_at_price=no_size_at_price,
    )


def sync_paper_broker_tickers(
    store: OrderBookStore,
    broker: Any,
    tickers: list[str],
) -> None:
    for ticker in tickers:
        try:
            book = store.get(ticker)
        except KeyError:
            continue
        sync_paper_broker_from_book(broker, book)


async def _probability_scan_loop(
    *,
    stop_event: asyncio.Event,
    conn: Any,
    store: OrderBookStore,
    tickers: list[str],
    config: MainConfig,
    execution: ExecutionComponents,
    settings: Settings | None = None,
    yaml_config: dict[str, Any] | None = None,
    risk_manager: Any | None = None,
    kill_switch: Any | None = None,
) -> None:
    from soccer_bot.adapters.soccer_feed import ApiFootballClient
    from soccer_bot.strategies.probability.orchestrator import (
        ProbabilityRuntimeConfig,
        probability_scan_loop,
    )

    risk_config = resolve_risk_config(yaml_config or {})
    runtime = ProbabilityRuntimeConfig(
        statsbomb_path=config.probability.statsbomb_path,
        fixture_map_path=config.probability.fixture_map_path,
        scan_interval_sec=config.probability.scan_interval_sec,
        risk=risk_config,
    )
    soccer_client: ApiFootballClient | None = None
    if settings is not None and settings.api_football_key:
        soccer_client = ApiFootballClient(
            api_key=settings.api_football_key,
            league_id=config.settlement.league_id,
            season=config.settlement.season,
            fixture_map_path=config.probability.fixture_map_path,
        )
    await probability_scan_loop(
        stop_event=stop_event,
        conn=conn,
        store=store,
        tickers=tickers,
        config=runtime,
        execution_engine=execution.engine,
        broker=execution.broker,
        risk_manager=risk_manager,
        kill_switch=kill_switch,
        soccer_client=soccer_client,
    )


async def _arbitrage_scan_loop(
    *,
    stop_event: asyncio.Event,
    conn: Any,
    store: OrderBookStore,
    tickers: list[str],
    graph_holder: MarketGraphHolder,
    config: MainConfig,
    execution: ExecutionComponents,
    kill_switch: Any | None = None,
) -> None:
    from soccer_bot.strategies.arbitrage.detector import (
        compute_basket_fill_ratio,
        detect_arb_opportunities,
        log_arb_decision,
        log_basket_fill_metric,
        opportunities_to_basket_legs,
    )
    from soccer_bot.strategies.arbitrage.ranker import rank_opportunities

    aggregate_filled_legs = 0
    aggregate_total_legs = 0

    while not stop_event.is_set():
        if kill_switch is not None and kill_switch.is_triggered:
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=config.top_of_book_log_sec)
            except asyncio.TimeoutError:
                continue
            continue

        graph = graph_holder.graph
        if graph is None:
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=config.top_of_book_log_sec)
            except asyncio.TimeoutError:
                continue
            continue

        books = _collect_books(store, tickers, graph)
        if not books:
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=config.top_of_book_log_sec)
            except asyncio.TimeoutError:
                continue
            continue

        opportunities = detect_arb_opportunities(
            books,
            graph,
            mode=config.default_order_mode,
            buffer_cents=1,
        )
        ranked = rank_opportunities(opportunities)

        for opportunity in ranked:
            await log_arb_decision(conn, opportunity, action="detected")
            logger.info(
                "arb_detected kind=%s source=%s edge=%s roic=%.4f max_qty=%s",
                opportunity.kind,
                opportunity.source_id,
                opportunity.edge_cents,
                opportunity.return_on_capital,
                opportunity.max_qty,
            )

        if (
            ranked
            and execution.basket_executor is not None
            and execution.engine is not None
        ):
            if execution.broker is not None:
                sync_paper_broker_tickers(store, execution.broker, list(books.keys()))
            top = ranked[0]
            legs = opportunities_to_basket_legs(top)
            result = await execution.basket_executor.execute(legs)
            filled_legs, total_legs, fill_ratio = compute_basket_fill_ratio(result)
            aggregate_filled_legs += filled_legs
            aggregate_total_legs += total_legs
            aggregate_fill_ratio = (
                aggregate_filled_legs / aggregate_total_legs
                if aggregate_total_legs
                else 0.0
            )
            await log_arb_decision(
                conn,
                top,
                action=f"executed:{result.status}",
            )
            await log_basket_fill_metric(
                conn,
                result,
                source_id=top.source_id,
                aggregate_fill_ratio=aggregate_fill_ratio,
            )
            logger.info(
                "arb_executed source=%s status=%s basket_id=%s",
                top.source_id,
                result.status,
                result.basket_id,
            )
            logger.info(
                "basket_fill_ratio basket_id=%s filled_legs=%d total_legs=%d fill_ratio=%.4f aggregate_fill_ratio=%.4f",
                result.basket_id,
                filled_legs,
                total_legs,
                fill_ratio,
                aggregate_fill_ratio,
            )

        try:
            await asyncio.wait_for(stop_event.wait(), timeout=config.top_of_book_log_sec)
        except asyncio.TimeoutError:
            continue


async def _init_settlement_state(conn: Any, *, calendar: Any | None = None) -> SettlementState:
    from soccer_bot.risk.calendar import CapitalCalendar
    from soccer_bot.settlement.reconciler import SettlementReconciler

    calendar_obj = calendar if calendar is not None else CapitalCalendar()
    reconciler = SettlementReconciler(calendar=calendar_obj)
    settled_tickers = await _load_settled_tickers(conn)
    return SettlementState(
        settled_tickers=settled_tickers,
        calendar=calendar_obj,
        reconciler=reconciler,
    )


async def _load_settled_tickers(conn: Any) -> set[str]:
    cursor = await conn.execute("SELECT ticker FROM resolutions")
    rows = await cursor.fetchall()
    return {str(row[0]) for row in rows}


def _broker_has_open_positions(broker: Any) -> bool:
    positions = getattr(broker, "_positions", {})
    return any(getattr(position, "qty", 0) != 0 for position in positions.values())


def _entry_prices_for_broker(broker: Any) -> dict[str, int]:
    prices: dict[str, int] = {}
    orders_by_ticker = getattr(broker, "_orders_by_ticker", {})
    positions = getattr(broker, "_positions", {})
    for ticker, position in positions.items():
        qty = getattr(position, "qty", 0)
        if qty == 0:
            continue
        side = "yes" if qty > 0 else "no"
        orders = [
            order
            for order in orders_by_ticker.get(ticker, [])
            if getattr(order, "status", "") == "filled" and getattr(order, "side", "") == side
        ]
        if not orders:
            continue
        total_qty = sum(getattr(order, "qty", 0) for order in orders)
        if total_qty <= 0:
            continue
        weighted = sum(
            getattr(order, "price_cents", 0) * getattr(order, "qty", 0) for order in orders
        )
        prices[ticker] = weighted // total_qty
    return prices


def _ensure_capital_locked(
    calendar: Any,
    tracked_pos: Any,
    entry_price_cents: int,
) -> None:
    if calendar.is_locked(tracked_pos.ticker):
        return
    until = tracked_pos.resolution_time
    if until is None:
        until = datetime.now(UTC) + timedelta(hours=2)
    calendar.lock_capital(tracked_pos.ticker, entry_price_cents * tracked_pos.qty, until=until)


async def _run_settlement_cycle(
    *,
    conn: Any,
    broker: Any,
    settings: Settings,
    config: MainConfig,
    state: SettlementState,
    rest_list_markets: Callable[[Settings], list[dict[str, Any]] | Awaitable[list[dict[str, Any]]]],
    fetch_live_results: Callable[[list[int]], Awaitable[list[Any]]],
    fixture_map: dict[Any, Any] | None = None,
) -> int:
    from soccer_bot.adapters.soccer_feed import load_fixture_map
    from soccer_bot.settlement.reconciler import persist_resolution
    from soccer_bot.settlement.tracker import track_positions_from_broker

    mapping = fixture_map if fixture_map is not None else load_fixture_map(config.settlement.fixture_map_path)

    if not _broker_has_open_positions(broker):
        return 0

    maybe_markets = rest_list_markets(settings)
    markets = await maybe_markets if inspect.isawaitable(maybe_markets) else maybe_markets
    soccer_markets = filter_soccer_markets(markets)

    tracked = track_positions_from_broker(broker, soccer_markets, mapping)
    open_tracked = [pos for pos in tracked if pos.ticker not in state.settled_tickers]
    if not open_tracked:
        return 0

    fixture_ids = sorted(
        {pos.fixture_id for pos in open_tracked if pos.fixture_id is not None}
    )
    if not fixture_ids:
        return 0

    live_results = await fetch_live_results(fixture_ids)
    entry_prices = _entry_prices_for_broker(broker)
    settled_count = 0

    for result in live_results:
        status = str(getattr(result, "status", "")).upper()
        if status not in FINISHED_MATCH_STATUSES:
            continue

        home_goals = getattr(result, "home_goals", None)
        away_goals = getattr(result, "away_goals", None)
        fixture_id = getattr(result, "fixture_id", None)
        if home_goals is None or away_goals is None or fixture_id is None:
            continue

        positions_for_fixture = [
            pos
            for pos in open_tracked
            if pos.fixture_id == fixture_id
            and pos.contract_type == "match_1x2"
            and pos.ticker in entry_prices
        ]
        if not positions_for_fixture:
            continue

        for pos in positions_for_fixture:
            _ensure_capital_locked(state.calendar, pos, entry_prices[pos.ticker])

        fixture_results = {int(fixture_id): (int(home_goals), int(away_goals))}
        results = state.reconciler.reconcile_all(
            positions_for_fixture,
            fixture_results,
            entry_prices,
        )
        for resolution in results:
            await persist_resolution(
                conn,
                resolution.ticker,
                resolution.outcome,
                resolution.settled_at.isoformat(),
            )
            state.settled_tickers.add(resolution.ticker)
            settled_count += 1
            logger.info(
                "settlement_settled ticker=%s outcome=%s pnl_cents=%d",
                resolution.ticker,
                resolution.outcome,
                resolution.pnl_cents,
            )

    return settled_count


async def _settlement_loop(
    *,
    stop_event: asyncio.Event,
    conn: Any,
    settings: Settings,
    config: MainConfig,
    broker: Any,
    state: SettlementState,
    rest_list_markets: Callable[[Settings], list[dict[str, Any]] | Awaitable[list[dict[str, Any]]]],
) -> None:
    from soccer_bot.adapters.soccer_feed import ApiFootballClient

    client = ApiFootballClient(
        api_key=settings.api_football_key or "",
        league_id=config.settlement.league_id,
        season=config.settlement.season,
        in_play_poll_seconds=int(config.settlement.poll_sec),
        fixture_map_path=config.settlement.fixture_map_path,
    )

    async def _fetch(fixture_ids: list[int]) -> list[Any]:
        return await client.fetch_live_results(fixture_ids)

    while not stop_event.is_set():
        try:
            settled = await _run_settlement_cycle(
                conn=conn,
                broker=broker,
                settings=settings,
                config=config,
                state=state,
                rest_list_markets=rest_list_markets,
                fetch_live_results=_fetch,
            )
            if settled:
                logger.info("Settlement cycle settled %d position(s).", settled)
        except _TRANSIENT_NETWORK_ERRORS as exc:
            logger.warning("Settlement cycle skipped (network): %s", exc)
        except Exception:
            logger.exception("Settlement cycle failed.")

        try:
            await asyncio.wait_for(stop_event.wait(), timeout=config.settlement.poll_sec)
        except asyncio.TimeoutError:
            continue


def _construct_from_signature(cls: type[Any], values: dict[str, Any]) -> Any:
    signature = inspect.signature(cls)
    kwargs: dict[str, Any] = {}
    for name, parameter in signature.parameters.items():
        if name in {"self", "args", "kwargs"}:
            continue
        if parameter.kind in {
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
            inspect.Parameter.KEYWORD_ONLY,
        } and name in values and values[name] is not None:
            kwargs[name] = values[name]
    return cls(**kwargs)


def _bool_config(source: Any, key: str, default: bool) -> bool:
    if not isinstance(source, dict):
        return default
    value = source.get(key)
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _int_config(source: Any, key: str, default: int) -> int:
    if not isinstance(source, dict):
        return default
    value = source.get(key)
    if value is None:
        return default
    return int(value)


def _str_config(source: Any, key: str) -> str | None:
    if not isinstance(source, dict):
        return None
    value = source.get(key)
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _float_config(source: Any, key: str, default: float) -> float:
    if not isinstance(source, dict):
        return default
    value = source.get(key)
    if value is None:
        return default
    return float(value)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Soccer bot main loop")
    parser.add_argument("--config", default="config/default.yaml", help="Path to YAML config file")
    return parser.parse_args(argv)


def cli(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    args = parse_args(argv)
    try:
        return asyncio.run(run(config_path=args.config))
    except KeyboardInterrupt:
        logger.info("Interrupted by user.")
        return 0


if __name__ == "__main__":
    raise SystemExit(cli())
