from __future__ import annotations

from dataclasses import dataclass


@dataclass(slots=True)
class PartitionSet:
    id: str
    contract_type: str
    tickers: list[str]


@dataclass(slots=True)
class ImplicationEdge:
    narrow_ticker: str
    broad_ticker: str
    conditional: bool = False


@dataclass(slots=True)
class MarketGraph:
    partition_sets: list[PartitionSet]
    implication_edges: list[ImplicationEdge]
