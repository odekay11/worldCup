from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DEFAULT_ELO = 1500.0
ELO_PER_XG_DIFF = 120.0


@dataclass(frozen=True, slots=True)
class TeamXGPrior:
    team_name: str
    xg_for: float
    xg_against: float
    matches: int


def load_xg_priors(path: Path) -> dict[str, TeamXGPrior]:
    """Load offline StatsBomb-style xG summaries and aggregate per-team priors."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    matches = _extract_matches(raw)
    totals: dict[str, dict[str, float]] = {}

    for match in matches:
        home_team = str(match["home_team"])
        away_team = str(match["away_team"])
        home_xg = float(match["home_xg"])
        away_xg = float(match["away_xg"])

        _accumulate(totals, home_team, scored=home_xg, conceded=away_xg)
        _accumulate(totals, away_team, scored=away_xg, conceded=home_xg)

    return {
        team: TeamXGPrior(
            team_name=team,
            xg_for=stats["scored"] / stats["matches"],
            xg_against=stats["conceded"] / stats["matches"],
            matches=int(stats["matches"]),
        )
        for team, stats in totals.items()
    }


def seed_elo_ratings(
    priors: dict[str, TeamXGPrior],
    *,
    base_elo: float = DEFAULT_ELO,
    elo_per_xg_diff: float = ELO_PER_XG_DIFF,
) -> dict[str, float]:
    """Seed Elo ratings from per-team xG for/against averages."""
    if not priors:
        return {}

    league_xg_for = sum(prior.xg_for for prior in priors.values()) / len(priors)
    elos: dict[str, float] = {}
    for team, prior in priors.items():
        xg_diff = prior.xg_for - prior.xg_against
        league_diff = prior.xg_for - league_xg_for
        elos[team] = base_elo + elo_per_xg_diff * (0.6 * xg_diff + 0.4 * league_diff)
    return elos


def _extract_matches(raw: dict[str, Any]) -> list[dict[str, Any]]:
    matches = raw.get("matches")
    if isinstance(matches, list):
        return [match for match in matches if isinstance(match, dict)]
    return []


def _accumulate(
    totals: dict[str, dict[str, float]],
    team: str,
    *,
    scored: float,
    conceded: float,
) -> None:
    if team not in totals:
        totals[team] = {"scored": 0.0, "conceded": 0.0, "matches": 0.0}
    totals[team]["scored"] += scored
    totals[team]["conceded"] += conceded
    totals[team]["matches"] += 1.0
