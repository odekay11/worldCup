from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime

from soccer_bot.strategies.probability.match_result import (
    FairValueInputs,
    MatchResultModel as PoissonMatchResultModel,
    ticker_outcome_suffix,
)
from soccer_bot.strategies.probability.recorder import (
    MatchResultPrediction,
    ModelInputSnapshot,
)


@dataclass(frozen=True, slots=True)
class FixtureBinding:
    fixture_id: int
    home_team: str
    away_team: str
    tickers: tuple[str, str, str]

    @property
    def tickers_by_outcome(self) -> dict[str, str]:
        return tickers_by_outcome(list(self.tickers))


def tickers_by_outcome(tickers: list[str]) -> dict[str, str]:
    """Map Kalshi 1X2 tickers to recorder outcome keys home/draw/away."""
    suffix_to_key = {"H": "home", "D": "draw", "A": "away"}
    by_outcome: dict[str, str] = {}
    for ticker in tickers:
        key = suffix_to_key[ticker_outcome_suffix(ticker)]
        by_outcome[key] = ticker
    if set(by_outcome) != {"home", "draw", "away"}:
        raise ValueError("tickers must include one each of -H, -D, and -A suffixes")
    return by_outcome


def binding_from_fixture_map(
    fixture_id: int,
    tickers: list[str],
    *,
    home_team: str,
    away_team: str,
) -> FixtureBinding:
    ordered = tickers_by_outcome(tickers)
    return FixtureBinding(
        fixture_id=fixture_id,
        home_team=home_team,
        away_team=away_team,
        tickers=(ordered["home"], ordered["draw"], ordered["away"]),
    )


def fair_value_inputs_to_snapshot(
    inputs: FairValueInputs,
    *,
    timestamp: str,
) -> ModelInputSnapshot:
    return {
        "fixture_id": inputs.fixture_id,
        "home_team": inputs.home_team,
        "away_team": inputs.away_team,
        "home_elo": inputs.home_elo,
        "away_elo": inputs.away_elo,
        "home_form": inputs.home_form_adj,
        "away_form": inputs.away_form_adj,
        "timestamp": timestamp,
    }


def fair_value_inputs_to_prediction(
    inputs: FairValueInputs,
    tickers_by_outcome: Mapping[str, str],
    *,
    timestamp: str,
) -> MatchResultPrediction:
    snapshot = fair_value_inputs_to_snapshot(inputs, timestamp=timestamp)
    probs = inputs.probabilities
    return {
        "home": tickers_by_outcome["home"],
        "draw": tickers_by_outcome["draw"],
        "away": tickers_by_outcome["away"],
        "probs": {
            "home": probs.home_win,
            "draw": probs.draw,
            "away": probs.away_win,
        },
        "inputs": snapshot,
    }


class FixtureBoundMatchResultModel:
    """Adapts Task 18 Poisson model output to Task 19 recorder contract."""

    def __init__(
        self,
        model: PoissonMatchResultModel,
        bindings: Mapping[int, FixtureBinding],
        *,
        form_adjustments: Mapping[str, float] | None = None,
        now_provider: Callable[[], datetime] | None = None,
    ) -> None:
        self._model = model
        self._bindings = dict(bindings)
        self._form = dict(form_adjustments or {})
        self._now = now_provider or (lambda: datetime.now(UTC))

    def predict(self, fixture_id: int) -> MatchResultPrediction:
        binding = self._bindings.get(fixture_id)
        if binding is None:
            raise KeyError(f"no fixture binding for fixture_id={fixture_id}")

        inputs = self._model.predict_1x2(
            binding.fixture_id,
            binding.home_team,
            binding.away_team,
            home_form=self._form.get(binding.home_team, 0.0),
            away_form=self._form.get(binding.away_team, 0.0),
        )
        return fair_value_inputs_to_prediction(
            inputs,
            binding.tickers_by_outcome,
            timestamp=self._now().isoformat(),
        )
