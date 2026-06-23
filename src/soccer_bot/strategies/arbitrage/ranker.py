from __future__ import annotations

from collections.abc import Sequence

from soccer_bot.types import ArbOpportunity


def return_on_capital(opportunity: ArbOpportunity) -> float:
    return opportunity.return_on_capital


def rank_opportunities(opportunities: Sequence[ArbOpportunity]) -> list[ArbOpportunity]:
    return sorted(opportunities, key=return_on_capital, reverse=True)
