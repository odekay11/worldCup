from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from soccer_bot.persistence.writers import insert_fill, insert_order


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


async def persist_order(
    conn: Any,
    *,
    client_order_id: str,
    ticker: str,
    side: str,
    price_cents: int,
    qty: int,
    status: str,
    mode: str,
    created_at: str | None = None,
) -> int:
    return await insert_order(
        conn,
        {
            "client_order_id": client_order_id,
            "ticker": ticker,
            "side": side,
            "price_cents": price_cents,
            "qty": qty,
            "status": status,
            "mode": mode,
            "created_at": created_at or _now_iso(),
        },
    )


async def persist_fill(
    conn: Any,
    *,
    order_id: int,
    qty: int,
    price_cents: int,
    filled_at: str | None = None,
) -> None:
    await insert_fill(
        conn,
        {
            "order_id": order_id,
            "qty": qty,
            "price_cents": price_cents,
            "filled_at": filled_at or _now_iso(),
        },
    )


async def persist_broker_order(
    conn: Any,
    order: Any,
    *,
    client_order_id: str,
    mode: str,
    created_at: str | None = None,
) -> int | None:
    status = getattr(order, "status", "open")
    if status == "cancelled":
        status = "cancelled"
    elif status == "rejected":
        status = "cancelled"

    order_id = await persist_order(
        conn,
        client_order_id=client_order_id,
        ticker=str(order.ticker),
        side=str(order.side),
        price_cents=int(order.price_cents),
        qty=int(order.qty),
        status=status,
        mode=mode,
        created_at=created_at,
    )
    if status == "filled":
        await persist_fill(
            conn,
            order_id=order_id,
            qty=int(order.qty),
            price_cents=int(order.price_cents),
            filled_at=created_at,
        )
    return order_id
