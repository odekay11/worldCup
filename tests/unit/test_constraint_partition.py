from soccer_bot.constraint_engine.partition import (
    PartitionBasket,
    detect_overround_basket,
    detect_partition_arbs,
    detect_underround_basket,
    partition_overround_edge_cents,
    partition_underround_edge_cents,
    scan_partition_sets,
)
from soccer_bot.fees import taker_fee_cents
from soccer_bot.market_graph.models import PartitionSet
from soccer_bot.types import OrderBook, PriceLevel


def _book_yes_ask(*, ticker: str, yes_ask: int, size: int = 100) -> OrderBook:
    return OrderBook(
        ticker=ticker,
        no_bids=[PriceLevel(price_cents=100 - yes_ask, size=size)],
    )


def _book_yes_bid(*, ticker: str, yes_bid: int, size: int = 100) -> OrderBook:
    return OrderBook(
        ticker=ticker,
        yes_bids=[PriceLevel(price_cents=yes_bid, size=size)],
    )


MATCH_PARTITION = PartitionSet(
    id="KXMATCH-USA-ENG-26",
    contract_type="match_1x2",
    tickers=["KXMATCH-USA-ENG-H", "KXMATCH-USA-ENG-D", "KXMATCH-USA-ENG-A"],
)


def test_partition_underround_edge_cents_maker_mode() -> None:
    asks = [30, 30, 30]
    assert partition_underround_edge_cents(asks, mode="maker", buffer_cents=1) == 9


def test_partition_underround_edge_cents_taker_mode() -> None:
    asks = [30, 30, 30]
    fees = sum(taker_fee_cents(ask) for ask in asks)
    assert partition_underround_edge_cents(asks, mode="taker", buffer_cents=1) == 10 - fees - 1


def test_partition_overround_edge_cents_maker_mode() -> None:
    bids = [40, 35, 30]
    assert partition_overround_edge_cents(bids, mode="maker", buffer_cents=1) == 4


def test_partition_overround_edge_cents_taker_mode() -> None:
    bids = [40, 35, 30]
    fees = sum(taker_fee_cents(bid) for bid in bids)
    assert partition_overround_edge_cents(bids, mode="taker", buffer_cents=1) == 5 - fees - 1


def test_detect_underround_basket_returns_opportunity_when_sum_asks_below_100() -> None:
    books = {
        "KXMATCH-USA-ENG-H": _book_yes_ask(ticker="KXMATCH-USA-ENG-H", yes_ask=30, size=120),
        "KXMATCH-USA-ENG-D": _book_yes_ask(ticker="KXMATCH-USA-ENG-D", yes_ask=30, size=90),
        "KXMATCH-USA-ENG-A": _book_yes_ask(ticker="KXMATCH-USA-ENG-A", yes_ask=30, size=80),
    }

    basket = detect_underround_basket(MATCH_PARTITION, books, mode="maker", buffer_cents=1)
    assert basket is not None
    assert basket == PartitionBasket(
        partition_id="KXMATCH-USA-ENG-26",
        contract_type="match_1x2",
        kind="underround",
        tickers=MATCH_PARTITION.tickers,
        prices_cents=[30, 30, 30],
        edge_cents=9,
        max_qty=80,
    )


def test_detect_overround_basket_returns_opportunity_when_sum_bids_above_100() -> None:
    books = {
        "KXMATCH-USA-ENG-H": _book_yes_bid(ticker="KXMATCH-USA-ENG-H", yes_bid=40, size=50),
        "KXMATCH-USA-ENG-D": _book_yes_bid(ticker="KXMATCH-USA-ENG-D", yes_bid=35, size=70),
        "KXMATCH-USA-ENG-A": _book_yes_bid(ticker="KXMATCH-USA-ENG-A", yes_bid=30, size=60),
    }

    basket = detect_overround_basket(MATCH_PARTITION, books, mode="maker", buffer_cents=1)
    assert basket is not None
    assert basket == PartitionBasket(
        partition_id="KXMATCH-USA-ENG-26",
        contract_type="match_1x2",
        kind="overround",
        tickers=MATCH_PARTITION.tickers,
        prices_cents=[40, 35, 30],
        edge_cents=4,
        max_qty=50,
    )


def test_detect_underround_basket_returns_none_when_edge_non_positive() -> None:
    books = {
        "KXMATCH-USA-ENG-H": _book_yes_ask(ticker="KXMATCH-USA-ENG-H", yes_ask=34),
        "KXMATCH-USA-ENG-D": _book_yes_ask(ticker="KXMATCH-USA-ENG-D", yes_ask=33),
        "KXMATCH-USA-ENG-A": _book_yes_ask(ticker="KXMATCH-USA-ENG-A", yes_ask=33),
    }
    assert detect_underround_basket(MATCH_PARTITION, books, mode="maker", buffer_cents=1) is None


def test_detect_overround_basket_returns_none_when_edge_non_positive() -> None:
    books = {
        "KXMATCH-USA-ENG-H": _book_yes_bid(ticker="KXMATCH-USA-ENG-H", yes_bid=34),
        "KXMATCH-USA-ENG-D": _book_yes_bid(ticker="KXMATCH-USA-ENG-D", yes_bid=33),
        "KXMATCH-USA-ENG-A": _book_yes_bid(ticker="KXMATCH-USA-ENG-A", yes_bid=33),
    }
    assert detect_overround_basket(MATCH_PARTITION, books, mode="maker", buffer_cents=1) is None


def test_detect_underround_basket_returns_none_when_book_incomplete() -> None:
    books = {
        "KXMATCH-USA-ENG-H": _book_yes_ask(ticker="KXMATCH-USA-ENG-H", yes_ask=30),
        "KXMATCH-USA-ENG-D": OrderBook(ticker="KXMATCH-USA-ENG-D"),
        "KXMATCH-USA-ENG-A": _book_yes_ask(ticker="KXMATCH-USA-ENG-A", yes_ask=30),
    }
    assert detect_underround_basket(MATCH_PARTITION, books) is None


def test_detect_overround_basket_returns_none_when_book_incomplete() -> None:
    books = {
        "KXMATCH-USA-ENG-H": _book_yes_bid(ticker="KXMATCH-USA-ENG-H", yes_bid=40),
        "KXMATCH-USA-ENG-D": OrderBook(ticker="KXMATCH-USA-ENG-D"),
        "KXMATCH-USA-ENG-A": _book_yes_bid(ticker="KXMATCH-USA-ENG-A", yes_bid=30),
    }
    assert detect_overround_basket(MATCH_PARTITION, books) is None


def test_detect_underround_basket_taker_mode_delegates_to_fee_curve() -> None:
    books = {
        "KXMATCH-USA-ENG-H": _book_yes_ask(ticker="KXMATCH-USA-ENG-H", yes_ask=30, size=120),
        "KXMATCH-USA-ENG-D": _book_yes_ask(ticker="KXMATCH-USA-ENG-D", yes_ask=30, size=90),
        "KXMATCH-USA-ENG-A": _book_yes_ask(ticker="KXMATCH-USA-ENG-A", yes_ask=30, size=80),
    }
    asks = [30, 30, 30]
    expected_edge = partition_underround_edge_cents(asks, mode="taker", buffer_cents=1)

    basket = detect_underround_basket(MATCH_PARTITION, books, mode="taker", buffer_cents=1)
    assert basket is not None
    assert basket.edge_cents == expected_edge


def test_detect_overround_basket_taker_mode_delegates_to_fee_curve() -> None:
    books = {
        "KXMATCH-USA-ENG-H": _book_yes_bid(ticker="KXMATCH-USA-ENG-H", yes_bid=45, size=50),
        "KXMATCH-USA-ENG-D": _book_yes_bid(ticker="KXMATCH-USA-ENG-D", yes_bid=40, size=70),
        "KXMATCH-USA-ENG-A": _book_yes_bid(ticker="KXMATCH-USA-ENG-A", yes_bid=35, size=60),
    }
    bids = [45, 40, 35]
    expected_edge = partition_overround_edge_cents(bids, mode="taker", buffer_cents=1)

    basket = detect_overround_basket(MATCH_PARTITION, books, mode="taker", buffer_cents=1)
    assert basket is not None
    assert basket.edge_cents == expected_edge


def test_detect_partition_arbs_returns_none_when_book_missing() -> None:
    books = {
        "KXMATCH-USA-ENG-H": _book_yes_ask(ticker="KXMATCH-USA-ENG-H", yes_ask=30),
        "KXMATCH-USA-ENG-D": _book_yes_ask(ticker="KXMATCH-USA-ENG-D", yes_ask=30),
    }
    assert detect_partition_arbs(MATCH_PARTITION, books) == []


def test_detect_partition_arbs_can_return_both_kinds() -> None:
    books = {
        "KXMATCH-USA-ENG-H": OrderBook(
            ticker="KXMATCH-USA-ENG-H",
            yes_bids=[PriceLevel(price_cents=40, size=50)],
            no_bids=[PriceLevel(price_cents=70, size=50)],
        ),
        "KXMATCH-USA-ENG-D": OrderBook(
            ticker="KXMATCH-USA-ENG-D",
            yes_bids=[PriceLevel(price_cents=35, size=70)],
            no_bids=[PriceLevel(price_cents=70, size=70)],
        ),
        "KXMATCH-USA-ENG-A": OrderBook(
            ticker="KXMATCH-USA-ENG-A",
            yes_bids=[PriceLevel(price_cents=30, size=60)],
            no_bids=[PriceLevel(price_cents=70, size=60)],
        ),
    }

    baskets = detect_partition_arbs(MATCH_PARTITION, books, mode="maker", buffer_cents=1)
    kinds = {basket.kind for basket in baskets}
    assert kinds == {"underround", "overround"}


def test_scan_partition_sets_skips_partitions_without_opportunity() -> None:
    fair_partition = PartitionSet(
        id="fair",
        contract_type="group_winner",
        tickers=["KXGROUP-A-USA", "KXGROUP-A-ENG"],
    )
    underround_partition = PartitionSet(
        id="cheap",
        contract_type="group_winner",
        tickers=["KXGROUP-B-BRA", "KXGROUP-B-ARG"],
    )
    books = {
        "KXGROUP-A-USA": _book_yes_ask(ticker="KXGROUP-A-USA", yes_ask=50),
        "KXGROUP-A-ENG": _book_yes_ask(ticker="KXGROUP-A-ENG", yes_ask=50),
        "KXGROUP-B-BRA": _book_yes_ask(ticker="KXGROUP-B-BRA", yes_ask=40),
        "KXGROUP-B-ARG": _book_yes_ask(ticker="KXGROUP-B-ARG", yes_ask=40),
    }

    baskets = scan_partition_sets([fair_partition, underround_partition], books, mode="maker")
    assert len(baskets) == 1
    assert baskets[0].partition_id == "cheap"
    assert baskets[0].kind == "underround"
