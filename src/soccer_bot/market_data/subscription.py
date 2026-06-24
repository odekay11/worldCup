from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

SOCCER_EVENT_PREFIXES = ("KXWC26", "KXWC", "KXMATCH", "KXWCMATCH", "KXWCGAME", "KXGROUP", "KXWCGRP")

_STAGE_HINTS = (
    "advance",
    "advances",
    "reach",
    "qualify",
    "qualifies",
    "round of 16",
    "quarterfinal",
    "semifinal",
    "semi-final",
    "final",
)


def filter_soccer_markets(markets: list[dict[str, Any]]) -> list[dict[str, Any]]:
    filtered: list[dict[str, Any]] = []
    for market in markets:
        status = str(market.get("status", "")).strip().lower()
        event_ticker = str(market.get("event_ticker", "")).strip().upper()
        if status != "open":
            continue
        if not event_ticker.startswith(SOCCER_EVENT_PREFIXES):
            continue
        filtered.append(market)
    return filtered


def infer_contract_type(market: dict[str, Any]) -> str:
    event_ticker = str(market.get("event_ticker", "")).upper()
    ticker = str(market.get("ticker", "")).upper()
    title = str(market.get("title", "")).lower()

    if "both teams to score" in title or "both teams score" in title or "btts" in title or "BTTS" in ticker:
        return "btts"

    if (
        "total goals" in title
        or ("over" in title and "goal" in title)
        or ("under" in title and "goal" in title)
        or "TOTALGOALS" in ticker
        or "-OVER-" in ticker
        or "-UNDER-" in ticker
    ):
        return "total_goals"

    if event_ticker.startswith(("KXGROUP", "KXWCGRP")):
        return "group_winner"

    if any(hint in title for hint in _STAGE_HINTS):
        return "advance_stage"

    if event_ticker.startswith(("KXWC26", "KXWC")) and (
        "champion" in title or "winner" in title or "outright" in title or "WINNER" in ticker or "CHAMP" in ticker
    ):
        return "tournament_winner"

    if event_ticker.startswith("KXWCGAME"):
        return "match_1x2"

    if _is_1x2_ticker(ticker) or ("draw" in title and "win" in title):
        return "match_1x2"

    return "unknown"


def tiered_subscription(
    markets: list[dict[str, Any]],
    *,
    now: datetime,
    open_position_tickers: set[str],
    tier1_max_tickers: int = 50,
    tier1_hours_before_kickoff: int = 24,
) -> dict[str, list[str]]:
    filtered = filter_soccer_markets(markets)
    kickoff_window = timedelta(hours=tier1_hours_before_kickoff)
    open_positions = {ticker.upper() for ticker in open_position_tickers}

    tier1_position: list[str] = []
    tier1_window_candidates: list[tuple[datetime, str]] = []
    same_day_candidates: list[str] = []
    tier3_candidates: list[str] = []

    for market in filtered:
        ticker = str(market.get("ticker", "")).strip()
        if not ticker:
            continue
        ticker_upper = ticker.upper()
        kickoff = _parse_market_time(market)
        if ticker_upper in open_positions:
            tier1_position.append(ticker)
            continue

        if kickoff is None:
            tier3_candidates.append(ticker)
            continue

        if _is_within_window(now=now, kickoff=kickoff, window=kickoff_window):
            tier1_window_candidates.append((kickoff, ticker))
            continue

        if _is_same_day(now=now, kickoff=kickoff):
            same_day_candidates.append(ticker)
        else:
            tier3_candidates.append(ticker)

    tier1_limit = max(tier1_max_tickers, len(tier1_position))
    tier1: list[str] = list(dict.fromkeys(tier1_position))
    used = {ticker.upper() for ticker in tier1}

    for kickoff, ticker in sorted(tier1_window_candidates, key=lambda item: item[0]):
        ticker_upper = ticker.upper()
        if ticker_upper in used:
            continue
        if len(tier1) >= tier1_limit:
            if _is_same_day(now=now, kickoff=kickoff):
                same_day_candidates.append(ticker)
            else:
                tier3_candidates.append(ticker)
            continue
        tier1.append(ticker)
        used.add(ticker_upper)

    tier2 = [ticker for ticker in same_day_candidates if ticker.upper() not in used]
    used.update(ticker.upper() for ticker in tier2)
    tier3 = [ticker for ticker in tier3_candidates if ticker.upper() not in used]

    return {"tier1": tier1, "tier2": tier2, "tier3": tier3}


def _is_1x2_ticker(ticker: str) -> bool:
    for sep in ("-", "_"):
        if ticker.endswith(f"{sep}H") or ticker.endswith(f"{sep}D") or ticker.endswith(f"{sep}A"):
            return True
    return False


def _parse_market_time(market: dict[str, Any]) -> datetime | None:
    for key in ("kickoff_at", "close_time"):
        raw = market.get(key)
        if not raw:
            continue
        try:
            value = str(raw).replace("Z", "+00:00")
            return datetime.fromisoformat(value)
        except ValueError:
            continue
    return None


def _is_same_day(*, now: datetime, kickoff: datetime) -> bool:
    kickoff_cmp, now_cmp = _align_timezones(kickoff=kickoff, now=now)
    return kickoff_cmp.date() == now_cmp.date()


def _is_within_window(*, now: datetime, kickoff: datetime, window: timedelta) -> bool:
    kickoff_cmp, now_cmp = _align_timezones(kickoff=kickoff, now=now)
    delta = kickoff_cmp - now_cmp
    return timedelta(0) <= delta <= window


def _align_timezones(*, kickoff: datetime, now: datetime) -> tuple[datetime, datetime]:
    if kickoff.tzinfo is None and now.tzinfo is not None:
        return kickoff.replace(tzinfo=now.tzinfo), now
    if kickoff.tzinfo is not None and now.tzinfo is None:
        return kickoff, now.replace(tzinfo=kickoff.tzinfo)
    return kickoff, now
