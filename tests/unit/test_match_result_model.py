from __future__ import annotations

from pathlib import Path

import pytest

from soccer_bot.adapters.statsbomb_loader import load_xg_priors, seed_elo_ratings
from soccer_bot.strategies.probability.match_result import (
    FairValueInputs,
    MatchResultModel,
    MatchResultProbabilities,
    form_adjustment_from_standings,
    map_tickers_to_fair_values,
    parse_standings_form,
    poisson_1x2,
    ticker_outcome_suffix,
)
from soccer_bot.strategies.probability.registry import get_probability_model

FIXTURES_DIR = Path(__file__).resolve().parents[1] / "fixtures"
STATSBOMB_FIXTURE = FIXTURES_DIR / "statsbomb_sample.json"


def test_load_xg_priors_from_statsbomb_fixture() -> None:
    priors = load_xg_priors(STATSBOMB_FIXTURE)
    assert "England" in priors
    assert "USA" in priors
    assert priors["England"].xg_for > priors["USA"].xg_for


def test_seed_elo_ratings_ranks_teams_by_xg_strength() -> None:
    priors = load_xg_priors(STATSBOMB_FIXTURE)
    elos = seed_elo_ratings(priors)
    assert elos["England"] > elos["USA"]
    assert elos["France"] > elos["USA"]


def test_poisson_1x2_probabilities_sum_to_one() -> None:
    probs = poisson_1x2(1.5, 1.1)
    total = probs.home_win + probs.draw + probs.away_win
    assert total == pytest.approx(1.0, abs=1e-6)


def test_poisson_1x2_home_favorite_has_higher_home_win() -> None:
    balanced = poisson_1x2(1.3, 1.3)
    home_fav = poisson_1x2(2.0, 0.8)
    assert home_fav.home_win > balanced.home_win
    assert home_fav.away_win < balanced.away_win


def test_match_result_model_predict_is_deterministic() -> None:
    priors = load_xg_priors(STATSBOMB_FIXTURE)
    elos = seed_elo_ratings(priors)
    model = MatchResultModel(elos)
    first = model.predict("England", "USA")
    second = model.predict("England", "USA")
    assert first == second


def test_match_result_model_favors_stronger_team() -> None:
    priors = load_xg_priors(STATSBOMB_FIXTURE)
    elos = seed_elo_ratings(priors)
    model = MatchResultModel(elos)
    probs = model.predict("England", "USA")
    assert probs.home_win > probs.away_win


def test_form_adjustment_shifts_probabilities_toward_in_form_team() -> None:
    priors = load_xg_priors(STATSBOMB_FIXTURE)
    elos = seed_elo_ratings(priors)
    model = MatchResultModel(elos)
    baseline = model.predict("England", "USA")
    with_form = model.predict("England", "USA", home_form=0.15, away_form=-0.10)
    assert with_form.home_win > baseline.home_win
    assert with_form.away_win < baseline.away_win


def test_parse_standings_form_extracts_points_per_game() -> None:
    standings = {
        "response": [
            {
                "standings": [
                    [
                        {
                            "team": {"name": "England"},
                            "points": 6,
                            "all": {"played": 2},
                        },
                        {
                            "team": {"name": "USA"},
                            "points": 1,
                            "all": {"played": 2},
                        },
                    ]
                ]
            }
        ]
    }
    form = parse_standings_form(standings)
    assert form["England"] > form["USA"]


def test_form_adjustment_from_standings_is_bounded() -> None:
    form = {"England": 3.0, "USA": 1.0}
    adj = form_adjustment_from_standings(form, max_elo_adj=50.0)
    assert -50.0 <= adj["England"] <= 50.0
    assert -50.0 <= adj["USA"] <= 50.0
    assert adj["England"] > adj["USA"]


def test_ticker_outcome_suffix_parses_1x2_tickers() -> None:
    assert ticker_outcome_suffix("KXMATCH-USA-ENG-H") == "H"
    assert ticker_outcome_suffix("KXMATCH-USA-ENG-D") == "D"
    assert ticker_outcome_suffix("KXMATCH-USA-ENG-A") == "A"


def test_map_tickers_to_fair_values_maps_h_d_a() -> None:
    probs = MatchResultProbabilities(home_win=0.5, draw=0.25, away_win=0.25)
    tickers = [
        "KXMATCH-USA-ENG-H",
        "KXMATCH-USA-ENG-D",
        "KXMATCH-USA-ENG-A",
    ]
    fair = map_tickers_to_fair_values(tickers, probs)
    assert fair["KXMATCH-USA-ENG-H"] == pytest.approx(0.5)
    assert fair["KXMATCH-USA-ENG-D"] == pytest.approx(0.25)
    assert fair["KXMATCH-USA-ENG-A"] == pytest.approx(0.25)


def test_predict_1x2_returns_fair_value_inputs_snapshot() -> None:
    priors = load_xg_priors(STATSBOMB_FIXTURE)
    elos = seed_elo_ratings(priors)
    model = MatchResultModel(elos)
    result = model.predict_1x2(
        fixture_id=1234567,
        home_team="England",
        away_team="USA",
    )
    assert isinstance(result, FairValueInputs)
    assert result.fixture_id == 1234567
    assert result.probabilities.home_win + result.probabilities.draw + result.probabilities.away_win == pytest.approx(1.0)
    assert result.home_elo == elos["England"]
    assert result.away_elo == elos["USA"]


def test_registry_returns_match_result_model() -> None:
    priors = load_xg_priors(STATSBOMB_FIXTURE)
    elos = seed_elo_ratings(priors)
    model = get_probability_model("match_result", elo_ratings=elos)
    assert isinstance(model, MatchResultModel)
    probs = model.predict("England", "France")
    assert probs.home_win + probs.draw + probs.away_win == pytest.approx(1.0)


def test_unknown_team_uses_default_elo() -> None:
    priors = load_xg_priors(STATSBOMB_FIXTURE)
    elos = seed_elo_ratings(priors)
    model = MatchResultModel(elos)
    probs = model.predict("England", "Unknownland")
    assert probs.home_win > probs.away_win
