import pytest


@pytest.mark.asyncio
async def test_init_schema_creates_tables(tmp_path):
    from soccer_bot.persistence.db import init_db

    db_path = tmp_path / "bot.db"
    conn = await init_db(db_path)

    try:
        cursor = await conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"
        )
        rows = await cursor.fetchall()
        table_names = {row[0] for row in rows}
    finally:
        await conn.close()

    assert {
        "decisions",
        "fair_values",
        "fills",
        "market_snapshots",
        "orders",
        "resolutions",
    }.issubset(table_names)


@pytest.mark.asyncio
async def test_insert_order_and_fill_round_trip(tmp_path):
    from soccer_bot.persistence.db import init_db
    from soccer_bot.persistence.writers import insert_fill, insert_order

    db_path = tmp_path / "bot.db"
    conn = await init_db(db_path)

    try:
        order_id = await insert_order(
            conn,
            {
                "client_order_id": "order-1",
                "ticker": "KXMATCH-TEST",
                "side": "yes",
                "price_cents": 54,
                "qty": 10,
                "status": "open",
                "mode": "paper",
                "created_at": "2026-06-22T18:00:00Z",
            },
        )
        await insert_fill(
            conn,
            {
                "order_id": order_id,
                "qty": 4,
                "price_cents": 53,
                "filled_at": "2026-06-22T18:00:02Z",
            },
        )

        order_cursor = await conn.execute(
            "SELECT client_order_id, ticker, side, price_cents, qty, status, mode, created_at "
            "FROM orders WHERE id = ?",
            (order_id,),
        )
        order_row = await order_cursor.fetchone()

        fill_cursor = await conn.execute(
            "SELECT order_id, qty, price_cents, filled_at FROM fills WHERE order_id = ?",
            (order_id,),
        )
        fill_row = await fill_cursor.fetchone()
    finally:
        await conn.close()

    assert order_row == (
        "order-1",
        "KXMATCH-TEST",
        "yes",
        54,
        10,
        "open",
        "paper",
        "2026-06-22T18:00:00Z",
    )
    assert fill_row == (order_id, 4, 53, "2026-06-22T18:00:02Z")
