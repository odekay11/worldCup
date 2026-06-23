from soccer_bot.constraint_engine.complementary import (
    ComplementaryOpportunity,
    complementary_edge_cents,
    detect_complementary_arb,
)
from soccer_bot.fees import complementary_arb_edge_cents
from soccer_bot.types import OrderBook, PriceLevel


def _book(
    *,
    yes_bid_price: int,
    yes_bid_size: int,
    no_bid_price: int,
    no_bid_size: int,
    ticker: str = "KXMATCH-TEST",
) -> OrderBook:
    return OrderBook(
        ticker=ticker,
        yes_bids=[PriceLevel(price_cents=yes_bid_price, size=yes_bid_size)],
        no_bids=[PriceLevel(price_cents=no_bid_price, size=no_bid_size)],
    )


def test_complementary_edge_cents_none_when_book_incomplete() -> None:
    empty = OrderBook(ticker="KXMATCH-TEST")
    assert complementary_edge_cents(empty) is None

    missing_no = OrderBook(
        ticker="KXMATCH-TEST",
        yes_bids=[PriceLevel(price_cents=55, size=10)],
    )
    assert complementary_edge_cents(missing_no) is None


def test_complementary_edge_cents_delegates_to_fee_curve() -> None:
    book = _book(yes_bid_price=51, no_bid_price=52, yes_bid_size=10, no_bid_size=10)
    assert book.yes_ask == 48
    assert book.no_ask == 49

    expected = complementary_arb_edge_cents(48, 49, mode="taker", buffer_cents=1)
    assert complementary_edge_cents(book, mode="taker", buffer_cents=1) == expected


def test_detect_complementary_arb_returns_opportunity_when_edge_positive() -> None:
    book = _book(yes_bid_price=55, no_bid_price=55, yes_bid_size=100, no_bid_size=80)
    assert book.yes_ask == 45
    assert book.no_ask == 45

    opp = detect_complementary_arb(book, mode="taker", buffer_cents=1)
    assert opp is not None
    assert opp == ComplementaryOpportunity(
        ticker="KXMATCH-TEST",
        yes_ask=45,
        no_ask=45,
        edge_cents=complementary_arb_edge_cents(45, 45, mode="taker", buffer_cents=1),
        max_qty=80,
    )


def test_detect_complementary_arb_returns_none_when_edge_non_positive() -> None:
    book = _book(yes_bid_price=51, no_bid_price=52, yes_bid_size=10, no_bid_size=10)
    assert detect_complementary_arb(book, mode="taker", buffer_cents=1) is None


def test_detect_complementary_arb_returns_none_when_book_incomplete() -> None:
    assert detect_complementary_arb(OrderBook(ticker="KXMATCH-TEST")) is None


def test_detect_complementary_arb_maker_mode_skips_taker_fees() -> None:
    book = _book(yes_bid_price=51, no_bid_price=52, yes_bid_size=10, no_bid_size=10)
    maker_edge = complementary_arb_edge_cents(48, 49, mode="maker", buffer_cents=1)
    assert maker_edge > 0

    opp = detect_complementary_arb(book, mode="maker", buffer_cents=1)
    assert opp is not None
    assert opp.edge_cents == maker_edge
