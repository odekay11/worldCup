from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from soccer_bot.adapters.soccer_feed import ApiFootballClient, load_fixture_bindings, load_fixture_map
from soccer_bot.execution.engine import ExecutionEngine
from soccer_bot.execution.paper_broker import PaperBroker
from soccer_bot.market_data.orderbook import OrderBookStore
from soccer_bot.persistence.db import init_db
from soccer_bot.risk.manager import RiskConfig, RiskManager
from soccer_bot.strategies.probability.orchestrator import (
    ProbabilityRuntimeConfig,
    build_probability_components,
    load_form_adjustments_from_client,
    run_probability_scan_once,
)
from soccer_bot.strategies.probability.recorder import FairValueRecorder
from soccer_bot.types import OrderBook, PriceLevel

FIXED_NOW = datetime(2026, 6, 23, 15, 0, 0, tzinfo=UTC)
STATSBOMB_FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "statsbomb_sample.json"

TICKERS = [
    "KXMATCH-USA-ENG-H",
    "KXMATCH-USA-ENG-D",
    "KXMATCH-USA-ENG-A",
]


def _extended_fixture_map_yaml() -> str:
    return """
1234567:
  home_team: England
  away_team: USA
  tickers:
    - KXMATCH-USA-ENG-H
    - KXMATCH-USA-ENG-D
    - KXMATCH-USA-ENG-A
""".strip()


def _legacy_fixture_map_yaml() -> str:
    return """
1234567:
  - KXMATCH-USA-ENG-H
  - KXMATCH-USA-ENG-D
  - KXMATCH-USA-ENG-A
""".strip()


def test_load_fixture_map_reads_extended_schema(tmp_path: Path) -> None:
    path = tmp_path / "fixture_map.yaml"
    path.write_text(_extended_fixture_map_yaml(), encoding="utf-8")
    mapping = load_fixture_map(path)
    assert mapping[1234567] == TICKERS


def test_load_fixture_bindings_reads_extended_schema(tmp_path: Path) -> None:
    path = tmp_path / "fixture_map.yaml"
    path.write_text(_extended_fixture_map_yaml(), encoding="utf-8")
    bindings = load_fixture_bindings(path)
    binding = bindings[1234567]
    assert binding.home_team == "England"
    assert binding.away_team == "USA"
    assert binding.tickers == tuple(TICKERS)


def test_load_fixture_bindings_skips_legacy_list_only(tmp_path: Path) -> None:
    path = tmp_path / "fixture_map.yaml"
    path.write_text(_legacy_fixture_map_yaml(), encoding="utf-8")
    assert load_fixture_bindings(path) == {}


def _book_with_yes_ask(ticker: str, yes_ask_cents: int) -> OrderBook:
    no_bid = 100 - yes_ask_cents
    return OrderBook(
        ticker=ticker,
        yes_bids=[PriceLevel(5, 100)],
        no_bids=[PriceLevel(no_bid, 100)],
        seq=1,
    )


@pytest.mark.asyncio
async def test_probability_scan_records_fair_values(tmp_path: Path) -> None:
    fixture_map_path = tmp_path / "fixture_map.yaml"
    fixture_map_path.write_text(_extended_fixture_map_yaml(), encoding="utf-8")
    conn = await init_db(tmp_path / "prob.db")
    store = OrderBookStore()
    for ticker in TICKERS:
        store.apply_snapshot(
            {
                "ticker": ticker,
                "yes": [[5, 100]],
                "no": [[90, 100]],
                "seq": 1,
            }
        )

    runtime = ProbabilityRuntimeConfig(
        statsbomb_path=STATSBOMB_FIXTURE,
        fixture_map_path=fixture_map_path,
        scan_interval_sec=1.0,
        risk=RiskConfig(),
    )
    components = build_probability_components(
        conn,
        runtime,
        now_provider=lambda: FIXED_NOW,
    )
    assert components.model is not None

    await run_probability_scan_once(
        conn=conn,
        store=store,
        tickers=TICKERS,
        components=components,
        recorder=FairValueRecorder(conn, now_provider=lambda: FIXED_NOW),
        risk_manager=RiskManager(runtime.risk),
        engine=None,
        broker=None,
        now_provider=lambda: FIXED_NOW,
    )

    cursor = await conn.execute("SELECT COUNT(*) FROM fair_values")
    count = (await cursor.fetchone())[0]
    await conn.close()
    assert count == 3


@pytest.mark.asyncio
async def test_probability_scan_skips_unbound_ticker(tmp_path: Path) -> None:
    fixture_map_path = tmp_path / "fixture_map.yaml"
    fixture_map_path.write_text(_extended_fixture_map_yaml(), encoding="utf-8")
    conn = await init_db(tmp_path / "prob.db")
    store = OrderBookStore()

    runtime = ProbabilityRuntimeConfig(
        statsbomb_path=STATSBOMB_FIXTURE,
        fixture_map_path=fixture_map_path,
        scan_interval_sec=1.0,
        risk=RiskConfig(),
    )
    components = build_probability_components(
        conn,
        runtime,
        now_provider=lambda: FIXED_NOW,
    )

    await run_probability_scan_once(
        conn=conn,
        store=store,
        tickers=["KXMATCH-UNKNOWN-H"],
        components=components,
        recorder=FairValueRecorder(conn, now_provider=lambda: FIXED_NOW),
        risk_manager=RiskManager(runtime.risk),
        engine=None,
        broker=None,
        now_provider=lambda: FIXED_NOW,
    )

    cursor = await conn.execute(
        "SELECT action, reason_json FROM decisions WHERE strategy = 'probability'"
    )
    rows = await cursor.fetchall()
    await conn.close()
    assert len(rows) == 1
    assert rows[0][0] == "skip:no_binding"
    assert json.loads(rows[0][1])["ticker"] == "KXMATCH-UNKNOWN-H"


@pytest.mark.asyncio
async def test_probability_scan_skips_when_no_edge(tmp_path: Path) -> None:
    fixture_map_path = tmp_path / "fixture_map.yaml"
    fixture_map_path.write_text(_extended_fixture_map_yaml(), encoding="utf-8")
    conn = await init_db(tmp_path / "prob.db")
    store = OrderBookStore()
    for ticker in TICKERS:
        store.apply_snapshot(
            {
                "ticker": ticker,
                "yes": [[95, 100]],
                "no": [[4, 100]],
                "seq": 1,
            }
        )

    runtime = ProbabilityRuntimeConfig(
        statsbomb_path=STATSBOMB_FIXTURE,
        fixture_map_path=fixture_map_path,
        scan_interval_sec=1.0,
        risk=RiskConfig(),
    )
    components = build_probability_components(
        conn,
        runtime,
        now_provider=lambda: FIXED_NOW,
    )
    recorder = FairValueRecorder(conn, now_provider=lambda: FIXED_NOW)

    await run_probability_scan_once(
        conn=conn,
        store=store,
        tickers=TICKERS,
        components=components,
        recorder=recorder,
        risk_manager=RiskManager(runtime.risk),
        engine=None,
        broker=None,
        now_provider=lambda: FIXED_NOW,
    )

    cursor = await conn.execute(
        "SELECT action FROM decisions WHERE strategy = 'probability' AND action = 'skip:no_edge'"
    )
    rows = await cursor.fetchall()
    await conn.close()
    assert len(rows) >= 1


@pytest.mark.asyncio
async def test_probability_scan_places_paper_order_on_positive_edge(tmp_path: Path) -> None:
    fixture_map_path = tmp_path / "fixture_map.yaml"
    fixture_map_path.write_text(_extended_fixture_map_yaml(), encoding="utf-8")
    conn = await init_db(tmp_path / "prob.db")
    store = OrderBookStore()
    home_ticker = "KXMATCH-USA-ENG-H"
    store.apply_snapshot(
        {
            "ticker": home_ticker,
            "yes": [[5, 100]],
            "no": [[90, 100]],
            "seq": 1,
        }
    )

    runtime = ProbabilityRuntimeConfig(
        statsbomb_path=STATSBOMB_FIXTURE,
        fixture_map_path=fixture_map_path,
        scan_interval_sec=1.0,
        risk=RiskConfig(),
    )
    components = build_probability_components(
        conn,
        runtime,
        now_provider=lambda: FIXED_NOW,
    )
    recorder = FairValueRecorder(conn, now_provider=lambda: FIXED_NOW)
    broker = PaperBroker(fill_model="touch_cross")
    from soccer_bot.config import Settings

    settings = Settings.model_construct(
        kalshi_api_key_id="test",
        kalshi_private_key_path="test.pem",
        kalshi_env="demo",
        trading_mode="paper",
    )
    engine = ExecutionEngine(settings, broker)

    await run_probability_scan_once(
        conn=conn,
        store=store,
        tickers=[home_ticker],
        components=components,
        recorder=recorder,
        risk_manager=RiskManager(runtime.risk),
        engine=engine,
        broker=broker,
        now_provider=lambda: FIXED_NOW,
    )

    cursor = await conn.execute(
        "SELECT action FROM decisions WHERE strategy = 'probability' AND action = 'executed'"
    )
    executed = await cursor.fetchall()
    orders = broker._orders_by_ticker.get(home_ticker, [])
    await conn.close()

    assert len(executed) == 1
    assert len(orders) == 1
    assert orders[0].side == "yes"
    assert orders[0].qty > 0


@pytest.mark.asyncio
async def test_probability_scan_skips_when_kill_switch_triggered(tmp_path: Path) -> None:
    from soccer_bot.risk.kill_switch import KillSwitch, KillSwitchConfig

    fixture_map_path = tmp_path / "fixture_map.yaml"
    fixture_map_path.write_text(_extended_fixture_map_yaml(), encoding="utf-8")
    conn = await init_db(tmp_path / "prob.db")
    store = OrderBookStore()
    home_ticker = "KXMATCH-USA-ENG-H"
    store.apply_snapshot(
        {
            "ticker": home_ticker,
            "yes": [[5, 100]],
            "no": [[90, 100]],
            "seq": 1,
        }
    )
    runtime = ProbabilityRuntimeConfig(
        statsbomb_path=STATSBOMB_FIXTURE,
        fixture_map_path=fixture_map_path,
        risk=RiskConfig(),
    )
    components = build_probability_components(conn, runtime, now_provider=lambda: FIXED_NOW)
    kill_switch = KillSwitch(KillSwitchConfig())
    kill_switch.trigger("test")

    await run_probability_scan_once(
        conn=conn,
        store=store,
        tickers=[home_ticker],
        components=components,
        recorder=FairValueRecorder(conn, now_provider=lambda: FIXED_NOW),
        risk_manager=RiskManager(runtime.risk),
        engine=None,
        broker=None,
        kill_switch=kill_switch,
        now_provider=lambda: FIXED_NOW,
    )

    cursor = await conn.execute("SELECT COUNT(*) FROM fair_values")
    count = (await cursor.fetchone())[0]
    await conn.close()
    assert count == 0


@pytest.mark.asyncio
async def test_probability_scan_skips_existing_exposure(tmp_path: Path) -> None:
    fixture_map_path = tmp_path / "fixture_map.yaml"
    fixture_map_path.write_text(_extended_fixture_map_yaml(), encoding="utf-8")
    conn = await init_db(tmp_path / "prob.db")
    store = OrderBookStore()
    home_ticker = "KXMATCH-USA-ENG-H"
    store.apply_snapshot(
        {
            "ticker": home_ticker,
            "yes": [[5, 100]],
            "no": [[90, 100]],
            "seq": 1,
        }
    )
    runtime = ProbabilityRuntimeConfig(
        statsbomb_path=STATSBOMB_FIXTURE,
        fixture_map_path=fixture_map_path,
        risk=RiskConfig(),
    )
    components = build_probability_components(conn, runtime, now_provider=lambda: FIXED_NOW)
    broker = PaperBroker(fill_model="touch_cross")
    broker.position(home_ticker).qty = 5

    await run_probability_scan_once(
        conn=conn,
        store=store,
        tickers=[home_ticker],
        components=components,
        recorder=FairValueRecorder(conn, now_provider=lambda: FIXED_NOW),
        risk_manager=RiskManager(runtime.risk),
        engine=None,
        broker=broker,
        now_provider=lambda: FIXED_NOW,
    )

    cursor = await conn.execute(
        "SELECT action FROM decisions WHERE strategy = 'probability' AND action = 'skip:existing_exposure'"
    )
    rows = await cursor.fetchall()
    await conn.close()
    assert len(rows) == 1


@pytest.mark.asyncio
async def test_probability_scan_skips_missing_book(tmp_path: Path) -> None:
    fixture_map_path = tmp_path / "fixture_map.yaml"
    fixture_map_path.write_text(_extended_fixture_map_yaml(), encoding="utf-8")
    conn = await init_db(tmp_path / "prob.db")
    store = OrderBookStore()

    runtime = ProbabilityRuntimeConfig(
        statsbomb_path=STATSBOMB_FIXTURE,
        fixture_map_path=fixture_map_path,
        scan_interval_sec=1.0,
        risk=RiskConfig(),
    )
    components = build_probability_components(
        conn,
        runtime,
        now_provider=lambda: FIXED_NOW,
    )

    await run_probability_scan_once(
        conn=conn,
        store=store,
        tickers=TICKERS,
        components=components,
        recorder=FairValueRecorder(conn, now_provider=lambda: FIXED_NOW),
        risk_manager=RiskManager(runtime.risk),
        engine=None,
        broker=None,
        now_provider=lambda: FIXED_NOW,
    )

    cursor = await conn.execute(
        "SELECT action FROM decisions WHERE strategy = 'probability' AND action = 'skip:missing_book'"
    )
    rows = await cursor.fetchall()
    await conn.close()
    assert len(rows) == 3


@pytest.mark.asyncio
async def test_build_probability_components_applies_form_adjustments(tmp_path: Path) -> None:
    fixture_map_path = tmp_path / "fixture_map.yaml"
    fixture_map_path.write_text(_extended_fixture_map_yaml(), encoding="utf-8")
    conn = await init_db(tmp_path / "prob.db")

    baseline = build_probability_components(
        conn,
        ProbabilityRuntimeConfig(
            statsbomb_path=STATSBOMB_FIXTURE,
            fixture_map_path=fixture_map_path,
        ),
        now_provider=lambda: FIXED_NOW,
    )
    adjusted = build_probability_components(
        conn,
        ProbabilityRuntimeConfig(
            statsbomb_path=STATSBOMB_FIXTURE,
            fixture_map_path=fixture_map_path,
        ),
        now_provider=lambda: FIXED_NOW,
        form_adjustments={"England": 40.0, "USA": -20.0},
    )
    await conn.close()

    assert baseline.model is not None
    assert adjusted.model is not None
    baseline_pred = baseline.model.predict(1234567)
    adjusted_pred = adjusted.model.predict(1234567)
    assert adjusted_pred["probs"]["home"] > baseline_pred["probs"]["home"]
    assert adjusted_pred["probs"]["away"] < baseline_pred["probs"]["away"]


@pytest.mark.asyncio
async def test_load_form_adjustments_from_client_parses_standings() -> None:
    standings_payload = {
        "response": [
            {
                "standings": [
                    [
                        {"team": {"name": "England"}, "points": 6, "all": {"played": 2}},
                        {"team": {"name": "USA"}, "points": 1, "all": {"played": 2}},
                    ]
                ]
            }
        ]
    }
    client = ApiFootballClient(api_key="test", league_id=1, season=2026)
    with patch.object(client, "fetch_standings", new=AsyncMock(return_value=standings_payload)):
        adjustments = await load_form_adjustments_from_client(client)

    assert adjustments["England"] > adjustments["USA"]


@pytest.mark.asyncio
async def test_load_form_adjustments_returns_empty_without_api_key() -> None:
    client = ApiFootballClient(api_key="", league_id=1, season=2026)
    adjustments = await load_form_adjustments_from_client(client)
    assert adjustments == {}
