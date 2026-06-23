from __future__ import annotations

from dataclasses import dataclass


@dataclass
class PaperOrder:
    ticker: str
    side: str
    price_cents: int
    qty: int
    status: str = "open"
    basket_id: str | None = None


@dataclass
class Position:
    qty: int = 0


@dataclass
class _BookState:
    yes_ask: int | None = None
    no_ask: int | None = None
    yes_size_at_price: int = 0
    no_size_at_price: int = 0


class PaperBroker:
    """Paper trading broker with deterministic queue-aware behavior for tests.

    queue_aware model choice:
    - Production intent is probabilistic fills based on queue size.
    - For deterministic tests in this task, an order fills only when
      `our_size >= size_at_price` at the crossed ask.
    """

    def __init__(self, fill_model: str = "queue_aware") -> None:
        normalized = fill_model.strip().lower()
        if normalized == "touch":
            normalized = "touch_cross"
        if normalized not in {"touch_cross", "queue_aware"}:
            raise ValueError("fill_model must be one of: touch_cross, queue_aware, touch")

        self._fill_model = normalized
        self._orders_by_ticker: dict[str, list[PaperOrder]] = {}
        self._positions: dict[str, Position] = {}
        self._books: dict[str, _BookState] = {}

    async def place_limit(
        self,
        ticker: str,
        side: str,
        price_cents: int,
        qty: int,
        *,
        basket_id: str | None = None,
    ) -> PaperOrder:
        normalized_side = side.strip().lower()
        if normalized_side not in {"yes", "no"}:
            raise ValueError("side must be 'yes' or 'no'")
        if qty <= 0:
            raise ValueError("qty must be > 0")
        if not (1 <= price_cents <= 99):
            raise ValueError("price_cents must be between 1 and 99")

        order = PaperOrder(
            ticker=ticker,
            side=normalized_side,
            price_cents=price_cents,
            qty=qty,
            status="open",
            basket_id=basket_id,
        )
        self._orders_by_ticker.setdefault(ticker, []).append(order)
        self._books.setdefault(ticker, _BookState())
        self._positions.setdefault(ticker, Position())
        book = self._books[ticker]
        if self._should_fill(order, book):
            self._fill(order)
        return order

    async def place_taker(
        self,
        ticker: str,
        side: str,
        qty: int,
        *,
        max_price_cents: int,
        basket_id: str | None = None,
    ) -> PaperOrder:
        normalized_side = side.strip().lower()
        if normalized_side not in {"yes", "no"}:
            raise ValueError("side must be 'yes' or 'no'")
        if qty <= 0:
            raise ValueError("qty must be > 0")
        if not (1 <= max_price_cents <= 99):
            raise ValueError("max_price_cents must be between 1 and 99")

        book = self._books.setdefault(ticker, _BookState())
        ask = book.yes_ask if normalized_side == "yes" else book.no_ask
        order = PaperOrder(
            ticker=ticker,
            side=normalized_side,
            price_cents=max_price_cents,
            qty=qty,
            status="open",
            basket_id=basket_id,
        )
        self._orders_by_ticker.setdefault(ticker, []).append(order)
        self._positions.setdefault(ticker, Position())

        if ask is not None and ask <= max_price_cents:
            order.status = "filled"
            self._fill(order)
        else:
            order.status = "rejected"

        return order

    def cancel_order(self, order: PaperOrder) -> None:
        if order.status == "open":
            order.status = "cancelled"

    def on_book_update(
        self,
        ticker: str,
        *,
        yes_ask: int | None = None,
        no_ask: int | None = None,
        yes_size_at_price: int = 0,
        no_size_at_price: int = 0,
    ) -> None:
        book = self._books.setdefault(ticker, _BookState())
        if yes_ask is not None:
            book.yes_ask = yes_ask
            book.yes_size_at_price = max(0, yes_size_at_price)
        if no_ask is not None:
            book.no_ask = no_ask
            book.no_size_at_price = max(0, no_size_at_price)

        for order in self._orders_by_ticker.get(ticker, []):
            if order.status != "open":
                continue
            if self._should_fill(order, book):
                self._fill(order)

    def position(self, ticker: str) -> Position:
        return self._positions.setdefault(ticker, Position())

    def has_open_exposure(self, ticker: str) -> bool:
        if self.position(ticker).qty != 0:
            return True
        return any(
            order.status == "open" for order in self._orders_by_ticker.get(ticker, [])
        )

    def _should_fill(self, order: PaperOrder, book: _BookState) -> bool:
        if order.side == "yes":
            ask = book.yes_ask
            size_at_price = book.yes_size_at_price
        else:
            ask = book.no_ask
            size_at_price = book.no_size_at_price

        if ask is None or ask > order.price_cents:
            return False
        if self._fill_model == "touch_cross":
            return True
        return order.qty >= size_at_price

    def _fill(self, order: PaperOrder) -> None:
        order.status = "filled"
        pos = self._positions.setdefault(order.ticker, Position())
        if order.side == "yes":
            pos.qty += order.qty
        else:
            pos.qty -= order.qty
