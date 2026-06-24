from __future__ import annotations

import json
from datetime import UTC, date, datetime
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from soccer_bot.adapters.soccer_feed import (
    ApiFootballClient,
    SoccerFixture,
    SoccerLiveResult,
    load_fixture_map,
)

FIXTURES_DIR = Path(__file__).resolve().parents[1] / "fixtures"


def _load_fixture(name: str) -> dict:
    return json.loads((FIXTURES_DIR / name).read_text(encoding="utf-8"))


def test_fetch_world_cup_fixtures_parses_kickoff() -> None:
    client = ApiFootballClient(api_key="test", league_id=1, season=2026)
    fixtures = client.parse_fixtures(_load_fixture("api_football_fixture.json"))
    assert fixtures[0].fixture_id == 1234567
    assert fixtures[0].kickoff_utc == datetime(2026, 6, 15, 18, 0, tzinfo=UTC)


def test_load_fixture_map_reads_yaml(tmp_path: Path) -> None:
    path = tmp_path / "fixture_map.yaml"
    path.write_text(
        """
1234567:
  - KXMATCH-USA-ENG-H
  - KXMATCH-USA-ENG-D
  - KXMATCH-USA-ENG-A
""".strip(),
        encoding="utf-8",
    )
    mapping = load_fixture_map(path)
    assert mapping[1234567] == [
        "KXMATCH-USA-ENG-H",
        "KXMATCH-USA-ENG-D",
        "KXMATCH-USA-ENG-A",
    ]


def test_client_tickers_for_fixture_uses_map() -> None:
    client = ApiFootballClient(
        api_key="test",
        league_id=1,
        season=2026,
        fixture_map_path=Path("config/fixture_map.yaml"),
    )
    assert client.tickers_for_fixture(1234567) == [
        "KXMATCH-USA-ENG-H",
        "KXMATCH-USA-ENG-D",
        "KXMATCH-USA-ENG-A",
    ]
    assert client.tickers_for_fixture(9999999) == []


@pytest.mark.asyncio
async def test_fetch_fixtures_calls_api_and_caches_daily() -> None:
    payload = _load_fixture("api_football_fixture.json")
    client = ApiFootballClient(api_key="test", league_id=1, season=2026)
    today = date(2026, 6, 15)

    mock_response = MagicMock()
    mock_response.raise_for_status = MagicMock()
    mock_response.json.return_value = payload

    mock_http = AsyncMock()
    mock_http.get.return_value = mock_response

    mock_client_ctx = AsyncMock()
    mock_client_ctx.__aenter__.return_value = mock_http
    mock_client_ctx.__aexit__.return_value = None

    with patch("soccer_bot.adapters.soccer_feed.httpx.AsyncClient", return_value=mock_client_ctx):
        first = await client.fetch_fixtures(today=today)
        second = await client.fetch_fixtures(today=today)

    assert len(first) == 2
    assert all(isinstance(item, SoccerFixture) for item in first)
    assert second == first
    mock_http.get.assert_called_once()


@pytest.mark.asyncio
async def test_fetch_standings_calls_api_and_caches_daily() -> None:
    payload = _load_fixture("api_football_standings.json")
    client = ApiFootballClient(api_key="test", league_id=1, season=2026)
    today = date(2026, 6, 15)

    mock_response = MagicMock()
    mock_response.raise_for_status = MagicMock()
    mock_response.json.return_value = payload

    mock_http = AsyncMock()
    mock_http.get.return_value = mock_response

    mock_client_ctx = AsyncMock()
    mock_client_ctx.__aenter__.return_value = mock_http
    mock_client_ctx.__aexit__.return_value = None

    with patch("soccer_bot.adapters.soccer_feed.httpx.AsyncClient", return_value=mock_client_ctx):
        first = await client.fetch_standings(today=today)
        second = await client.fetch_standings(today=today)

    assert first["response"][0]["standings"][0][0]["team"]["name"] == "England"
    assert second == first
    mock_http.get.assert_called_once()


@pytest.mark.asyncio
async def test_fetch_live_results_polls_at_interval() -> None:
    live_payload = {
        "response": [
            {
                "fixture": {
                    "id": 1234567,
                    "date": "2026-06-15T18:00:00+00:00",
                    "status": {"short": "2H", "long": "Second Half"},
                },
                "goals": {"home": 2, "away": 1},
            }
        ]
    }
    client = ApiFootballClient(api_key="test", league_id=1, season=2026, in_play_poll_seconds=60)

    mock_response = MagicMock()
    mock_response.raise_for_status = MagicMock()
    mock_response.json.return_value = live_payload

    mock_http = AsyncMock()
    mock_http.get.return_value = mock_response

    mock_client_ctx = AsyncMock()
    mock_client_ctx.__aenter__.return_value = mock_http
    mock_client_ctx.__aexit__.return_value = None

    monotonic_values = iter([100.0, 100.0, 161.0])

    with (
        patch("soccer_bot.adapters.soccer_feed.httpx.AsyncClient", return_value=mock_client_ctx),
        patch("soccer_bot.adapters.soccer_feed.time.monotonic", side_effect=monotonic_values),
    ):
        first = await client.fetch_live_results([1234567])
        second = await client.fetch_live_results([1234567])

    assert len(first) == 1
    assert first[0] == SoccerLiveResult(
        fixture_id=1234567,
        status="2H",
        home_goals=2,
        away_goals=1,
    )
    assert second == first
    mock_http.get.assert_called_once()
