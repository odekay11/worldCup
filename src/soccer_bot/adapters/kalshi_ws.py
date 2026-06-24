from __future__ import annotations

import asyncio
import base64
import json
import logging
import time
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any

from soccer_bot.config import Settings
from soccer_bot.market_data.orderbook import OrderBookStore

logger = logging.getLogger(__name__)

try:
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding
except Exception:  # pragma: no cover - dependency availability is environment-specific.
    hashes = None
    serialization = None
    padding = None

try:
    from websockets.asyncio.client import connect as ws_connect
    from websockets.exceptions import ConnectionClosed
except Exception:  # pragma: no cover - dependency availability is environment-specific.
    ws_connect = None

    class ConnectionClosed(Exception):
        pass


class KalshiWsClient:
    def __init__(self, settings: Settings, store: OrderBookStore | None = None) -> None:
        self._settings = settings
        self._store = store
        self._ws: Any | None = None
        self._subscribed_tickers: set[str] = set()
        self._subscription_sid: int | None = None
        self._command_id = 0
        self._closed = False
        self._last_seq_by_sid: dict[int, int] = {}

    async def connect(self) -> None:
        self._closed = False
        if self._ws is not None:
            return
        self._ws = await self._open_connection()

    async def subscribe_orderbook(self, tickers: list[str]) -> None:
        normalized_tickers = [ticker.strip() for ticker in tickers if ticker.strip()]
        if not normalized_tickers:
            return

        self._subscribed_tickers.update(normalized_tickers)
        await self._send(
            {
                "id": self._next_command_id(),
                "cmd": "subscribe",
                "params": {
                    "channels": ["orderbook_delta"],
                    "market_tickers": normalized_tickers,
                },
            }
        )

    async def recv_one(self, timeout: float = 10.0) -> dict[str, Any]:
        if self._ws is None:
            raise RuntimeError("WebSocket is not connected. Call connect() first.")

        try:
            raw = await asyncio.wait_for(self._ws.recv(), timeout=timeout)
        except ConnectionClosed:
            await self._reconnect()
            raw = await asyncio.wait_for(self._ws.recv(), timeout=timeout)

        message = self._normalize_message(raw)
        self._record_subscription_sid(message)
        msg_type = message["type"]

        if self._store is not None and msg_type in {"orderbook_snapshot", "orderbook_delta"}:
            if self._should_apply_orderbook_message(message):
                self._apply_store_message(message)
            else:
                await self._recover_orderbook_after_seq_gap(message)

        return message

    async def close(self) -> None:
        self._closed = True
        if self._ws is None:
            return
        await self._ws.close()
        self._ws = None

    async def _send(self, payload: dict[str, Any]) -> None:
        if self._ws is None:
            raise RuntimeError("WebSocket is not connected. Call connect() first.")
        await self._ws.send(json.dumps(payload))

    def _next_command_id(self) -> int:
        self._command_id += 1
        return self._command_id

    async def _reconnect(self) -> None:
        if self._closed:
            return

        if self._ws is not None:
            try:
                await self._ws.close()
            except Exception:
                pass
            self._ws = None

        self._subscription_sid = None
        self._last_seq_by_sid.clear()
        delay = 0.5
        for _ in range(5):
            try:
                self._ws = await self._open_connection()
                if self._subscribed_tickers:
                    await self.subscribe_orderbook(sorted(self._subscribed_tickers))
                    await self._request_snapshots(sorted(self._subscribed_tickers))
                return
            except Exception:
                await asyncio.sleep(delay)
                delay = min(delay * 2, 8.0)

        raise RuntimeError("Failed to reconnect to Kalshi WebSocket after retries.")

    async def _request_snapshots(self, tickers: list[str]) -> None:
        if self._subscription_sid is None:
            return
        await self._send(
            {
                "id": self._next_command_id(),
                "cmd": "update_subscription",
                "params": {
                    "sid": self._subscription_sid,
                    "action": "get_snapshot",
                    "market_tickers": tickers,
                },
            }
        )

    async def _open_connection(self) -> Any:
        if ws_connect is None:
            raise RuntimeError(
                "websockets dependency is required to use KalshiWsClient."
            )
        headers = self._auth_headers_for_ws()
        return await ws_connect(self._settings.kalshi_ws_url, additional_headers=headers)

    def _auth_headers_for_ws(self) -> dict[str, str]:
        timestamp_ms = str(int(time.time() * 1000))
        signature = self._sign_ws_request(timestamp_ms)
        return {
            "KALSHI-ACCESS-KEY": self._settings.kalshi_api_key_id,
            "KALSHI-ACCESS-SIGNATURE": signature,
            "KALSHI-ACCESS-TIMESTAMP": timestamp_ms,
        }

    def _sign_ws_request(self, timestamp_ms: str) -> str:
        if serialization is None or hashes is None or padding is None:
            raise RuntimeError(
                "cryptography dependency is required for Kalshi WebSocket auth."
            )

        key_path = Path(self._settings.kalshi_private_key_path).expanduser()
        if not key_path.is_absolute():
            key_path = Path.cwd() / key_path

        private_key = serialization.load_pem_private_key(
            key_path.read_bytes(),
            password=None,
        )
        payload = f"{timestamp_ms}GET/trade-api/ws/v2".encode("utf-8")
        signature_bytes = private_key.sign(
            payload,
            padding.PSS(mgf=padding.MGF1(hashes.SHA256()), salt_length=padding.PSS.MAX_LENGTH),
            hashes.SHA256(),
        )
        return base64.b64encode(signature_bytes).decode("utf-8")

    def _normalize_message(self, raw: Any) -> dict[str, Any]:
        parsed: Any = raw
        if isinstance(raw, bytes):
            parsed = raw.decode("utf-8")
        if isinstance(parsed, str):
            parsed = json.loads(parsed)

        if not isinstance(parsed, dict):
            return {"type": "unknown", "payload": parsed}

        msg_type = parsed.get("type") or parsed.get("channel") or parsed.get("event") or "unknown"
        normalized = dict(parsed)
        normalized["type"] = str(msg_type)
        return normalized

    def _record_subscription_sid(self, message: dict[str, Any]) -> None:
        if message.get("type") not in {"subscribed", "subscription"}:
            return

        sid = message.get("sid")
        if sid is None and isinstance(message.get("msg"), dict):
            sid = message["msg"].get("sid")
        if sid is None and isinstance(message.get("sids"), list) and message["sids"]:
            sid = message["sids"][0]
        if sid is None and isinstance(message.get("msg"), dict):
            sids = message["msg"].get("sids")
            if isinstance(sids, list) and sids:
                sid = sids[0]
        if sid is None:
            return

        self._subscription_sid = int(sid)

    def _should_apply_orderbook_message(self, message: dict[str, Any]) -> bool:
        """Kalshi orderbook seq is per subscription sid, not per market ticker."""
        sid_raw = message.get("sid")
        seq_raw = message.get("seq")
        if sid_raw is None or seq_raw is None:
            return True

        sid = int(sid_raw)
        seq = int(seq_raw)
        previous = self._last_seq_by_sid.get(sid)
        if previous is None:
            self._last_seq_by_sid[sid] = seq
            return True
        if seq == previous + 1:
            self._last_seq_by_sid[sid] = seq
            return True
        if seq <= previous:
            return False
        return False

    async def _recover_orderbook_after_seq_gap(self, message: dict[str, Any]) -> None:
        sid = message.get("sid")
        seq = message.get("seq")
        previous = self._last_seq_by_sid.get(int(sid)) if sid is not None else None
        logger.warning(
            "Orderbook sequence gap on sid=%s: expected %s, got %s; requesting snapshots.",
            sid,
            (previous + 1) if previous is not None else "?",
            seq,
        )
        if self._subscription_sid is not None and self._subscribed_tickers:
            await self._request_snapshots(sorted(self._subscribed_tickers))
        if sid is not None:
            self._last_seq_by_sid.pop(int(sid), None)

    def _apply_store_message(self, message: dict[str, Any]) -> None:
        msg_type = message.get("type")
        if msg_type == "orderbook_snapshot":
            self._store.apply_snapshot(self._to_store_snapshot(message))
        elif msg_type == "orderbook_delta":
            self._apply_store_delta(message)

    def _to_store_snapshot(self, message: dict[str, Any]) -> dict[str, Any]:
        body = message.get("msg")
        if not isinstance(body, dict):
            body = message

        ticker = body.get("ticker") or body.get("market_ticker")
        if ticker is None:
            raise ValueError("orderbook_snapshot is missing market_ticker/ticker")

        return {
            "type": "orderbook_snapshot",
            "ticker": str(ticker),
            "seq": int(message.get("seq", 0)),
            "yes": self._to_store_levels(body, "yes"),
            "no": self._to_store_levels(body, "no"),
        }

    def _apply_store_delta(self, message: dict[str, Any]) -> None:
        body = message.get("msg")
        if not isinstance(body, dict):
            body = message

        ticker = body.get("ticker") or body.get("market_ticker")
        if ticker is None:
            return

        delta_msg = self._to_store_delta(message, body, str(ticker))
        if delta_msg is not None:
            self._store.apply_delta(delta_msg)

    def _to_store_delta(
        self,
        message: dict[str, Any],
        body: dict[str, Any],
        ticker: str,
    ) -> dict[str, Any] | None:
        seq = int(message.get("seq", 0))
        if "yes" in body or "no" in body or "yes_dollars_fp" in body or "no_dollars_fp" in body:
            return {
                "type": "orderbook_delta",
                "ticker": ticker,
                "seq": seq,
                "yes": self._to_store_levels(body, "yes"),
                "no": self._to_store_levels(body, "no"),
            }

        side = str(body.get("side", "")).lower()
        if side not in {"yes", "no"}:
            return None

        price_raw = body.get("price")
        if price_raw is None:
            price_raw = body.get("price_dollars")
        if price_raw is None:
            return None
        price_cents = self._to_price_cents(price_raw)
        delta_raw = body.get("delta")
        if delta_raw is None:
            delta_raw = body.get("delta_fp")
        if delta_raw is None:
            return None
        delta_size = self._to_size(delta_raw)

        try:
            current_book = self._store.get(ticker)
        except KeyError:
            return None

        current_levels = current_book.yes_bids if side == "yes" else current_book.no_bids
        current_size = 0
        for level in current_levels:
            if level.price_cents == price_cents:
                current_size = level.size
                break

        next_size = current_size + delta_size
        update = [[price_cents, next_size]]
        return {
            "type": "orderbook_delta",
            "ticker": ticker,
            "seq": seq,
            "yes": update if side == "yes" else [],
            "no": update if side == "no" else [],
        }

    def _to_store_levels(self, body: dict[str, Any], side: str) -> list[list[int]]:
        levels = body.get(side)
        if isinstance(levels, list):
            return [
                [self._to_price_cents(price), self._to_size(size)]
                for price, size in self._iter_level_pairs(levels)
            ]

        dollars_key = f"{side}_dollars_fp"
        levels = body.get(dollars_key, [])
        if isinstance(levels, list):
            return [
                [self._to_price_cents(price), self._to_size(size)]
                for price, size in self._iter_level_pairs(levels)
            ]
        return []

    @staticmethod
    def _iter_level_pairs(levels: list[Any]) -> list[tuple[Any, Any]]:
        parsed: list[tuple[Any, Any]] = []
        for level in levels:
            if isinstance(level, dict):
                parsed.append((level.get("price"), level.get("size")))
            elif isinstance(level, (list, tuple)) and len(level) >= 2:
                parsed.append((level[0], level[1]))
        return parsed

    @staticmethod
    def _to_price_cents(price: Any) -> int:
        if price is None:
            return 0
        value = Decimal(str(price))
        if Decimal("0") <= value <= Decimal("1"):
            value = value * Decimal("100")
        return int(value.to_integral_value(rounding=ROUND_HALF_UP))

    @staticmethod
    def _to_size(size: Any) -> int:
        try:
            value = Decimal(str(size))
        except (InvalidOperation, TypeError, ValueError):
            return int(size)
        return int(value.to_integral_value(rounding=ROUND_HALF_UP))
