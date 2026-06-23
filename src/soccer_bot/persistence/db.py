from __future__ import annotations

from pathlib import Path

import aiosqlite


async def init_db(db_path: Path) -> aiosqlite.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = await aiosqlite.connect(db_path)
    await conn.execute(
        """
        CREATE TABLE IF NOT EXISTS market_snapshots (
            id INTEGER PRIMARY KEY,
            ticker TEXT,
            seq INTEGER,
            book_json TEXT,
            received_at TEXT
        )
        """
    )
    await conn.execute(
        """
        CREATE TABLE IF NOT EXISTS decisions (
            id INTEGER PRIMARY KEY,
            strategy TEXT,
            ticker TEXT,
            action TEXT,
            reason_json TEXT,
            created_at TEXT
        )
        """
    )
    await conn.execute(
        """
        CREATE TABLE IF NOT EXISTS orders (
            id INTEGER PRIMARY KEY,
            client_order_id TEXT UNIQUE,
            ticker TEXT,
            side TEXT,
            price_cents INTEGER,
            qty INTEGER,
            status TEXT,
            mode TEXT,
            created_at TEXT
        )
        """
    )
    await conn.execute(
        """
        CREATE TABLE IF NOT EXISTS fills (
            id INTEGER PRIMARY KEY,
            order_id INTEGER,
            qty INTEGER,
            price_cents INTEGER,
            filled_at TEXT
        )
        """
    )
    await conn.execute(
        """
        CREATE TABLE IF NOT EXISTS fair_values (
            id INTEGER PRIMARY KEY,
            ticker TEXT,
            p_fair REAL,
            inputs_json TEXT,
            created_at TEXT
        )
        """
    )
    await conn.execute(
        """
        CREATE TABLE IF NOT EXISTS resolutions (
            id INTEGER PRIMARY KEY,
            ticker TEXT,
            outcome TEXT,
            settled_at TEXT
        )
        """
    )
    await conn.commit()
    return conn
