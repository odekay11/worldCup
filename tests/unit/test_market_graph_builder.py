from __future__ import annotations

from soccer_bot.market_graph.builder import build_market_graph
from soccer_bot.market_graph.loader import load_market_graph


def test_builds_match_1x2_partition_from_kalshi_markets() -> None:
    markets = [
        {"ticker": "KXMATCH-USA-ENG-H", "event_ticker": "KXMATCH-USA-ENG-26", "title": "USA win"},
        {"ticker": "KXMATCH-USA-ENG-D", "event_ticker": "KXMATCH-USA-ENG-26", "title": "Draw"},
        {"ticker": "KXMATCH-USA-ENG-A", "event_ticker": "KXMATCH-USA-ENG-26", "title": "England win"},
    ]
    graph = build_market_graph(markets)
    assert len(graph.partition_sets) == 1
    assert len(graph.partition_sets[0].tickers) == 3


def test_builds_unconditional_advancement_edge_for_same_team() -> None:
    markets = [
        {"ticker": "KXWC26-USA-SF", "event_ticker": "KXWC26", "title": "USA Reach Semifinal"},
        {"ticker": "KXWC26-USA-FINAL", "event_ticker": "KXWC26", "title": "USA Reach Final"},
    ]
    graph = build_market_graph(markets)
    assert graph.implication_edges
    assert graph.implication_edges[0].narrow_ticker == "KXWC26-USA-FINAL"
    assert graph.implication_edges[0].broad_ticker == "KXWC26-USA-SF"
    assert graph.implication_edges[0].conditional is False


def test_loader_merges_yaml_overrides(tmp_path) -> None:
    markets = []
    overrides = tmp_path / "market_graph.yaml"
    overrides.write_text(
        """
partition_sets:
  - id: custom_partition
    contract_type: custom_type
    tickers:
      - KX-CUSTOM-1
      - KX-CUSTOM-2
implication_edges:
  - narrow_ticker: KX-NARROW
    broad_ticker: KX-BROAD
    conditional: true
""".strip(),
        encoding="utf-8",
    )

    graph = load_market_graph(markets, overrides_path=overrides)

    assert len(graph.partition_sets) == 1
    assert graph.partition_sets[0].id == "custom_partition"
    assert len(graph.implication_edges) == 1
    assert graph.implication_edges[0].conditional is True
