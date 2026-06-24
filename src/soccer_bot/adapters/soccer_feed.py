from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import httpx
import yaml

API_FOOTBALL_BASE_URL = "https://v3.football.api-sports.io"


@dataclass(frozen=True, slots=True)
class SoccerFixture:
    fixture_id: int
    kickoff_utc: datetime


@dataclass(frozen=True, slots=True)
class SoccerLiveResult:
    fixture_id: int
    status: str
    home_goals: int | None
    away_goals: int | None


def _fixture_tickers_from_entry(entry: Any) -> list[str] | None:
    if isinstance(entry, list):
        tickers_raw = entry
    elif isinstance(entry, dict):
        nested = entry.get("tickers")
        if isinstance(nested, list):
            tickers_raw = nested
        else:
            return None
    else:
        return None
    tickers = [str(ticker).strip() for ticker in tickers_raw if str(ticker).strip()]
    return tickers or None


def load_fixture_map(path: Path) -> dict[int, list[str]]:
    """Load fixture_id → Kalshi ticker list mapping from YAML."""
    if not path.exists():
        return {}

    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        return {}

    mapping: dict[int, list[str]] = {}
    for key, entry in raw.items():
        try:
            fixture_id = int(key)
        except (TypeError, ValueError):
            continue
        tickers = _fixture_tickers_from_entry(entry)
        if tickers:
            mapping[fixture_id] = tickers
    return mapping


def load_fixture_bindings(path: Path) -> dict[int, Any]:
    """Load fixture_id → FixtureBinding from extended YAML schema."""
    from soccer_bot.strategies.probability.adapter import binding_from_fixture_map

    if not path.exists():
        return {}

    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        return {}

    bindings: dict[int, Any] = {}
    for key, entry in raw.items():
        if not isinstance(entry, dict):
            continue
        home_team = entry.get("home_team")
        away_team = entry.get("away_team")
        tickers = _fixture_tickers_from_entry(entry)
        if not home_team or not away_team or not tickers:
            continue
        try:
            fixture_id = int(key)
        except (TypeError, ValueError):
            continue
        bindings[fixture_id] = binding_from_fixture_map(
            fixture_id,
            tickers,
            home_team=str(home_team),
            away_team=str(away_team),
        )
    return bindings


class ApiFootballClient:
    """API-Football v3 client with cached daily fixtures and in-play polling."""

    def __init__(
        self,
        api_key: str,
        *,
        league_id: int = 1,
        season: int = 2026,
        in_play_poll_seconds: int = 60,
        fixture_map_path: Path | None = None,
        base_url: str = API_FOOTBALL_BASE_URL,
        timeout_sec: float = 10.0,
    ) -> None:
        self.api_key = api_key
        self.league_id = league_id
        self.season = season
        self.in_play_poll_seconds = in_play_poll_seconds
        self.fixture_map_path = (
            fixture_map_path if fixture_map_path is not None else Path("config/fixture_map.yaml")
        )
        self.base_url = base_url.rstrip("/")
        self.timeout_sec = timeout_sec

        self._fixtures_cache: list[SoccerFixture] | None = None
        self._fixtures_cache_date: date | None = None
        self._standings_cache: dict[str, Any] | None = None
        self._standings_cache_date: date | None = None
        self._live_cache: dict[int, SoccerLiveResult] = {}
        self._last_live_poll_monotonic: float | None = None
        self._fixture_map: dict[int, list[str]] | None = None

    def parse_fixtures(self, raw: dict[str, Any] | list[dict[str, Any]]) -> list[SoccerFixture]:
        """Parse API-Football fixtures response JSON into SoccerFixture objects."""
        entries = _extract_fixture_entries(raw)
        fixtures: list[SoccerFixture] = []
        for entry in entries:
            fixture = entry.get("fixture")
            if not isinstance(fixture, dict):
                continue
            fixture_id = fixture.get("id")
            kickoff_raw = fixture.get("date")
            if fixture_id is None or not kickoff_raw:
                continue
            kickoff_utc = _parse_kickoff(str(kickoff_raw))
            fixtures.append(SoccerFixture(fixture_id=int(fixture_id), kickoff_utc=kickoff_utc))
        return fixtures

    def parse_live_results(self, raw: dict[str, Any] | list[dict[str, Any]]) -> list[SoccerLiveResult]:
        """Parse API-Football live fixture response JSON into SoccerLiveResult objects."""
        entries = _extract_fixture_entries(raw)
        results: list[SoccerLiveResult] = []
        for entry in entries:
            fixture = entry.get("fixture")
            goals = entry.get("goals")
            if not isinstance(fixture, dict):
                continue
            fixture_id = fixture.get("id")
            if fixture_id is None:
                continue
            status_obj = fixture.get("status")
            status = "NS"
            if isinstance(status_obj, dict):
                status = str(status_obj.get("short") or status_obj.get("long") or status)
            home_goals: int | None = None
            away_goals: int | None = None
            if isinstance(goals, dict):
                home_goals = _parse_goal(goals.get("home"))
                away_goals = _parse_goal(goals.get("away"))
            results.append(
                SoccerLiveResult(
                    fixture_id=int(fixture_id),
                    status=status,
                    home_goals=home_goals,
                    away_goals=away_goals,
                )
            )
        return results

    def tickers_for_fixture(self, fixture_id: int) -> list[str]:
        """Return Kalshi tickers mapped to a fixture_id via fixture_map.yaml."""
        if self._fixture_map is None:
            self._fixture_map = load_fixture_map(self.fixture_map_path)
        return list(self._fixture_map.get(fixture_id, []))

    async def fetch_standings(
        self,
        *,
        today: date | None = None,
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        """Fetch league standings for the season; cache results for the calendar day."""
        cache_date = today or date.today()
        if (
            not force_refresh
            and self._standings_cache is not None
            and self._standings_cache_date == cache_date
        ):
            return dict(self._standings_cache)

        payload = await self._get(
            "/standings",
            params={"league": self.league_id, "season": self.season},
        )
        self._standings_cache = payload
        self._standings_cache_date = cache_date
        return dict(payload)

    async def fetch_fixtures(self, *, today: date | None = None, force_refresh: bool = False) -> list[SoccerFixture]:
        """Fetch league fixtures for the season; cache results for the calendar day."""
        cache_date = today or date.today()
        if (
            not force_refresh
            and self._fixtures_cache is not None
            and self._fixtures_cache_date == cache_date
        ):
            return list(self._fixtures_cache)

        payload = await self._get(
            "/fixtures",
            params={"league": self.league_id, "season": self.season},
        )
        fixtures = self.parse_fixtures(payload)
        self._fixtures_cache = fixtures
        self._fixtures_cache_date = cache_date
        return list(fixtures)

    async def fetch_live_results(self, fixture_ids: list[int]) -> list[SoccerLiveResult]:
        """Poll in-play results for fixture IDs, respecting in_play_poll_seconds."""
        if not fixture_ids:
            return []

        now = time.monotonic()
        if (
            self._last_live_poll_monotonic is not None
            and (now - self._last_live_poll_monotonic) < self.in_play_poll_seconds
            and all(fixture_id in self._live_cache for fixture_id in fixture_ids)
        ):
            return [self._live_cache[fixture_id] for fixture_id in fixture_ids]

        payload = await self._get(
            "/fixtures",
            params={"ids": "-".join(str(fixture_id) for fixture_id in fixture_ids)},
        )
        results = self.parse_live_results(payload)
        for result in results:
            self._live_cache[result.fixture_id] = result
        self._last_live_poll_monotonic = now
        return [self._live_cache[fixture_id] for fixture_id in fixture_ids if fixture_id in self._live_cache]

    async def _get(self, path: str, *, params: dict[str, Any]) -> dict[str, Any]:
        headers = {"x-apisports-key": self.api_key}
        async with httpx.AsyncClient(timeout=self.timeout_sec) as client:
            response = await client.get(f"{self.base_url}{path}", params=params, headers=headers)
            response.raise_for_status()
            payload = response.json()
        if not isinstance(payload, dict):
            return {}
        return payload


def _extract_fixture_entries(raw: dict[str, Any] | list[dict[str, Any]]) -> list[dict[str, Any]]:
    if isinstance(raw, list):
        return [item for item in raw if isinstance(item, dict)]
    response = raw.get("response")
    if isinstance(response, list):
        return [item for item in response if isinstance(item, dict)]
    return []


def _parse_kickoff(value: str) -> datetime:
    normalized = value.replace("Z", "+00:00")
    parsed = datetime.fromisoformat(normalized)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _parse_goal(value: Any) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
