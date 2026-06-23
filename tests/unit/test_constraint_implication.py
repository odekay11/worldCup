from soccer_bot.constraint_engine.implication import (
    detect_implication_violation,
    implication_edge_cents,
    scan_implication_violations,
)
from soccer_bot.fees import taker_fee_cents
from soccer_bot.market_graph.models import ImplicationEdge, MarketGraph
from soccer_bot.types import OrderBook, PriceLevel


def _book(ticker: str, *, yes_bid: int, no_bid: int) -> OrderBook:
    return OrderBook(
        ticker=ticker,
        yes_bids=[PriceLevel(price_cents=yes_bid, size=100)],
        no_bids=[PriceLevel(price_cents=no_bid, size=100)],
    )


def test_implication_edge_positive_when_narrow_exceeds_broad_after_fees() -> None:
    narrow_ask = 65
    broad_ask = 55
    expected = (
        narrow_ask
        - broad_ask
        - taker_fee_cents(narrow_ask)
        - taker_fee_cents(broad_ask)
        - 1
    )
    assert implication_edge_cents(narrow_ask, broad_ask, mode="taker") == expected
    assert implication_edge_cents(narrow_ask, broad_ask, mode="taker") > 0


def test_implication_edge_non_positive_when_constraint_holds() -> None:
    assert implication_edge_cents(55, 55, mode="taker") < 0
    assert implication_edge_cents(50, 55, mode="taker") < 0


def test_detect_implication_violation_flags_mispriced_edge() -> None:
    edge = ImplicationEdge(
        narrow_ticker="KXWC26-USA-FINAL",
        broad_ticker="KXWC26-USA-SF",
        conditional=False,
    )
    books = {
        "KXWC26-USA-FINAL": _book("KXWC26-USA-FINAL", yes_bid=60, no_bid=30),
        "KXWC26-USA-SF": _book("KXWC26-USA-SF", yes_bid=50, no_bid=40),
    }

    violation = detect_implication_violation(edge, books, mode="taker")

    assert violation is not None
    assert violation.narrow_ticker == "KXWC26-USA-FINAL"
    assert violation.broad_ticker == "KXWC26-USA-SF"
    assert violation.narrow_yes_ask == 70
    assert violation.broad_yes_ask == 60
    assert violation.edge_cents > 0


def test_detect_implication_violation_returns_none_when_prices_consistent() -> None:
    edge = ImplicationEdge(
        narrow_ticker="KXWC26-USA-FINAL",
        broad_ticker="KXWC26-USA-SF",
        conditional=False,
    )
    books = {
        "KXWC26-USA-FINAL": _book("KXWC26-USA-FINAL", yes_bid=50, no_bid=45),
        "KXWC26-USA-SF": _book("KXWC26-USA-SF", yes_bid=55, no_bid=40),
    }

    assert detect_implication_violation(edge, books, mode="taker") is None


def test_detect_implication_violation_skips_conditional_edges() -> None:
    edge = ImplicationEdge(
        narrow_ticker="KXWC26-USA-FINAL",
        broad_ticker="KXWC26-USA-SF",
        conditional=True,
    )
    books = {
        "KXWC26-USA-FINAL": _book("KXWC26-USA-FINAL", yes_bid=60, no_bid=30),
        "KXWC26-USA-SF": _book("KXWC26-USA-SF", yes_bid=50, no_bid=40),
    }

    assert detect_implication_violation(edge, books, mode="taker") is None


def test_implication_edge_cents_maker_mode_skips_taker_fees() -> None:
    narrow_ask = 65
    broad_ask = 55
    assert implication_edge_cents(narrow_ask, broad_ask, mode="maker") == narrow_ask - broad_ask - 1


def test_detect_implication_violation_returns_none_when_book_missing() -> None:
    edge = ImplicationEdge(
        narrow_ticker="KXWC26-USA-FINAL",
        broad_ticker="KXWC26-USA-SF",
        conditional=False,
    )
    books = {
        "KXWC26-USA-FINAL": _book("KXWC26-USA-FINAL", yes_bid=60, no_bid=30),
    }

    assert detect_implication_violation(edge, books, mode="taker") is None


def test_detect_implication_violation_returns_none_when_book_incomplete() -> None:
    edge = ImplicationEdge(
        narrow_ticker="KXWC26-USA-FINAL",
        broad_ticker="KXWC26-USA-SF",
        conditional=False,
    )
    books = {
        "KXWC26-USA-FINAL": _book("KXWC26-USA-FINAL", yes_bid=60, no_bid=30),
        "KXWC26-USA-SF": OrderBook(ticker="KXWC26-USA-SF"),
    }

    assert detect_implication_violation(edge, books, mode="taker") is None


def test_scan_implication_violations_skips_conditional_and_missing_books() -> None:
    graph = MarketGraph(
        partition_sets=[],
        implication_edges=[
            ImplicationEdge("NARROW-OK", "BROAD-OK", conditional=False),
            ImplicationEdge("NARROW-SKIP", "BROAD-SKIP", conditional=True),
            ImplicationEdge("NARROW-MISSING", "BROAD-MISSING", conditional=False),
        ],
    )
    books = {
        "NARROW-OK": _book("NARROW-OK", yes_bid=60, no_bid=30),
        "BROAD-OK": _book("BROAD-OK", yes_bid=50, no_bid=40),
    }

    violations = scan_implication_violations(graph.implication_edges, books, mode="taker")

    assert len(violations) == 1
    assert violations[0].narrow_ticker == "NARROW-OK"
    assert violations[0].broad_ticker == "BROAD-OK"
