from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from soccer_bot.config import Settings
from soccer_bot.execution.paper_broker import PaperBroker, PaperOrder
from soccer_bot.execution.persistence import persist_broker_order


class ExecutionEngine:
    def __init__(
        self,
        settings: Settings,
        paper_broker: PaperBroker,
        *,
        live_broker: Any | None = None,
        conn: Any | None = None,
    ) -> None:
        self._settings = settings
        self._paper_broker = paper_broker
        self._live_broker = live_broker
        self._conn = conn

    async def place_limit(
        self,
        ticker: str,
        side: str,
        price_cents: int,
        qty: int,
        *,
        basket_id: str | None = None,
    ) -> Any:
        client_order_id = str(uuid.uuid4())
        created_at = datetime.now(UTC).isoformat()

        if self._settings.trading_mode == "paper":
            order = await self._paper_broker.place_limit(
                ticker=ticker,
                side=side,
                price_cents=price_cents,
                qty=qty,
                basket_id=basket_id,
            )
        elif self._live_broker is not None:
            order = await self._live_broker.place_limit(
                ticker=ticker,
                side=side,
                price_cents=price_cents,
                qty=qty,
                basket_id=basket_id,
                client_order_id=client_order_id,
            )
        else:
            raise RuntimeError("Live trading requires an initialized LiveBroker.")

        if self._conn is not None:
            await persist_broker_order(
                self._conn,
                order,
                client_order_id=client_order_id,
                mode=self._settings.trading_mode,
                created_at=created_at,
            )
        return order

    async def place_taker(
        self,
        ticker: str,
        side: str,
        qty: int,
        *,
        max_price_cents: int,
        basket_id: str | None = None,
    ) -> Any:
        client_order_id = str(uuid.uuid4())
        created_at = datetime.now(UTC).isoformat()

        if self._settings.trading_mode == "paper":
            order = await self._paper_broker.place_taker(
                ticker=ticker,
                side=side,
                qty=qty,
                max_price_cents=max_price_cents,
                basket_id=basket_id,
            )
        elif self._live_broker is not None:
            order = await self._live_broker.place_taker(
                ticker=ticker,
                side=side,
                qty=qty,
                max_price_cents=max_price_cents,
                basket_id=basket_id,
                client_order_id=client_order_id,
            )
        else:
            raise RuntimeError("Live trading requires an initialized LiveBroker.")

        if self._conn is not None:
            await persist_broker_order(
                self._conn,
                order,
                client_order_id=client_order_id,
                mode=self._settings.trading_mode,
                created_at=created_at,
            )
        return order
