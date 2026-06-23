from __future__ import annotations

from soccer_bot.config import Settings
from soccer_bot.execution.paper_broker import PaperBroker, PaperOrder


class ExecutionEngine:
    def __init__(self, settings: Settings, paper_broker: PaperBroker) -> None:
        self._settings = settings
        self._paper_broker = paper_broker

    async def place_limit(
        self,
        ticker: str,
        side: str,
        price_cents: int,
        qty: int,
        *,
        basket_id: str | None = None,
    ) -> PaperOrder:
        if self._settings.trading_mode == "paper":
            return await self._paper_broker.place_limit(
                ticker=ticker,
                side=side,
                price_cents=price_cents,
                qty=qty,
                basket_id=basket_id,
            )
        raise NotImplementedError("Live execution is not implemented yet.")
