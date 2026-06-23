from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum


class Side(str, Enum):
    YES = "yes"
    NO = "no"


class OrderType(str, Enum):
    LIMIT = "limit"


@dataclass(frozen=True)
class PriceLevel:
    price_cents: int
    size: int


@dataclass(frozen=True)
class ArbLeg:
    ticker: str
    side: str
    price_cents: int


@dataclass(frozen=True)
class ArbOpportunity:
    kind: str
    source_id: str
    edge_cents: int
    capital_locked_cents: int
    max_qty: int
    legs: tuple[ArbLeg, ...]

    @property
    def return_on_capital(self) -> float:
        if self.capital_locked_cents <= 0:
            return 0.0
        return self.edge_cents / self.capital_locked_cents


@dataclass
class OrderBook:
    ticker: str
    yes_bids: list[PriceLevel] = field(default_factory=list)
    no_bids: list[PriceLevel] = field(default_factory=list)
    seq: int = 0
    updated_at: datetime | None = None

    @property
    def yes_ask(self) -> int | None:
        return (100 - self.no_bids[0].price_cents) if self.no_bids else None

    @property
    def no_ask(self) -> int | None:
        return (100 - self.yes_bids[0].price_cents) if self.yes_bids else None
