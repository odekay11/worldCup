from __future__ import annotations

import re
from collections import defaultdict
from typing import Any

from soccer_bot.market_data.subscription import infer_contract_type
from soccer_bot.market_graph.models import ImplicationEdge, MarketGraph, PartitionSet

_PARTITION_TYPES = {"match_1x2", "group_winner", "tournament_winner"}
_ADVANCE_STAGE_TYPE = "advance_stage"
_STAGE_ALIASES: tuple[tuple[str, int], ...] = (
    ("round of 32", 1),
    ("round of 16", 2),
    ("quarterfinal", 3),
    ("quarter-final", 3),
    ("semifinal", 4),
    ("semi-final", 4),
    ("final", 5),
)
_ADVANCE_PATTERN = re.compile(
    r"^(?P<subject>.+?)\s+(?:to\s+)?(?:reach|reaches|advance|advances|qualify|qualifies)\s+(?:to\s+)?(?P<stage>.+)$"
)


def build_market_graph(markets: list[dict[str, Any]]) -> MarketGraph:
    grouped_tickers: dict[tuple[str, str], list[str]] = defaultdict(list)
    implication_edges: list[ImplicationEdge] = []
    seen_edges: set[tuple[str, str]] = set()

    advancement_entries: dict[tuple[str, str], list[tuple[int, str]]] = defaultdict(list)

    for market in markets:
        ticker = str(market.get("ticker", "")).strip()
        event_ticker = str(market.get("event_ticker", "")).strip()
        if not ticker or not event_ticker:
            continue

        contract_type = infer_contract_type(market)

        if contract_type in _PARTITION_TYPES:
            key = (event_ticker, contract_type)
            if ticker not in grouped_tickers[key]:
                grouped_tickers[key].append(ticker)

        if contract_type == _ADVANCE_STAGE_TYPE:
            parsed = _parse_advancement_market(market)
            if parsed is not None:
                subject_key, stage_depth = parsed
                advancement_entries[(event_ticker, subject_key)].append((stage_depth, ticker))

    partition_sets = _build_partition_sets(grouped_tickers)
    implication_edges.extend(_build_advancement_edges(advancement_entries, seen_edges))

    return MarketGraph(partition_sets=partition_sets, implication_edges=implication_edges)


def _build_partition_sets(grouped_tickers: dict[tuple[str, str], list[str]]) -> list[PartitionSet]:
    partition_sets: list[PartitionSet] = []
    for event_ticker, contract_type in sorted(grouped_tickers):
        tickers = grouped_tickers[(event_ticker, contract_type)]
        if contract_type == "match_1x2" and len(tickers) != 3:
            continue
        partition_sets.append(
            PartitionSet(
                id=f"{event_ticker}:{contract_type}",
                contract_type=contract_type,
                tickers=tickers,
            )
        )
    return partition_sets


def _build_advancement_edges(
    advancement_entries: dict[tuple[str, str], list[tuple[int, str]]],
    seen_edges: set[tuple[str, str]],
) -> list[ImplicationEdge]:
    edges: list[ImplicationEdge] = []
    for key in sorted(advancement_entries):
        entries = advancement_entries[key]
        for narrow_depth, narrow_ticker in entries:
            for broad_depth, broad_ticker in entries:
                if narrow_ticker == broad_ticker:
                    continue
                if narrow_depth <= broad_depth:
                    continue
                edge_key = (narrow_ticker, broad_ticker)
                if edge_key in seen_edges:
                    continue
                seen_edges.add(edge_key)
                edges.append(
                    ImplicationEdge(
                        narrow_ticker=narrow_ticker,
                        broad_ticker=broad_ticker,
                        conditional=False,
                    )
                )
    return edges


def _parse_advancement_market(market: dict[str, Any]) -> tuple[str, int] | None:
    title = str(market.get("title", "")).strip().lower()
    if not title:
        return None

    title = re.sub(r"[?!.,]+", "", title)
    match = _ADVANCE_PATTERN.match(title)
    if not match:
        return None

    subject = _normalize_subject(match.group("subject"))
    stage_depth = _stage_depth(match.group("stage"))
    if not subject or stage_depth is None:
        return None
    return subject, stage_depth


def _normalize_subject(value: str) -> str:
    cleaned = re.sub(r"\s+", " ", value.strip().lower())
    return cleaned


def _stage_depth(stage_text: str) -> int | None:
    normalized_stage = stage_text.strip().lower()
    for alias, depth in _STAGE_ALIASES:
        if alias in normalized_stage:
            return depth
    return None
