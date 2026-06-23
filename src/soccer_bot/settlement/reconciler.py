from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

import aiosqlite

from soccer_bot.risk.calendar import CapitalCalendar
from soccer_bot.settlement.tracker import TrackedPosition


@dataclass(frozen=True)
class ResolutionResult:
    ticker: str
    pnl_cents: int
    outcome: str
    settled_at: datetime


def resolve_match_1x2(home_goals: int, away_goals: int, ticker: str) -> str:
    del ticker
    if home_goals > away_goals:
        return "H"
    if home_goals < away_goals:
        return "A"
    return "D"


def settlement_pnl_cents(side: str, entry_price_cents: int, qty: int, won: bool) -> int:
    if won:
        return (100 - entry_price_cents) * qty
    return -entry_price_cents * qty


def _contract_outcome(ticker: str) -> str:
    suffix = ticker.rsplit("-", 1)[-1]
    if suffix not in {"H", "D", "A"}:
        raise ValueError(f"ticker must end with -H, -D, or -A: {ticker}")
    return suffix


def _position_won(side: str, contract_outcome: str, winning_outcome: str) -> bool:
    normalized_side = side.strip().lower()
    if normalized_side == "yes":
        return contract_outcome == winning_outcome
    if normalized_side == "no":
        return contract_outcome != winning_outcome
    raise ValueError("side must be 'yes' or 'no'")


class SettlementReconciler:
    """Books $1/$0 settlement P&L and frees locked capital on official results (FR-25)."""

    def __init__(self, calendar: CapitalCalendar | None = None) -> None:
        self._calendar = calendar

    def reconcile_position(
        self,
        tracked_pos: TrackedPosition,
        match_result: tuple[int, int],
        entry_price_cents: int,
        *,
        settled_at: datetime | None = None,
    ) -> ResolutionResult:
        home_goals, away_goals = match_result
        winning_outcome = resolve_match_1x2(
            home_goals,
            away_goals,
            tracked_pos.ticker,
        )
        contract_outcome = _contract_outcome(tracked_pos.ticker)
        won = _position_won(tracked_pos.side, contract_outcome, winning_outcome)
        pnl_cents = settlement_pnl_cents(
            tracked_pos.side,
            entry_price_cents,
            tracked_pos.qty,
            won,
        )
        when = settled_at or datetime.now(UTC)

        if self._calendar is not None:
            self._calendar.release_capital(tracked_pos.ticker)

        return ResolutionResult(
            ticker=tracked_pos.ticker,
            pnl_cents=pnl_cents,
            outcome=winning_outcome,
            settled_at=when,
        )

    def reconcile_all(
        self,
        positions: list[TrackedPosition],
        fixture_results: dict[int, tuple[int, int]],
        entry_prices: dict[str, int],
    ) -> list[ResolutionResult]:
        results: list[ResolutionResult] = []
        for tracked_pos in positions:
            if tracked_pos.fixture_id is None:
                raise ValueError(f"position {tracked_pos.ticker} has no fixture_id for settlement")
            match_result = fixture_results[tracked_pos.fixture_id]
            entry_price_cents = entry_prices[tracked_pos.ticker]
            results.append(
                self.reconcile_position(
                    tracked_pos,
                    match_result,
                    entry_price_cents,
                )
            )
        return results


async def persist_resolution(
    conn: aiosqlite.Connection,
    ticker: str,
    outcome: str,
    settled_at: str,
) -> None:
    await conn.execute(
        """
        INSERT INTO resolutions (ticker, outcome, settled_at)
        VALUES (?, ?, ?)
        """,
        (ticker, outcome, settled_at),
    )
    await conn.commit()
