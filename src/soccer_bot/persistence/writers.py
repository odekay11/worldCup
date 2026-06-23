from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

import aiosqlite


async def insert_market_snapshots(
    conn: aiosqlite.Connection, rows: Iterable[Mapping[str, Any]]
) -> None:
    payload = [
        (
            row["ticker"],
            row["seq"],
            row["book_json"],
            row["received_at"],
        )
        for row in rows
    ]
    if not payload:
        return

    await conn.executemany(
        """
        INSERT INTO market_snapshots (ticker, seq, book_json, received_at)
        VALUES (?, ?, ?, ?)
        """,
        payload,
    )
    await conn.commit()


async def insert_decision(conn: aiosqlite.Connection, row: Mapping[str, Any]) -> None:
    await conn.execute(
        """
        INSERT INTO decisions (strategy, ticker, action, reason_json, created_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        (
            row["strategy"],
            row["ticker"],
            row["action"],
            row["reason_json"],
            row["created_at"],
        ),
    )
    await conn.commit()


async def insert_order(conn: aiosqlite.Connection, row: Mapping[str, Any]) -> int:
    cursor = await conn.execute(
        """
        INSERT INTO orders (client_order_id, ticker, side, price_cents, qty, status, mode, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            row["client_order_id"],
            row["ticker"],
            row["side"],
            row["price_cents"],
            row["qty"],
            row["status"],
            row["mode"],
            row["created_at"],
        ),
    )
    await conn.commit()
    return int(cursor.lastrowid)


async def insert_fill(conn: aiosqlite.Connection, row: Mapping[str, Any]) -> None:
    await conn.execute(
        """
        INSERT INTO fills (order_id, qty, price_cents, filled_at)
        VALUES (?, ?, ?, ?)
        """,
        (
            row["order_id"],
            row["qty"],
            row["price_cents"],
            row["filled_at"],
        ),
    )
    await conn.commit()


async def insert_fair_value(conn: aiosqlite.Connection, row: Mapping[str, Any]) -> None:
    await conn.execute(
        """
        INSERT INTO fair_values (ticker, p_fair, inputs_json, created_at)
        VALUES (?, ?, ?, ?)
        """,
        (
            row["ticker"],
            row["p_fair"],
            row["inputs_json"],
            row["created_at"],
        ),
    )
    await conn.commit()


async def insert_resolution(conn: aiosqlite.Connection, row: Mapping[str, Any]) -> None:
    await conn.execute(
        """
        INSERT INTO resolutions (ticker, outcome, settled_at)
        VALUES (?, ?, ?)
        """,
        (
            row["ticker"],
            row["outcome"],
            row["settled_at"],
        ),
    )
    await conn.commit()
