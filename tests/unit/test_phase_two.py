"""Phase 2 exit criteria: end-to-end paper position resolves against injected result."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from soccer_bot.execution.paper_broker import PaperBroker
from soccer_bot.risk.calendar import CapitalCalendar
from soccer_bot.settlement.reconciler import SettlementReconciler
from soccer_bot.settlement.tracker import track_positions_from_broker


@pytest.mark.asyncio
async def test_phase2_tracker_to_reconciler_end_to_end() -> None:
    broker = PaperBroker(fill_model="touch_cross")
    ticker = "KXMATCH-USA-ENG-H"
    fixture_id = 1234567
    market = {
        "ticker": ticker,
        "event_ticker": "KXMATCH-USA-ENG",
        "title": "USA win",
        "kickoff_at": "2026-06-15T18:00:00+00:00",
    }
    fixture_map = {
        fixture_id: [
            "KXMATCH-USA-ENG-H",
            "KXMATCH-USA-ENG-D",
            "KXMATCH-USA-ENG-A",
        ]
    }

    broker.on_book_update(ticker, yes_ask=44)
    await broker.place_limit(ticker, side="yes", price_cents=45, qty=10)

    tracked = track_positions_from_broker(
        broker,
        markets=[market],
        fixture_map=fixture_map,
    )
    assert len(tracked) == 1
    assert tracked[0].fixture_id == fixture_id
    assert tracked[0].resolution_source == "api-football"

    calendar = CapitalCalendar()
    calendar.lock_capital(
        ticker,
        45 * 10,
        until=datetime.now(UTC) + timedelta(hours=2),
    )

    reconciler = SettlementReconciler(calendar=calendar)
    results = reconciler.reconcile_all(
        tracked,
        fixture_results={fixture_id: (2, 1)},
        entry_prices={ticker: 45},
    )

    assert len(results) == 1
    assert results[0].pnl_cents == 550
    assert results[0].outcome == "H"
    assert calendar.deployed_capital() == 0
