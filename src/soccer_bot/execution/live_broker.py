from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from kalshi import AsyncKalshiClient
from kalshi.errors import KalshiConflictError, KalshiError, KalshiRateLimitError
from kalshi.models import Order
from kalshi.models.orders import CreateOrderV2Request

from soccer_bot.config import Settings


class LiveNotionalCapExceeded(ValueError):
    """Raised when a live order would exceed ``max_live_notional_usd``."""


@dataclass
class LiveOrder:
    client_order_id: str
    ticker: str
    side: str
    price_cents: int
    qty: int
    status: str = "open"
    order_id: str | None = None
    basket_id: str | None = None


def order_notional_usd(price_cents: int, qty: int) -> float:
    return (price_cents * qty) / 100.0


def _map_order_status(kalshi_status: str) -> str:
    normalized = kalshi_status.strip().lower()
    if normalized == "resting":
        return "open"
    if normalized == "executed":
        return "filled"
    if normalized == "canceled":
        return "cancelled"
    return normalized


def _map_v2_status(*, fill_count: Any, remaining_count: Any) -> str:
    filled = int(fill_count)
    remaining = int(remaining_count)
    if filled > 0 and remaining == 0:
        return "filled"
    if filled == 0 and remaining == 0:
        return "cancelled"
    return "open"


def _price_kwargs(side: str, price_cents: int) -> dict[str, float]:
    price = price_cents / 100.0
    if side == "yes":
        return {"yes_price": price}
    return {"no_price": price}


def _live_order_from_api(
    api_order: Order,
    *,
    price_cents: int,
    qty: int,
    basket_id: str | None,
) -> LiveOrder:
    return LiveOrder(
        client_order_id=api_order.client_order_id,
        ticker=api_order.ticker,
        side=api_order.side,
        price_cents=price_cents,
        qty=qty,
        status=_map_order_status(api_order.status),
        order_id=api_order.order_id,
        basket_id=basket_id,
    )


def _live_order_from_v2(
    response: Any,
    *,
    ticker: str,
    side: str,
    price_cents: int,
    qty: int,
    basket_id: str | None,
    client_order_id: str,
) -> LiveOrder:
    status = _map_v2_status(
        fill_count=response.fill_count,
        remaining_count=response.remaining_count,
    )
    return LiveOrder(
        client_order_id=client_order_id,
        ticker=ticker,
        side=side,
        price_cents=price_cents,
        qty=qty,
        status=status,
        order_id=response.order_id,
        basket_id=basket_id,
    )


class LiveBroker:
    """Live Kalshi order placement via kalshi-sdk REST (FR-23, AC-7)."""

    def __init__(
        self,
        settings: Settings,
        *,
        client: AsyncKalshiClient | None = None,
        max_retries: int = 5,
        backoff_base_sec: float = 0.5,
        backoff_max_sec: float = 30.0,
    ) -> None:
        self._settings = settings
        self._client = client
        self._owns_client = client is None
        self._max_retries = max_retries
        self._backoff_base_sec = backoff_base_sec
        self._backoff_max_sec = backoff_max_sec
        self._deployed_notional_usd = 0.0
        self._open_order_notionals: dict[str, float] = {}

    @property
    def deployed_notional_usd(self) -> float:
        return self._deployed_notional_usd

    @property
    def max_live_notional_usd(self) -> float:
        return self._settings.max_live_notional_usd

    async def __aenter__(self) -> LiveBroker:
        if self._client is None:
            self._client = AsyncKalshiClient(
                key_id=self._settings.kalshi_api_key_id,
                private_key_path=self._settings.kalshi_private_key_path,
                demo=self._settings.is_demo,
            )
        return self

    async def __aexit__(self, *_args: object) -> None:
        if self._owns_client and self._client is not None:
            await self._client.close()

    async def place_limit(
        self,
        ticker: str,
        side: str,
        price_cents: int,
        qty: int,
        *,
        basket_id: str | None = None,
        client_order_id: str | None = None,
    ) -> LiveOrder:
        normalized_side = side.strip().lower()
        self._validate_order_inputs(normalized_side, price_cents, qty)
        self._check_notional_cap(price_cents, qty)

        order_client_id = client_order_id or str(uuid.uuid4())
        live_order = await self._create_order_with_backoff(
            ticker=ticker,
            side=normalized_side,
            price_cents=price_cents,
            qty=qty,
            client_order_id=order_client_id,
            post_only=True,
            time_in_force="good_till_canceled",
            basket_id=basket_id,
        )
        if live_order.status == "open":
            self._reserve_notional(live_order)
        elif live_order.status == "filled":
            self._reserve_notional(live_order)
        return live_order

    async def place_taker(
        self,
        ticker: str,
        side: str,
        qty: int,
        *,
        max_price_cents: int,
        basket_id: str | None = None,
        client_order_id: str | None = None,
    ) -> LiveOrder:
        normalized_side = side.strip().lower()
        self._validate_order_inputs(normalized_side, max_price_cents, qty)
        self._check_notional_cap(max_price_cents, qty)

        order_client_id = client_order_id or str(uuid.uuid4())
        live_order = await self._create_order_with_backoff(
            ticker=ticker,
            side=normalized_side,
            price_cents=max_price_cents,
            qty=qty,
            client_order_id=order_client_id,
            post_only=False,
            time_in_force="immediate_or_cancel",
            basket_id=basket_id,
        )
        if live_order.status == "cancelled":
            live_order.status = "rejected"
            return live_order
        if live_order.status in {"open", "filled"}:
            self._reserve_notional(live_order)
        return live_order

    async def cancel_order(self, order: LiveOrder) -> None:
        if order.status != "open" or order.order_id is None:
            return
        if self._client is None:
            raise RuntimeError("Kalshi client is not initialized.")

        try:
            await self._client.orders.cancel_v2(order.order_id)
        except KalshiError:
            await self._client.orders.cancel(order.order_id)
        order.status = "cancelled"
        self._release_notional(order.client_order_id)

    def _validate_order_inputs(self, side: str, price_cents: int, qty: int) -> None:
        if side not in {"yes", "no"}:
            raise ValueError("side must be 'yes' or 'no'")
        if qty <= 0:
            raise ValueError("qty must be > 0")
        if not (1 <= price_cents <= 99):
            raise ValueError("price_cents must be between 1 and 99")

    def _check_notional_cap(self, price_cents: int, qty: int) -> None:
        projected = self._deployed_notional_usd + order_notional_usd(price_cents, qty)
        if projected > self.max_live_notional_usd:
            raise LiveNotionalCapExceeded(
                f"live notional cap exceeded: projected={projected:.2f} "
                f"max={self.max_live_notional_usd:.2f}"
            )

    def _reserve_notional(self, order: LiveOrder) -> None:
        notional = order_notional_usd(order.price_cents, order.qty)
        self._deployed_notional_usd += notional
        self._open_order_notionals[order.client_order_id] = notional

    def _release_notional(self, client_order_id: str) -> None:
        released = self._open_order_notionals.pop(client_order_id, 0.0)
        self._deployed_notional_usd = max(0.0, self._deployed_notional_usd - released)

    async def _create_order_with_backoff(
        self,
        *,
        ticker: str,
        side: str,
        price_cents: int,
        qty: int,
        client_order_id: str,
        post_only: bool,
        time_in_force: str,
        basket_id: str | None,
    ) -> LiveOrder:
        if self._client is None:
            raise RuntimeError("Kalshi client is not initialized.")

        last_error: KalshiRateLimitError | None = None
        for attempt in range(self._max_retries + 1):
            try:
                return await self._create_order_v2(
                    ticker=ticker,
                    side=side,
                    price_cents=price_cents,
                    qty=qty,
                    client_order_id=client_order_id,
                    post_only=post_only,
                    time_in_force=time_in_force,
                    basket_id=basket_id,
                )
            except KalshiRateLimitError as exc:
                last_error = exc
                if attempt >= self._max_retries:
                    raise
                delay = exc.retry_after
                if delay is None:
                    delay = min(
                        self._backoff_max_sec,
                        self._backoff_base_sec * (2**attempt),
                    )
                await asyncio.sleep(delay)
            except KalshiConflictError:
                api_order = await self._get_order_by_client_id(ticker, client_order_id)
                return _live_order_from_api(
                    api_order,
                    price_cents=price_cents,
                    qty=qty,
                    basket_id=basket_id,
                )

        if last_error is not None:
            raise last_error
        raise RuntimeError("order create failed without an error")

    async def _create_order_v2(
        self,
        *,
        ticker: str,
        side: str,
        price_cents: int,
        qty: int,
        client_order_id: str,
        post_only: bool,
        time_in_force: str,
        basket_id: str | None,
    ) -> LiveOrder:
        if self._client is None:
            raise RuntimeError("Kalshi client is not initialized.")

        request = CreateOrderV2Request(
            ticker=ticker,
            client_order_id=client_order_id,
            side="bid",
            count=qty,
            price=Decimal(price_cents) / Decimal(100),
            time_in_force=time_in_force,
            self_trade_prevention_type="taker_at_cross",
            post_only=post_only if post_only else None,
        )
        response = await self._client.orders.create_v2(request=request)
        return _live_order_from_v2(
            response,
            ticker=ticker,
            side=side,
            price_cents=price_cents,
            qty=qty,
            basket_id=basket_id,
            client_order_id=client_order_id,
        )

    async def _get_order_by_client_id(self, ticker: str, client_order_id: str) -> Order:
        if self._client is None:
            raise RuntimeError("Kalshi client is not initialized.")

        page = await self._client.orders.list(ticker=ticker, limit=100)
        for api_order in page.items:
            if api_order.client_order_id == client_order_id:
                return api_order

        raise KalshiConflictError(
            f"duplicate client_order_id {client_order_id!r} but order not found",
            status_code=409,
        )
