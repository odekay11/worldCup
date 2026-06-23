from __future__ import annotations

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    kalshi_api_key_id: str
    kalshi_private_key_path: str
    kalshi_env: str = "demo"
    api_football_key: str | None = None
    trading_mode: str = "paper"
    max_live_notional_usd: float = 200.0

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @property
    def is_demo(self) -> bool:
        return self.kalshi_env.strip().lower() == "demo"

    @property
    def kalshi_rest_base_url(self) -> str:
        if self.is_demo:
            return "https://demo-api.kalshi.co/trade-api/v2"
        return "https://api.elections.kalshi.com/trade-api/v2"

    @property
    def kalshi_ws_url(self) -> str:
        if self.is_demo:
            return "wss://demo-api.kalshi.co/trade-api/ws/v2"
        return "wss://api.elections.kalshi.com/trade-api/ws/v2"
