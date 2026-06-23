from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

import aiosqlite

from soccer_bot.constraint_engine.complementary import (
    ComplementaryOpportunity,
    detect_complementary_arb,
)
from soccer_bot.constraint_engine.implication import (
    ImplicationViolation,
    detect_implication_violation,
)
from soccer_bot.constraint_engine.partition import (
    PartitionBasket,
    scan_partition_sets,
)
from soccer_bot.market_graph.models import ImplicationEdge, MarketGraph
from soccer_bot.persistence.writers import insert_decision
from soccer_bot.types import ArbLeg, ArbOpportunity, OrderBook


def opportunity_from_complementary(
    raw: ComplementaryOpportunity,
    _book: OrderBook,
) -> ArbOpportunity:
    return ArbOpportunity(
        kind="complementary",
        source_id=raw.ticker,
        edge_cents=raw.edge_cents,
        capital_locked_cents=raw.yes_ask + raw.no_ask,
        max_qty=raw.max_qty,
        legs=(
            ArbLeg(ticker=raw.ticker, side="yes", price_cents=raw.yes_ask),
            ArbLeg(ticker=raw.ticker, side="no", price_cents=raw.no_ask),
        ),
    )


def opportunity_from_partition(
    basket: PartitionBasket,
    books: Mapping[str, OrderBook],
) -> ArbOpportunity:
    if basket.kind == "underround":
        legs = tuple(
            ArbLeg(ticker=ticker, side="yes", price_cents=price)
            for ticker, price in zip(basket.tickers, basket.prices_cents, strict=True)
        )
        capital_locked_cents = sum(basket.prices_cents)
        kind = "partition_underround"
    else:
        legs = tuple(
            ArbLeg(ticker=ticker, side="no", price_cents=100 - price)
            for ticker, price in zip(basket.tickers, basket.prices_cents, strict=True)
        )
        capital_locked_cents = sum(100 - price for price in basket.prices_cents)
        kind = "partition_overround"

    return ArbOpportunity(
        kind=kind,
        source_id=basket.partition_id,
        edge_cents=basket.edge_cents,
        capital_locked_cents=capital_locked_cents,
        max_qty=basket.max_qty,
        legs=legs,
    )


def _implication_max_qty(
    violation: ImplicationViolation,
    books: Mapping[str, OrderBook],
) -> int | None:
    narrow_book = books.get(violation.narrow_ticker)
    broad_book = books.get(violation.broad_ticker)
    if narrow_book is None or broad_book is None:
        return None
    if not narrow_book.yes_bids or not broad_book.no_bids:
        return None
    return min(narrow_book.yes_bids[0].size, broad_book.no_bids[0].size)


def opportunity_from_implication(
    violation: ImplicationViolation,
    books: Mapping[str, OrderBook],
) -> ArbOpportunity:
    narrow_book = books[violation.narrow_ticker]
    narrow_yes_bid = narrow_book.yes_bids[0].price_cents
    max_qty = _implication_max_qty(violation, books)
    if max_qty is None:
        raise ValueError("implication opportunity requires depth on both legs")

    return ArbOpportunity(
        kind="implication",
        source_id=f"{violation.narrow_ticker}|{violation.broad_ticker}",
        edge_cents=violation.edge_cents,
        capital_locked_cents=violation.broad_yes_ask + (100 - narrow_yes_bid),
        max_qty=max_qty,
        legs=(
            ArbLeg(
                ticker=violation.broad_ticker,
                side="yes",
                price_cents=violation.broad_yes_ask,
            ),
            ArbLeg(
                ticker=violation.narrow_ticker,
                side="no",
                price_cents=100 - narrow_yes_bid,
            ),
        ),
    )


def detect_arb_opportunities(
    books: Mapping[str, OrderBook],
    graph: MarketGraph,
    *,
    mode: str = "maker",
    buffer_cents: int = 1,
) -> list[ArbOpportunity]:
    opportunities: list[ArbOpportunity] = []

    for book in books.values():
        complementary = detect_complementary_arb(
            book, mode=mode, buffer_cents=buffer_cents
        )
        if complementary is not None:
            opportunities.append(opportunity_from_complementary(complementary, book))

    for basket in scan_partition_sets(
        graph.partition_sets,
        books,
        mode=mode,
        buffer_cents=buffer_cents,
    ):
        opportunities.append(opportunity_from_partition(basket, books))

    for edge in graph.implication_edges:
        violation = detect_implication_violation(
            edge,
            dict(books),
            mode=mode,
            buffer_cents=buffer_cents,
        )
        if violation is None:
            continue
        max_qty = _implication_max_qty(violation, books)
        if max_qty is None or max_qty <= 0:
            continue
        opportunities.append(opportunity_from_implication(violation, books))

    return opportunities


def opportunity_to_reason(opportunity: ArbOpportunity) -> dict[str, Any]:
    return {
        "kind": opportunity.kind,
        "source_id": opportunity.source_id,
        "edge_cents": opportunity.edge_cents,
        "capital_locked_cents": opportunity.capital_locked_cents,
        "return_on_capital": opportunity.return_on_capital,
        "max_qty": opportunity.max_qty,
        "legs": [
            {
                "ticker": leg.ticker,
                "side": leg.side,
                "price_cents": leg.price_cents,
            }
            for leg in opportunity.legs
        ],
    }


async def log_arb_decision(
    conn: aiosqlite.Connection,
    opportunity: ArbOpportunity,
    *,
    action: str,
    created_at: str | None = None,
) -> None:
    await insert_decision(
        conn,
        {
            "strategy": "arbitrage",
            "ticker": opportunity.source_id,
            "action": action,
            "reason_json": json.dumps(opportunity_to_reason(opportunity)),
            "created_at": created_at or datetime.now(UTC).isoformat(),
        },
    )


def compute_basket_fill_ratio(result: Any) -> tuple[int, int, float]:
    total = len(result.legs)
    if total == 0:
        return 0, 0, 0.0
    filled = sum(1 for placed_leg in result.legs if placed_leg.order.status == "filled")
    return filled, total, filled / total


async def log_basket_fill_metric(
    conn: aiosqlite.Connection,
    result: Any,
    *,
    source_id: str,
    aggregate_fill_ratio: float,
    created_at: str | None = None,
) -> None:
    filled_legs, total_legs, fill_ratio = compute_basket_fill_ratio(result)
    await insert_decision(
        conn,
        {
            "strategy": "arbitrage",
            "ticker": source_id,
            "action": "fill_metric",
            "reason_json": json.dumps(
                {
                    "basket_id": result.basket_id,
                    "status": result.status,
                    "filled_legs": filled_legs,
                    "total_legs": total_legs,
                    "fill_ratio": fill_ratio,
                    "aggregate_fill_ratio": aggregate_fill_ratio,
                }
            ),
            "created_at": created_at or datetime.now(UTC).isoformat(),
        },
    )


def opportunities_to_basket_legs(opportunity: ArbOpportunity) -> list[Any]:
    from soccer_bot.execution.basket import BasketLeg

    return [
        BasketLeg(
            ticker=leg.ticker,
            side=leg.side,
            price_cents=leg.price_cents,
            qty=opportunity.max_qty,
        )
        for leg in opportunity.legs
    ]
