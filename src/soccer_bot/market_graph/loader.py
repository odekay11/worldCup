from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from soccer_bot.market_graph.builder import build_market_graph
from soccer_bot.market_graph.models import ImplicationEdge, MarketGraph, PartitionSet


def load_market_graph(markets: list[dict[str, Any]], overrides_path: Path | None = None) -> MarketGraph:
    base_graph = build_market_graph(markets)
    path = overrides_path if overrides_path is not None else Path("config/market_graph.yaml")
    if not path.exists():
        return base_graph

    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    override_partitions = _parse_partition_overrides(raw.get("partition_sets", []))
    override_edges = _parse_edge_overrides(raw.get("implication_edges", []))

    merged_partitions = _merge_partition_sets(base_graph.partition_sets, override_partitions)
    merged_edges = _merge_implication_edges(base_graph.implication_edges, override_edges)
    return MarketGraph(partition_sets=merged_partitions, implication_edges=merged_edges)


def _parse_partition_overrides(raw_partition_sets: Any) -> list[PartitionSet]:
    if not isinstance(raw_partition_sets, list):
        return []

    partitions: list[PartitionSet] = []
    for item in raw_partition_sets:
        if not isinstance(item, dict):
            continue
        partition_id = str(item.get("id", "")).strip()
        contract_type = str(item.get("contract_type", "")).strip()
        tickers_raw = item.get("tickers", [])
        if not partition_id or not contract_type or not isinstance(tickers_raw, list):
            continue
        tickers = [str(ticker).strip() for ticker in tickers_raw if str(ticker).strip()]
        if not tickers:
            continue
        partitions.append(PartitionSet(id=partition_id, contract_type=contract_type, tickers=tickers))
    return partitions


def _parse_edge_overrides(raw_edges: Any) -> list[ImplicationEdge]:
    if not isinstance(raw_edges, list):
        return []

    edges: list[ImplicationEdge] = []
    for item in raw_edges:
        if not isinstance(item, dict):
            continue
        narrow_ticker = str(item.get("narrow_ticker", "")).strip()
        broad_ticker = str(item.get("broad_ticker", "")).strip()
        if not narrow_ticker or not broad_ticker:
            continue
        conditional = bool(item.get("conditional", False))
        edges.append(
            ImplicationEdge(
                narrow_ticker=narrow_ticker,
                broad_ticker=broad_ticker,
                conditional=conditional,
            )
        )
    return edges


def _merge_partition_sets(base: list[PartitionSet], overrides: list[PartitionSet]) -> list[PartitionSet]:
    merged = list(base)
    seen = {partition.id for partition in base}
    for partition in overrides:
        if partition.id in seen:
            continue
        merged.append(partition)
        seen.add(partition.id)
    return merged


def _merge_implication_edges(base: list[ImplicationEdge], overrides: list[ImplicationEdge]) -> list[ImplicationEdge]:
    merged = list(base)
    seen = {(edge.narrow_ticker, edge.broad_ticker, edge.conditional) for edge in base}
    for edge in overrides:
        edge_key = (edge.narrow_ticker, edge.broad_ticker, edge.conditional)
        if edge_key in seen:
            continue
        merged.append(edge)
        seen.add(edge_key)
    return merged
