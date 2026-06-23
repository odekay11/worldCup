from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from soccer_bot.adapters.statsbomb_loader import DEFAULT_ELO

HOME_ADVANTAGE_ELO = 65.0
ELO_GOAL_SCALE = 400.0
LEAGUE_AVG_GOALS = 1.35
MAX_GOALS = 10
FORM_ELO_SCALE = 80.0


@dataclass(frozen=True, slots=True)
class MatchResultProbabilities:
    home_win: float
    draw: float
    away_win: float


@dataclass(frozen=True, slots=True)
class FairValueInputs:
    fixture_id: int
    home_team: str
    away_team: str
    home_elo: float
    away_elo: float
    home_form_adj: float
    away_form_adj: float
    lambda_home: float
    lambda_away: float
    probabilities: MatchResultProbabilities


def poisson_pmf(goals: int, rate: float) -> float:
    return math.exp(-rate) * (rate**goals) / math.factorial(goals)


def poisson_1x2(
    lambda_home: float,
    lambda_away: float,
    *,
    max_goals: int = MAX_GOALS,
) -> MatchResultProbabilities:
    home_win = 0.0
    draw = 0.0
    away_win = 0.0

    for home_goals in range(max_goals + 1):
        p_home = poisson_pmf(home_goals, lambda_home)
        for away_goals in range(max_goals + 1):
            joint = p_home * poisson_pmf(away_goals, lambda_away)
            if home_goals > away_goals:
                home_win += joint
            elif home_goals == away_goals:
                draw += joint
            else:
                away_win += joint

    total = home_win + draw + away_win
    if total <= 0.0:
        return MatchResultProbabilities(home_win=1 / 3, draw=1 / 3, away_win=1 / 3)

    return MatchResultProbabilities(
        home_win=home_win / total,
        draw=draw / total,
        away_win=away_win / total,
    )


def expected_goals_from_elo(
    home_elo: float,
    away_elo: float,
    *,
    home_advantage_elo: float = HOME_ADVANTAGE_ELO,
    base_goals: float = LEAGUE_AVG_GOALS,
    scale: float = ELO_GOAL_SCALE,
) -> tuple[float, float]:
    elo_diff = (home_elo + home_advantage_elo) - away_elo
    lambda_home = base_goals * math.pow(10.0, elo_diff / scale)
    lambda_away = base_goals * math.pow(10.0, -elo_diff / scale)
    return lambda_home, lambda_away


def parse_standings_form(raw: dict[str, Any] | list[dict[str, Any]]) -> dict[str, float]:
    """Extract points-per-game by team name from API-Football standings JSON."""
    form: dict[str, float] = {}
    for group in _extract_standings_groups(raw):
        for row in group:
            if not isinstance(row, dict):
                continue
            team_obj = row.get("team")
            if not isinstance(team_obj, dict):
                continue
            team_name = team_obj.get("name")
            if not team_name:
                continue
            played = _standings_played(row)
            if played <= 0:
                continue
            points = float(row.get("points") or 0)
            form[str(team_name)] = points / played
    return form


def form_adjustment_from_standings(
    form: dict[str, float],
    *,
    max_elo_adj: float = 50.0,
    scale: float = FORM_ELO_SCALE,
) -> dict[str, float]:
    if not form:
        return {}
    avg_ppg = sum(form.values()) / len(form)
    adjustments: dict[str, float] = {}
    for team, ppg in form.items():
        raw_adj = (ppg - avg_ppg) * scale
        adjustments[team] = max(-max_elo_adj, min(max_elo_adj, raw_adj))
    return adjustments


def ticker_outcome_suffix(ticker: str) -> str:
    suffix = ticker.rsplit("-", 1)[-1]
    if suffix not in {"H", "D", "A"}:
        raise ValueError(f"ticker must end with -H, -D, or -A: {ticker}")
    return suffix


def map_tickers_to_fair_values(
    tickers: list[str],
    probabilities: MatchResultProbabilities,
) -> dict[str, float]:
    outcome_map = {
        "H": probabilities.home_win,
        "D": probabilities.draw,
        "A": probabilities.away_win,
    }
    return {ticker: outcome_map[ticker_outcome_suffix(ticker)] for ticker in tickers}


class MatchResultModel:
    """Poisson goals model driven by Elo ratings with optional form adjustments."""

    def __init__(
        self,
        elo_ratings: dict[str, float],
        *,
        default_elo: float = DEFAULT_ELO,
        home_advantage_elo: float = HOME_ADVANTAGE_ELO,
    ) -> None:
        self._elo_ratings = dict(elo_ratings)
        self._default_elo = default_elo
        self._home_advantage_elo = home_advantage_elo

    def team_elo(self, team: str) -> float:
        return self._elo_ratings.get(team, self._default_elo)

    def predict(
        self,
        home_team: str,
        away_team: str,
        *,
        home_form: float = 0.0,
        away_form: float = 0.0,
    ) -> MatchResultProbabilities:
        home_elo = self.team_elo(home_team) + home_form
        away_elo = self.team_elo(away_team) + away_form
        lambda_home, lambda_away = expected_goals_from_elo(
            home_elo,
            away_elo,
            home_advantage_elo=self._home_advantage_elo,
        )
        return poisson_1x2(lambda_home, lambda_away)

    def predict_1x2(
        self,
        fixture_id: int,
        home_team: str,
        away_team: str,
        *,
        home_form: float = 0.0,
        away_form: float = 0.0,
    ) -> FairValueInputs:
        home_elo = self.team_elo(home_team)
        away_elo = self.team_elo(away_team)
        adjusted_home = home_elo + home_form
        adjusted_away = away_elo + away_form
        lambda_home, lambda_away = expected_goals_from_elo(
            adjusted_home,
            adjusted_away,
            home_advantage_elo=self._home_advantage_elo,
        )
        probabilities = poisson_1x2(lambda_home, lambda_away)
        return FairValueInputs(
            fixture_id=fixture_id,
            home_team=home_team,
            away_team=away_team,
            home_elo=home_elo,
            away_elo=away_elo,
            home_form_adj=home_form,
            away_form_adj=away_form,
            lambda_home=lambda_home,
            lambda_away=lambda_away,
            probabilities=probabilities,
        )

    def fair_values_for_tickers(
        self,
        fixture_id: int,
        home_team: str,
        away_team: str,
        tickers: list[str],
        *,
        home_form: float = 0.0,
        away_form: float = 0.0,
    ) -> tuple[FairValueInputs, dict[str, float]]:
        inputs = self.predict_1x2(
            fixture_id,
            home_team,
            away_team,
            home_form=home_form,
            away_form=away_form,
        )
        return inputs, map_tickers_to_fair_values(tickers, inputs.probabilities)


def _extract_standings_groups(raw: dict[str, Any] | list[dict[str, Any]]) -> list[list[Any]]:
    if isinstance(raw, list):
        return [item for item in raw if isinstance(item, list)]

    response = raw.get("response")
    if not isinstance(response, list):
        return []

    groups: list[list[Any]] = []
    for entry in response:
        if not isinstance(entry, dict):
            continue
        standings = entry.get("standings")
        if isinstance(standings, list):
            for group in standings:
                if isinstance(group, list):
                    groups.append(group)
    return groups


def _standings_played(row: dict[str, Any]) -> int:
    all_stats = row.get("all")
    if isinstance(all_stats, dict):
        played = all_stats.get("played")
        if played is not None:
            try:
                return max(0, int(played))
            except (TypeError, ValueError):
                pass
    for key in ("played", "games"):
        value = row.get(key)
        if value is not None:
            try:
                return max(0, int(value))
            except (TypeError, ValueError):
                continue
    return 0
