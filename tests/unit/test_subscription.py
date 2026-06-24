from __future__ import annotations

from datetime import datetime

from soccer_bot.market_data.subscription import (
    filter_soccer_markets,
    infer_contract_type,
    tiered_subscription,
)


def test_filter_soccer_open_markets() -> None:
    markets = [
        {"ticker": "KXMATCH-USA-ENG-26", "event_ticker": "KXWC26", "status": "open"},
        {"ticker": "KXNBA-FINALS", "event_ticker": "KXNBA", "status": "open"},
    ]
    result = filter_soccer_markets(markets)
    assert [m["ticker"] for m in result] == ["KXMATCH-USA-ENG-26"]


def test_filter_soccer_includes_kxwcgame_markets() -> None:
    markets = [
        {
            "ticker": "KXWCGAME-26JUN23PANCRO-CRO",
            "event_ticker": "KXWCGAME-26JUN23PANCRO",
            "status": "open",
        },
        {"ticker": "KXNBA-FINALS", "event_ticker": "KXNBA", "status": "open"},
    ]
    result = filter_soccer_markets(markets)
    assert [m["ticker"] for m in result] == ["KXWCGAME-26JUN23PANCRO-CRO"]


def test_infer_contract_type_match_1x2_and_group_winner() -> None:
    match_market = {
        "ticker": "KXMATCH-USA-ENG-H",
        "event_ticker": "KXMATCH-USA-ENG",
        "title": "USA win / Draw / England win",
    }
    group_market = {
        "ticker": "KXGROUP-A-WINNER",
        "event_ticker": "KXGROUPA",
        "title": "Group A Winner",
    }

    assert infer_contract_type(match_market) == "match_1x2"
    assert infer_contract_type(group_market) == "group_winner"


def test_infer_contract_type_kxwcgame_match() -> None:
    market = {
        "ticker": "KXWCGAME-26JUN23PANCRO-CRO",
        "event_ticker": "KXWCGAME-26JUN23PANCRO",
        "title": "Croatia to win",
    }
    assert infer_contract_type(market) == "match_1x2"


def test_tiered_subscription_assigns_tiers() -> None:
    now = datetime(2026, 6, 22, 10, 0, 0)
    markets = [
        {
            "ticker": "KXMATCH-SOON",
            "event_ticker": "KXMATCH",
            "status": "open",
            "kickoff_at": "2026-06-22T12:00:00",
        },
        {
            "ticker": "KXMATCH-LATER-TODAY",
            "event_ticker": "KXMATCH",
            "status": "open",
            "kickoff_at": "2026-06-22T23:00:00",
        },
        {
            "ticker": "KXWC26-WINNER",
            "event_ticker": "KXWC26",
            "status": "open",
            "kickoff_at": "2026-06-24T12:00:00",
        },
        {
            "ticker": "KXMATCH-NO-TIME",
            "event_ticker": "KXMATCH",
            "status": "open",
        },
    ]

    tiers = tiered_subscription(markets, now=now, open_position_tickers=set(), tier1_hours_before_kickoff=6)

    assert tiers["tier1"] == ["KXMATCH-SOON"]
    assert tiers["tier2"] == ["KXMATCH-LATER-TODAY"]
    assert tiers["tier3"] == ["KXWC26-WINNER", "KXMATCH-NO-TIME"]


def test_tier1_cap_keeps_open_positions() -> None:
    now = datetime(2026, 6, 22, 8, 0, 0)
    markets = [
        {
            "ticker": "KXMATCH-POSITION",
            "event_ticker": "KXMATCH",
            "status": "open",
            "kickoff_at": "2026-06-24T08:00:00",
        },
        {
            "ticker": "KXMATCH-EARLY",
            "event_ticker": "KXMATCH",
            "status": "open",
            "kickoff_at": "2026-06-22T09:00:00",
        },
        {
            "ticker": "KXMATCH-LATE",
            "event_ticker": "KXMATCH",
            "status": "open",
            "kickoff_at": "2026-06-22T10:00:00",
        },
    ]

    tiers = tiered_subscription(
        markets,
        now=now,
        open_position_tickers={"KXMATCH-POSITION"},
        tier1_max_tickers=2,
        tier1_hours_before_kickoff=6,
    )

    assert tiers["tier1"] == ["KXMATCH-POSITION", "KXMATCH-EARLY"]
    assert tiers["tier2"] == ["KXMATCH-LATE"]
