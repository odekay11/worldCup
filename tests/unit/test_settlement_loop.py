from __future__ import annotations

from datetime import UTC, datetime

import pytest

from soccer_bot.adapters.soccer_feed import SoccerLiveResult
from soccer_bot.config import Settings
from soccer_bot.execution.paper_broker import PaperBroker
from soccer_bot.main import MainConfig, SettlementState, _init_settlement_state, _run_settlement_cycle
from soccer_bot.persistence.db import init_db
from soccer_bot.risk.calendar import CapitalCalendar
from soccer_bot.settlement.reconciler import SettlementReconciler


@pytest.mark.asyncio
async def test_run_settlement_cycle_settles_finished_fixture(tmp_path) -> None:
    db_path = tmp_path / "bot.db"
    conn = await init_db(db_path)
    broker = PaperBroker(fill_model="touch_cross")
    ticker = "KXMATCH-USA-ENG-H"
    fixture_id = 1234567

    broker.on_book_update(ticker, yes_ask=44)
    await broker.place_limit(ticker, side="yes", price_cents=45, qty=10)

    calendar = CapitalCalendar()
    state = SettlementState(
        settled_tickers=set(),
        calendar=calendar,
        reconciler=SettlementReconciler(calendar=calendar),
    )
    config = MainConfig()
    settings = Settings.model_construct(
        kalshi_api_key_id="key",
        kalshi_private_key_path="key.pem",
        api_football_key="football-key",
    )

    async def _mock_rest(_settings: Settings) -> list[dict[str, object]]:
        return [
            {
                "ticker": ticker,
                "event_ticker": "KXMATCH-USA-ENG",
                "status": "open",
                "title": "USA win",
                "kickoff_at": "2026-06-15T18:00:00+00:00",
            }
        ]

    async def _mock_live(fixture_ids: list[int]) -> list[SoccerLiveResult]:
        assert fixture_ids == [fixture_id]
        return [
            SoccerLiveResult(
                fixture_id=fixture_id,
                status="FT",
                home_goals=2,
                away_goals=1,
            )
        ]

    fixture_map = {
        fixture_id: [
            "KXMATCH-USA-ENG-H",
            "KXMATCH-USA-ENG-D",
            "KXMATCH-USA-ENG-A",
        ]
    }

    settled = await _run_settlement_cycle(
        conn=conn,
        broker=broker,
        settings=settings,
        config=config,
        state=state,
        rest_list_markets=_mock_rest,
        fetch_live_results=_mock_live,
        fixture_map=fixture_map,
    )

    cursor = await conn.execute(
        "SELECT ticker, outcome FROM resolutions WHERE ticker = ?",
        (ticker,),
    )
    row = await cursor.fetchone()
    await conn.close()

    assert settled == 1
    assert row == (ticker, "H")
    assert ticker in state.settled_tickers


@pytest.mark.asyncio
async def test_init_settlement_state_loads_existing_resolutions(tmp_path) -> None:
    from soccer_bot.settlement.reconciler import persist_resolution

    db_path = tmp_path / "bot.db"
    conn = await init_db(db_path)
    await persist_resolution(
        conn,
        ticker="KXMATCH-OLD",
        outcome="D",
        settled_at=datetime.now(UTC).isoformat(),
    )

    state = await _init_settlement_state(conn)
    await conn.close()

    assert "KXMATCH-OLD" in state.settled_tickers


@pytest.mark.asyncio
async def test_run_settlement_cycle_skips_api_when_no_open_positions(tmp_path) -> None:
    conn = await init_db(tmp_path / "bot.db")
    broker = PaperBroker(fill_model="touch_cross")
    calendar = CapitalCalendar()
    state = SettlementState(
        settled_tickers=set(),
        calendar=calendar,
        reconciler=SettlementReconciler(calendar=calendar),
    )
    config = MainConfig()
    settings = Settings.model_construct(
        kalshi_api_key_id="key",
        kalshi_private_key_path="key.pem",
    )
    called = False

    async def _mock_rest(_settings: Settings) -> list[dict[str, object]]:
        nonlocal called
        called = True
        return []

    settled = await _run_settlement_cycle(
        conn=conn,
        broker=broker,
        settings=settings,
        config=config,
        state=state,
        rest_list_markets=_mock_rest,
        fetch_live_results=_mock_live_unused,
    )
    await conn.close()

    assert settled == 0
    assert called is False


async def _mock_live_unused(_fixture_ids: list[int]) -> list[SoccerLiveResult]:
    raise AssertionError("fetch_live_results should not be called")
