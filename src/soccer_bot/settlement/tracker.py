from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from soccer_bot.market_data.subscription import infer_contract_type

RESOLUTION_SOURCE = "api-football"
MATCH_RESOLUTION_BUFFER = timedelta(hours=2)

_MATCH_CONTRACT_TYPES = frozenset({"match_1x2", "btts", "total_goals"})


@dataclass
class TrackedPosition:
    ticker: str
    side: str
    qty: int
    resolution_source: str
    resolution_time: datetime | None
    cluster_id: str
    fixture_id: int | None
    contract_type: str


def infer_cluster_id(market: dict[str, Any]) -> str:
    return str(market.get("event_ticker", "")).strip()


def infer_resolution_time(
    fixture_kickoff: datetime | None,
    contract_type: str,
) -> datetime | None:
    if fixture_kickoff is None:
        return None
    if contract_type in _MATCH_CONTRACT_TYPES:
        return fixture_kickoff + MATCH_RESOLUTION_BUFFER
    return None


def map_ticker_to_fixture(ticker: str, fixture_map: dict[Any, Any]) -> int | None:
    normalized_ticker = ticker.strip().upper()
    for raw_fixture_id, tickers in fixture_map.items():
        fixture_id = int(raw_fixture_id)
        if isinstance(tickers, dict):
            for value in tickers.values():
                if str(value).strip().upper() == normalized_ticker:
                    return fixture_id
            continue
        if isinstance(tickers, (list, tuple, set)):
            for value in tickers:
                if str(value).strip().upper() == normalized_ticker:
                    return fixture_id
            continue
        if str(tickers).strip().upper() == normalized_ticker:
            return fixture_id
    return None


def _parse_kickoff(market_metadata: dict[str, Any]) -> datetime | None:
    for key in ("kickoff_at", "close_time"):
        raw = market_metadata.get(key)
        if not raw:
            continue
        try:
            value = str(raw).replace("Z", "+00:00")
            return datetime.fromisoformat(value)
        except ValueError:
            continue
    return None


def build_tracked_position(
    ticker: str,
    side: str,
    qty: int,
    market_metadata: dict[str, Any],
    fixture_map: dict[Any, Any],
) -> TrackedPosition:
    contract_type = infer_contract_type(market_metadata)
    kickoff = _parse_kickoff(market_metadata)
    return TrackedPosition(
        ticker=ticker,
        side=side,
        qty=qty,
        resolution_source=RESOLUTION_SOURCE,
        resolution_time=infer_resolution_time(kickoff, contract_type),
        cluster_id=infer_cluster_id(market_metadata),
        fixture_id=map_ticker_to_fixture(ticker, fixture_map),
        contract_type=contract_type,
    )


def _iter_open_broker_positions(broker: Any) -> list[tuple[str, int]]:
    positions: list[tuple[str, int]] = []
    raw_positions = getattr(broker, "_positions", {})
    for ticker, position in raw_positions.items():
        qty = getattr(position, "qty", 0)
        if qty != 0:
            positions.append((ticker, qty))
    return positions


def track_positions_from_broker(
    broker: Any,
    markets: list[dict[str, Any]],
    fixture_map: dict[Any, Any],
) -> list[TrackedPosition]:
    market_by_ticker = {
        str(market.get("ticker", "")).strip(): market
        for market in markets
        if market.get("ticker")
    }
    tracked: list[TrackedPosition] = []
    for ticker, net_qty in _iter_open_broker_positions(broker):
        market_metadata = market_by_ticker.get(ticker, {"ticker": ticker})
        if net_qty > 0:
            side = "yes"
            qty = net_qty
        else:
            side = "no"
            qty = abs(net_qty)
        tracked.append(
            build_tracked_position(
                ticker=ticker,
                side=side,
                qty=qty,
                market_metadata=market_metadata,
                fixture_map=fixture_map,
            )
        )
    return tracked
