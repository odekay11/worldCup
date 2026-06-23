from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, Protocol, TypedDict

import aiosqlite

from soccer_bot.persistence.writers import insert_fair_value


class ModelInputSnapshot(TypedDict):
    fixture_id: int
    home_team: str
    away_team: str
    home_elo: float
    away_elo: float
    home_form: float
    away_form: float
    timestamp: str


class MatchResultProbs(TypedDict):
    home: float
    draw: float
    away: float


class MatchResultPrediction(TypedDict):
    home: str
    draw: str
    away: str
    probs: MatchResultProbs
    inputs: ModelInputSnapshot


class MatchResultModel(Protocol):
    def predict(self, fixture_id: int) -> MatchResultPrediction: ...


_OUTCOMES = ("home", "draw", "away")


class FairValueRecorder:
    def __init__(
        self,
        conn: aiosqlite.Connection,
        *,
        now_provider: Callable[[], datetime] | None = None,
    ) -> None:
        self._conn = conn
        self._now = now_provider or (lambda: datetime.now(UTC))

    async def record(self, ticker: str, p_fair: float, inputs: dict[str, Any]) -> None:
        await insert_fair_value(
            self._conn,
            {
                "ticker": ticker,
                "p_fair": p_fair,
                "inputs_json": json.dumps(inputs),
                "created_at": self._now().isoformat(),
            },
        )

    async def record_batch(self, prediction: MatchResultPrediction) -> None:
        for outcome in _OUTCOMES:
            await self.record(
                prediction[outcome],
                prediction["probs"][outcome],
                prediction["inputs"],
            )
