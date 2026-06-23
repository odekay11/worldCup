from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass
class _CapitalLock:
    amount_cents: int
    until: datetime


class CapitalCalendar:
    """Tracks capital locked per position until resolution time (FR-26)."""

    def __init__(self) -> None:
        self._locks: dict[str, _CapitalLock] = {}

    def lock_capital(self, ticker: str, amount_cents: int, until: datetime) -> None:
        self._locks[ticker] = _CapitalLock(amount_cents=amount_cents, until=until)

    def release_capital(self, ticker: str) -> int:
        lock = self._locks.pop(ticker, None)
        return lock.amount_cents if lock is not None else 0

    def deployed_capital(self) -> int:
        return sum(lock.amount_cents for lock in self._locks.values())

    def is_locked(self, ticker: str) -> bool:
        return ticker in self._locks
