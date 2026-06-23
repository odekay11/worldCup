from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from soccer_bot.execution.paper_broker import PaperBroker
from soccer_bot.risk.calendar import CapitalCalendar
from soccer_bot.settlement.reconciler import (
    SettlementReconciler,
    persist_resolution,
    resolve_match_1x2,
    settlement_pnl_cents,
)
from soccer_bot.settlement.tracker import TrackedPosition, track_positions_from_broker


def test_resolve_match_1x2_home_win() -> None:
    assert resolve_match_1x2(2, 1, "KXMATCH-USA-ENG-H") == "H"


def test_resolve_match_1x2_draw() -> None:
    assert resolve_match_1x2(1, 1, "KXMATCH-USA-ENG-D") == "D"


def test_resolve_match_1x2_away_win() -> None:
    assert resolve_match_1x2(0, 2, "KXMATCH-USA-ENG-A") == "A"


def test_settlement_pnl_yes_win() -> None:
    assert settlement_pnl_cents("yes", 45, 10, won=True) == 550


def test_settlement_pnl_yes_loss() -> None:
    assert settlement_pnl_cents("yes", 45, 10, won=False) == -450


def test_settlement_pnl_no_win() -> None:
    assert settlement_pnl_cents("no", 45, 10, won=True) == 550


def test_settlement_pnl_no_loss() -> None:
    assert settlement_pnl_cents("no", 45, 10, won=False) == -450


def test_capital_calendar_lock_and_release() -> None:
    calendar = CapitalCalendar()
    until = datetime.now(UTC) + timedelta(hours=2)
    calendar.lock_capital("TICK-A", 450, until=until)

    assert calendar.is_locked("TICK-A")
    assert calendar.deployed_capital() == 450
    assert calendar.release_capital("TICK-A") == 450
    assert not calendar.is_locked("TICK-A")
    assert calendar.deployed_capital() == 0


@pytest.mark.asyncio
async def test_paper_position_resolves_against_injected_result() -> None:
    broker = PaperBroker(fill_model="touch_cross")
    ticker = "KXMATCH-USA-ENG-H"
    entry_price = 45
    qty = 10
    fixture_id = 1001

    broker.on_book_update(ticker, yes_ask=44)
    order = await broker.place_limit(ticker, side="yes", price_cents=entry_price, qty=qty)
    assert order.status == "filled"
    assert broker.position(ticker).qty == qty

    calendar = CapitalCalendar()
    calendar.lock_capital(
        ticker,
        entry_price * qty,
        until=datetime.now(UTC) + timedelta(hours=2),
    )

    reconciler = SettlementReconciler(calendar=calendar)
    tracked = TrackedPosition(
        ticker=ticker,
        side="yes",
        qty=qty,
        resolution_source="api-football",
        resolution_time=None,
        cluster_id="KXMATCH-USA-ENG",
        fixture_id=fixture_id,
        contract_type="match_1x2",
    )
    result = reconciler.reconcile_position(
        tracked,
        match_result=(2, 1),
        entry_price_cents=entry_price,
    )

    assert result.outcome == "H"
    assert result.pnl_cents == 550
    assert not calendar.is_locked(ticker)
    assert calendar.deployed_capital() == 0


def test_reconcile_all_multiple_positions() -> None:
    calendar = CapitalCalendar()
    reconciler = SettlementReconciler(calendar=calendar)
    until = datetime.now(UTC) + timedelta(hours=1)

    positions = [
        TrackedPosition(
            ticker="MATCH-H",
            side="yes",
            qty=5,
            resolution_source="api-football",
            resolution_time=None,
            cluster_id="MATCH",
            fixture_id=1,
            contract_type="match_1x2",
        ),
        TrackedPosition(
            ticker="MATCH-D",
            side="no",
            qty=3,
            resolution_source="api-football",
            resolution_time=None,
            cluster_id="MATCH",
            fixture_id=1,
            contract_type="match_1x2",
        ),
    ]
    calendar.lock_capital("MATCH-H", 225, until=until)
    calendar.lock_capital("MATCH-D", 135, until=until)

    results = reconciler.reconcile_all(
        positions,
        fixture_results={1: (2, 1)},
        entry_prices={"MATCH-H": 45, "MATCH-D": 45},
    )

    assert len(results) == 2
    by_ticker = {r.ticker: r for r in results}
    assert by_ticker["MATCH-H"].pnl_cents == 275
    assert by_ticker["MATCH-D"].pnl_cents == 165
    assert calendar.deployed_capital() == 0


@pytest.mark.asyncio
async def test_persist_resolution_writes_row(tmp_path) -> None:
    from soccer_bot.persistence.db import init_db

    db_path = tmp_path / "settlement.db"
    conn = await init_db(db_path)
    settled_at = datetime.now(UTC).isoformat()

    await persist_resolution(
        conn,
        ticker="KXMATCH-USA-ENG-H",
        outcome="H",
        settled_at=settled_at,
    )

    cursor = await conn.execute(
        "SELECT ticker, outcome, settled_at FROM resolutions WHERE ticker = ?",
        ("KXMATCH-USA-ENG-H",),
    )
    row = await cursor.fetchone()
    await conn.close()

    assert row == ("KXMATCH-USA-ENG-H", "H", settled_at)
