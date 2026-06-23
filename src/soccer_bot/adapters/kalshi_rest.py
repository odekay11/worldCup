from __future__ import annotations

import base64
import time
from pathlib import Path
from typing import Any

import httpx

from soccer_bot.config import Settings

try:
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding
except Exception:  # pragma: no cover - dependency availability is environment-specific.
    hashes = None
    serialization = None
    padding = None


async def list_open_markets(settings: Settings, *, timeout_sec: float = 10.0) -> list[dict[str, Any]]:
    """Fetch open markets from Kalshi REST and normalize key fields."""
    endpoint = f"{settings.kalshi_rest_base_url}/markets"
    headers = _auth_headers(settings, method="GET", request_path="/trade-api/v2/markets")

    async with httpx.AsyncClient(timeout=timeout_sec) as client:
        response = await client.get(endpoint, params={"status": "open"}, headers=headers)
        response.raise_for_status()
        payload = response.json()

    raw_markets = _extract_market_list(payload)
    normalized: list[dict[str, Any]] = []
    for market in raw_markets:
        if not isinstance(market, dict):
            continue
        normalized.append(
            {
                "ticker": market.get("ticker"),
                "event_ticker": market.get("event_ticker"),
                "status": market.get("status"),
                "title": market.get("title"),
                "kickoff_at": market.get("kickoff_at") or market.get("close_time"),
            }
        )
    return normalized


def _extract_market_list(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if not isinstance(payload, dict):
        return []
    markets = payload.get("markets")
    if isinstance(markets, list):
        return [item for item in markets if isinstance(item, dict)]
    data = payload.get("data")
    if isinstance(data, dict) and isinstance(data.get("markets"), list):
        return [item for item in data["markets"] if isinstance(item, dict)]
    return []


def _auth_headers(settings: Settings, *, method: str, request_path: str) -> dict[str, str]:
    timestamp_ms = str(int(time.time() * 1000))
    signature = _sign_rest_request(
        settings=settings,
        timestamp_ms=timestamp_ms,
        method=method,
        request_path=request_path,
    )
    return {
        "KALSHI-ACCESS-KEY": settings.kalshi_api_key_id,
        "KALSHI-ACCESS-SIGNATURE": signature,
        "KALSHI-ACCESS-TIMESTAMP": timestamp_ms,
    }


def _sign_rest_request(
    *,
    settings: Settings,
    timestamp_ms: str,
    method: str,
    request_path: str,
) -> str:
    if serialization is None or hashes is None or padding is None:
        raise RuntimeError("cryptography dependency is required for Kalshi REST auth.")

    key_path = Path(settings.kalshi_private_key_path).expanduser()
    if not key_path.is_absolute():
        key_path = Path.cwd() / key_path

    private_key = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
    payload = f"{timestamp_ms}{method.upper()}{request_path}".encode("utf-8")
    signature_bytes = private_key.sign(
        payload,
        padding.PSS(mgf=padding.MGF1(hashes.SHA256()), salt_length=padding.PSS.MAX_LENGTH),
        hashes.SHA256(),
    )
    return base64.b64encode(signature_bytes).decode("utf-8")
