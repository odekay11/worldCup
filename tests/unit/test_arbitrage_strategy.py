"""Task 14: arbitrage strategy orchestrator — detector, ranker, decision logging."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path

import aiosqlite
import pytest

from soccer_bot.constraint_engine.complementary import detect_complementary_arb
from soccer_bot.market_graph.models import ImplicationEdge, MarketGraph, PartitionSet
from soccer_bot.persistence.db import init_db
from soccer_bot.persistence.writers import insert_decision
from soccer_bot.strategies.arbitrage.detector import (
    detect_arb_opportunities,
    log_arb_decision,
    opportunity_from_complementary,
    opportunity_from_implication,
    opportunity_from_partition,
)
from soccer_bot.strategies.arbitrage.ranker import rank_opportunities, return_on_capital
from soccer_bot.types import ArbOpportunity, OrderBook, PriceLevel


def _book(
    *,
    ticker: str,
    yes_bid: int,
    no_bid: int,
    yes_bid_size: int = 100,
    no_bid_size: int = 100,
) -> OrderBook:
    return OrderBook(
        ticker=ticker,
        yes_bids=[PriceLevel(price_cents=yes_bid, size=yes_bid_size)],
        no_bids=[PriceLevel(price_cents=no_bid, size=no_bid_size)],
    )


def _book_yes_ask(*, ticker: str, yes_ask: int, size: int = 100) -> OrderBook:
    return OrderBook(
        ticker=ticker,
        no_bids=[PriceLevel(price_cents=100 - yes_ask, size=size)],
    )


MATCH_PARTITION = PartitionSet(
    id="KXMATCH-USA-ENG-26",
    contract_type="match_1x2",
    tickers=["KXMATCH-USA-ENG-H", "KXMATCH-USA-ENG-D", "KXMATCH-USA-ENG-A"],
)


def test_opportunity_from_complementary_wraps_constraint_engine() -> None:
    book = _book(ticker="KXMATCH-TEST", yes_bid=55, no_bid=55, yes_bid_size=100, no_bid_size=80)
    raw = detect_complementary_arb(book, mode="taker", buffer_cents=1)
    assert raw is not None

    opp = opportunity_from_complementary(raw, book)
    assert opp.kind == "complementary"
    assert opp.edge_cents == raw.edge_cents
    assert opp.max_qty == 80
    assert opp.capital_locked_cents == raw.yes_ask + raw.no_ask
    assert len(opp.legs) == 2
    assert opp.legs[0].side == "yes"
    assert opp.legs[1].side == "no"


def test_opportunity_from_partition_underround() -> None:
    books = {
        "KXMATCH-USA-ENG-H": _book_yes_ask(ticker="KXMATCH-USA-ENG-H", yes_ask=30, size=120),
        "KXMATCH-USA-ENG-D": _book_yes_ask(ticker="KXMATCH-USA-ENG-D", yes_ask=30, size=90),
        "KXMATCH-USA-ENG-A": _book_yes_ask(ticker="KXMATCH-USA-ENG-A", yes_ask=30, size=80),
    }
    from soccer_bot.constraint_engine.partition import detect_underround_basket

    basket = detect_underround_basket(MATCH_PARTITION, books, mode="maker", buffer_cents=1)
    assert basket is not None

    opp = opportunity_from_partition(basket, books)
    assert opp.kind == "partition_underround"
    assert opp.max_qty == 80
    assert opp.capital_locked_cents == 90
    assert all(leg.side == "yes" for leg in opp.legs)


def test_opportunity_from_partition_overround_uses_no_legs() -> None:
    books = {
        "KXMATCH-USA-ENG-H": OrderBook(
            ticker="KXMATCH-USA-ENG-H",
            yes_bids=[PriceLevel(price_cents=40, size=50)],
        ),
        "KXMATCH-USA-ENG-D": OrderBook(
            ticker="KXMATCH-USA-ENG-D",
            yes_bids=[PriceLevel(price_cents=35, size=60)],
        ),
        "KXMATCH-USA-ENG-A": OrderBook(
            ticker="KXMATCH-USA-ENG-A",
            yes_bids=[PriceLevel(price_cents=30, size=70)],
        ),
    }
    from soccer_bot.constraint_engine.partition import detect_overround_basket

    basket = detect_overround_basket(MATCH_PARTITION, books, mode="maker", buffer_cents=1)
    assert basket is not None

    opp = opportunity_from_partition(basket, books)
    assert opp.kind == "partition_overround"
    assert opp.max_qty == 50
    assert all(leg.side == "no" for leg in opp.legs)
    assert opp.capital_locked_cents == sum(100 - bid for bid in basket.prices_cents)


def test_opportunity_from_implication_sizes_by_min_depth() -> None:
    edge = ImplicationEdge(
        narrow_ticker="KXWC26-USA-FINAL",
        broad_ticker="KXWC26-USA-SF",
        conditional=False,
    )
    books = {
        "KXWC26-USA-FINAL": OrderBook(
            ticker="KXWC26-USA-FINAL",
            yes_bids=[PriceLevel(price_cents=60, size=25)],
            no_bids=[PriceLevel(price_cents=30, size=100)],
        ),
        "KXWC26-USA-SF": OrderBook(
            ticker="KXWC26-USA-SF",
            yes_bids=[PriceLevel(price_cents=50, size=100)],
            no_bids=[PriceLevel(price_cents=40, size=40)],
        ),
    }
    from soccer_bot.constraint_engine.implication import detect_implication_violation

    violation = detect_implication_violation(edge, books, mode="taker")
    assert violation is not None

    opp = opportunity_from_implication(violation, books)
    assert opp.kind == "implication"
    assert opp.max_qty == 25
    assert len(opp.legs) == 2


def test_detect_arb_opportunities_scans_all_constraint_types() -> None:
    graph = MarketGraph(
        partition_sets=[MATCH_PARTITION],
        implication_edges=[
            ImplicationEdge("KXWC26-USA-FINAL", "KXWC26-USA-SF", conditional=False),
        ],
    )
    books = {
        "KXMATCH-ARB": _book(ticker="KXMATCH-ARB", yes_bid=55, no_bid=55, no_bid_size=50),
        "KXMATCH-USA-ENG-H": _book_yes_ask(ticker="KXMATCH-USA-ENG-H", yes_ask=30, size=100),
        "KXMATCH-USA-ENG-D": _book_yes_ask(ticker="KXMATCH-USA-ENG-D", yes_ask=30, size=100),
        "KXMATCH-USA-ENG-A": _book_yes_ask(ticker="KXMATCH-USA-ENG-A", yes_ask=30, size=100),
        "KXWC26-USA-FINAL": OrderBook(
            ticker="KXWC26-USA-FINAL",
            yes_bids=[PriceLevel(price_cents=60, size=100)],
            no_bids=[PriceLevel(price_cents=30, size=100)],
        ),
        "KXWC26-USA-SF": OrderBook(
            ticker="KXWC26-USA-SF",
            yes_bids=[PriceLevel(price_cents=50, size=100)],
            no_bids=[PriceLevel(price_cents=40, size=100)],
        ),
    }

    opportunities = detect_arb_opportunities(books, graph, mode="taker", buffer_cents=1)
    kinds = {opp.kind for opp in opportunities}
    assert "complementary" in kinds
    assert "partition_underround" in kinds
    assert "implication" in kinds


def test_return_on_capital_is_edge_over_capital_locked() -> None:
    opp = ArbOpportunity(
        kind="complementary",
        source_id="TICKER",
        edge_cents=10,
        capital_locked_cents=50,
        max_qty=10,
        legs=(),
    )
    assert return_on_capital(opp) == pytest.approx(0.2)


def test_rank_opportunities_prefers_higher_return_on_capital() -> None:
    high_roic = ArbOpportunity(
        kind="complementary",
        source_id="HIGH",
        edge_cents=10,
        capital_locked_cents=50,
        max_qty=10,
        legs=(),
    )
    low_roic = ArbOpportunity(
        kind="partition_underround",
        source_id="LOW",
        edge_cents=15,
        capital_locked_cents=150,
        max_qty=10,
        legs=(),
    )

    ranked = rank_opportunities([low_roic, high_roic])
    assert ranked[0].source_id == "HIGH"
    assert ranked[1].source_id == "LOW"


@pytest.mark.asyncio
async def test_log_arb_decision_persists_to_db(tmp_path: Path) -> None:
    db_path = tmp_path / "bot.db"
    conn = await init_db(db_path)
    opp = ArbOpportunity(
        kind="complementary",
        source_id="KXMATCH-TEST",
        edge_cents=8,
        capital_locked_cents=92,
        max_qty=25,
        legs=(),
    )

    await log_arb_decision(conn, opp, action="detected")

    cursor = await conn.execute(
        "SELECT strategy, ticker, action, reason_json FROM decisions"
    )
    row = await cursor.fetchone()
    await conn.close()

    assert row is not None
    strategy, ticker, action, reason_json = row
    assert strategy == "arbitrage"
    assert ticker == "KXMATCH-TEST"
    assert action == "detected"
    reason = json.loads(reason_json)
    assert reason["kind"] == "complementary"
    assert reason["edge_cents"] == 8
    assert reason["max_qty"] == 25


def test_default_config_disables_probability_strategy() -> None:
    config_path = Path("config/default.yaml")
    text = config_path.read_text(encoding="utf-8")
    assert "probability: false" in text


@pytest.mark.asyncio
async def test_sync_paper_broker_from_order_book_passes_asks_and_sizes() -> None:
    from soccer_bot.execution.paper_broker import PaperBroker
    from soccer_bot.main import sync_paper_broker_from_book

    broker = PaperBroker(fill_model="touch_cross")
    book = _book(ticker="KXMATCH-TEST", yes_bid=55, no_bid=52, yes_bid_size=40, no_bid_size=80)

    sync_paper_broker_from_book(broker, book)

    yes_order = await broker.place_limit("KXMATCH-TEST", side="yes", price_cents=48, qty=10)
    no_order = await broker.place_limit("KXMATCH-TEST", side="no", price_cents=45, qty=10)

    assert yes_order.status == "filled"
    assert no_order.status == "filled"


def test_compute_basket_fill_ratio_counts_filled_legs() -> None:
    from soccer_bot.execution.basket import BasketLeg, BasketResult, PlacedLeg
    from soccer_bot.execution.paper_broker import PaperOrder
    from soccer_bot.strategies.arbitrage.detector import compute_basket_fill_ratio

    legs = [
        PlacedLeg(
            leg=BasketLeg(ticker="A", side="yes", price_cents=45, qty=1),
            order=PaperOrder(ticker="A", side="yes", price_cents=45, qty=1, status="filled"),
        ),
        PlacedLeg(
            leg=BasketLeg(ticker="B", side="yes", price_cents=45, qty=1),
            order=PaperOrder(ticker="B", side="yes", price_cents=45, qty=1, status="open"),
        ),
    ]
    filled, total, ratio = compute_basket_fill_ratio(BasketResult(basket_id="b1", status="incomplete", legs=legs))

    assert filled == 1
    assert total == 2
    assert ratio == pytest.approx(0.5)


@pytest.mark.asyncio
async def test_log_basket_fill_metric_persists_to_db(tmp_path: Path) -> None:
    from soccer_bot.execution.basket import BasketLeg, BasketResult, PlacedLeg
    from soccer_bot.execution.paper_broker import PaperOrder
    from soccer_bot.strategies.arbitrage.detector import log_basket_fill_metric

    db_path = tmp_path / "bot.db"
    conn = await init_db(db_path)
    result = BasketResult(
        basket_id="basket-123",
        status="complete",
        legs=[
            PlacedLeg(
                leg=BasketLeg(ticker="KXMATCH-TEST", side="yes", price_cents=45, qty=5),
                order=PaperOrder(
                    ticker="KXMATCH-TEST",
                    side="yes",
                    price_cents=45,
                    qty=5,
                    status="filled",
                    basket_id="basket-123",
                ),
            ),
            PlacedLeg(
                leg=BasketLeg(ticker="KXMATCH-TEST", side="no", price_cents=45, qty=5),
                order=PaperOrder(
                    ticker="KXMATCH-TEST",
                    side="no",
                    price_cents=45,
                    qty=5,
                    status="filled",
                    basket_id="basket-123",
                ),
            ),
        ],
    )

    await log_basket_fill_metric(conn, result, source_id="KXMATCH-TEST", aggregate_fill_ratio=1.0)

    cursor = await conn.execute(
        "SELECT strategy, ticker, action, reason_json FROM decisions ORDER BY id DESC LIMIT 1"
    )
    row = await cursor.fetchone()
    await conn.close()

    assert row is not None
    strategy, ticker, action, reason_json = row
    assert strategy == "arbitrage"
    assert ticker == "KXMATCH-TEST"
    assert action == "fill_metric"
    reason = json.loads(reason_json)
    assert reason["basket_id"] == "basket-123"
    assert reason["filled_legs"] == 2
    assert reason["total_legs"] == 2
    assert reason["fill_ratio"] == pytest.approx(1.0)
    assert reason["aggregate_fill_ratio"] == pytest.approx(1.0)
