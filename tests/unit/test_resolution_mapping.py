from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from soccer_bot.execution.paper_broker import PaperBroker
from soccer_bot.settlement.tracker import (
    RESOLUTION_SOURCE,
    build_tracked_position,
    infer_cluster_id,
    infer_resolution_time,
    map_ticker_to_fixture,
    track_positions_from_broker,
)


def test_match_1x2_cluster_id_from_event_ticker() -> None:
    market = {
        "ticker": "KXMATCH-USA-ENG-H",
        "event_ticker": "KXMATCH-USA-ENG",
        "title": "USA win",
    }
    assert infer_cluster_id(market) == "KXMATCH-USA-ENG"


def test_fixture_map_links_ticker_to_fixture_id() -> None:
    fixture_map = {
        12345: {
            "home": "KXMATCH-USA-ENG-H",
            "draw": "KXMATCH-USA-ENG-D",
            "away": "KXMATCH-USA-ENG-A",
        }
    }
    assert map_ticker_to_fixture("KXMATCH-USA-ENG-H", fixture_map) == 12345
    assert map_ticker_to_fixture("KXMATCH-USA-ENG-D", fixture_map) == 12345
    assert map_ticker_to_fixture("KXGROUP-A-WINNER", fixture_map) is None


def test_group_winner_cluster_id_from_group() -> None:
    market = {
        "ticker": "KXGROUP-A-WINNER",
        "event_ticker": "KXGROUPA",
        "title": "Group A Winner",
    }
    assert infer_cluster_id(market) == "KXGROUPA"


def test_resolution_source_is_api_football_for_soccer_contracts() -> None:
    kickoff = datetime(2026, 6, 22, 18, 0, 0)
    market = {
        "ticker": "KXMATCH-USA-ENG-H",
        "event_ticker": "KXMATCH-USA-ENG",
        "title": "USA win",
        "kickoff_at": kickoff.isoformat(),
    }
    tracked = build_tracked_position(
        ticker="KXMATCH-USA-ENG-H",
        side="yes",
        qty=5,
        market_metadata=market,
        fixture_map={},
    )
    assert tracked.resolution_source == RESOLUTION_SOURCE
    assert tracked.resolution_source == "api-football"


def test_match_1x2_resolution_time_is_kickoff_plus_buffer() -> None:
    kickoff = datetime(2026, 6, 22, 18, 0, 0)
    resolution_time = infer_resolution_time(kickoff, "match_1x2")
    assert resolution_time == kickoff + timedelta(hours=2)


def test_build_tracked_position_populates_all_fields() -> None:
    kickoff = datetime(2026, 6, 22, 18, 0, 0)
    market = {
        "ticker": "KXMATCH-USA-ENG-H",
        "event_ticker": "KXMATCH-USA-ENG",
        "title": "USA win",
        "kickoff_at": kickoff.isoformat(),
    }
    fixture_map = {12345: {"home": "KXMATCH-USA-ENG-H"}}

    tracked = build_tracked_position(
        ticker="KXMATCH-USA-ENG-H",
        side="yes",
        qty=10,
        market_metadata=market,
        fixture_map=fixture_map,
    )

    assert tracked.ticker == "KXMATCH-USA-ENG-H"
    assert tracked.side == "yes"
    assert tracked.qty == 10
    assert tracked.cluster_id == "KXMATCH-USA-ENG"
    assert tracked.fixture_id == 12345
    assert tracked.contract_type == "match_1x2"
    assert tracked.resolution_time == kickoff + timedelta(hours=2)


@pytest.mark.asyncio
async def test_track_positions_from_broker() -> None:
    broker = PaperBroker(fill_model="touch_cross")
    market = {
        "ticker": "KXMATCH-USA-ENG-H",
        "event_ticker": "KXMATCH-USA-ENG",
        "title": "USA win",
        "kickoff_at": "2026-06-22T18:00:00",
    }
    broker.on_book_update("KXMATCH-USA-ENG-H", yes_ask=50)
    await broker.place_limit("KXMATCH-USA-ENG-H", side="yes", price_cents=50, qty=7)

    tracked = track_positions_from_broker(
        broker,
        markets=[market],
        fixture_map={999: {"home": "KXMATCH-USA-ENG-H"}},
    )

    assert len(tracked) == 1
    assert tracked[0].ticker == "KXMATCH-USA-ENG-H"
    assert tracked[0].side == "yes"
    assert tracked[0].qty == 7
    assert tracked[0].fixture_id == 999
    assert tracked[0].resolution_source == "api-football"
