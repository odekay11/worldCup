# Soccer Prediction-Market Trading Bot — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a headless Kalshi soccer trading bot with shared paper/live execution, arbitrage and probability strategy tracks, risk controls, persistence, and a monitoring dashboard — validated through forward paper trading before a small live pilot.

**Architecture:** Single Python 3.12+ asyncio process with layered modules: Kalshi adapters (WebSocket order books + REST orders) feed a normalized `MarketState`; strategies emit `TradeIntent`s; a shared `ExecutionEngine` routes to `PaperBroker` or `LiveBroker`; `RiskManager` gates every intent; SQLite persists snapshots, decisions, orders, and resolutions. World Cup contract relationships live in a declarative `MarketGraph` consumed by the constraint engine.

**Tech Stack:** Python 3.12+, `kalshi-sdk` (REST + async WebSocket), `pydantic`/`pydantic-settings`, `sqlite3` + `aiosqlite` (Postgres optional before live), `pytest` + `pytest-asyncio`, `streamlit` (operator dashboard), `httpx` (API-Football), `structlog`, **Azure VM** (Ubuntu 22.04, systemd services).

---

## Operator decisions (locked)

| Decision | Value |
|---|---|
| Jurisdiction | Not Nevada — RC-1 cleared pending Kalshi account state check |
| Kalshi | Funded account with API keys (demo + production) |
| `constraint_engine` | **Build in-repo** — `src/soccer_bot/constraint_engine/` |
| Soccer data | **API-Football Pro ($19/mo)** for live schedule/results/settlement; **StatsBomb Open Data (free)** for offline xG priors (Phase 3) |
| Hosting | **Azure VM** — bot + dashboard as systemd units |
| Dashboard | Streamlit |
| Live pilot cap | **10% of balance = $200** on $2,000 starting capital |
| Git | **`kalshiBot` is its own repository** — `git init` only inside this directory |
| Execution priority | **Arbitrage-first** — Phases 0–1 before probability (Phase 3) |

---

## Go-live gate thresholds (what these mean)

**Gate thresholds** are fixed pass/fail checks you run before risking real money. The PRD requires setting them before paper trading and **not changing them afterward**, so you cannot retroactively lower the bar.

| Gate | Plain English | Fixed threshold |
|---|---|---|
| AC-1 | Enough paper history | Arb: ≥ 20 resolved baskets; Prob: ≥ 50 resolved markets |
| AC-2 | Forecasts are calibrated | Brier < 0.22 on holdout resolved markets |
| AC-3 | Arb execution works | Net-of-fee P&L > $0; fill ratio ≥ 70%; unwind tested |
| AC-4 | Paper matches live | Reconciliation within $5 or 2% on $200 pilot |
| AC-5 | Safety stops work | Kill switch, daily loss, drawdown halt verified |
| AC-6 | Drawdown cap | Max 15% peak-to-trough on deployed capital |
| AC-7 | Pilot size | Max $200 deployed until AC-4 passes |

Gate evaluator: `scripts/evaluate_gates.py` reads `config/gates.yaml` (immutable after paper start).

---

## Arbitrage-first (what this means)

**Arbitrage-first** means we ship and validate the **arbitrage track in paper** (Phases 0–1) **before** building the probability track (Phase 3).

Why:

1. **Faster path to proof** — arb needs order books + constraint logic, not soccer models.
2. **Validates execution plumbing** — multi-leg baskets, partial fills, unwind, fees — under real World Cup liquidity.
3. **Calendar pressure** — group stage is active now; probability needs weeks of resolved markets for calibration.
4. **Independent tracks** — probability can run in parallel once settlement (Phase 2) exists, but **live go-live requires arb gates first**.

Probability track paper trading starts Phase 3; live probability trading only after AC-2 passes in addition to arb gates.

---

## Soccer data provider (recommendation → decision)

| Provider | Role | Cost | Why |
|---|---|---|---|
| **API-Football** (api-football.com) | Live fixtures, results, standings, lineups for World Cup `league=1&season=2026` | Free tier 100 req/day (dev only); **Pro $19/mo** for production | Official results for settlement (FR-25); Kalshi resolves on real-world outcomes — you need a reliable live feed |
| **StatsBomb Open Data** | Historical event/xG data for Elo and Poisson priors | Free (offline JSON) | No live API; use for Phase 3 model seeding and calibration backfill, not settlement |

**Not recommended for Phase 1:** StatsBomb alone (no live results), football-data.org free tier (no live scores on free plan).

Polling budget (Pro): cache fixtures daily; poll results every 60s only for in-play subscribed fixtures (~10–15 req/hr on match days).

---

## Market discovery rules

Kalshi soccer markets are discovered via REST `markets.list` filtered by:

```python
SOCCER_EVENT_PREFIXES = ("KXWC26", "KXWC", "KXMATCH", "KXWCMATCH", "KXGROUP", "KXWCGRP")
```

Contract type inferred from ticker suffix / market metadata:

| Tag | Examples | Constraint use |
|---|---|---|
| `match_1x2` | Home / Draw / Away on same fixture | Partition set (3 outcomes) |
| `group_winner` | One market per team per group | Partition set per group |
| `tournament_winner` | 48 team markets | Partition set (mutually exclusive) |
| `advance_stage` | "Reach QF", "Reach Final" | Implication edges (monotone depth) |
| `total_goals`, `btts` | O/U, both teams score | Probability track only (Phase 3) |

**Tiered WebSocket subscription:** Tier 1 = matches kicking off within 24h + open positions; Tier 2 = same-day matches; Tier 3 = all other open soccer markets. Max 50 concurrent Tier-1 tickers to stay within feed throughput.

---

## Paper fill model specification

Two models; both must be tested before trusting AC-3:

| Model | Behavior | Use |
|---|---|---|
| `touch_cross` | Maker limit fills when price crosses our limit (optimistic) | Fast iteration in Phase 1 |
| `queue_aware` | Fill probability = `min(1, our_size / (size_at_price + our_size))` per level; requires estimated queue from book depth | **Required for go-live gate** |

Sensitivity: `evaluate_gates.py --fill-model queue_aware` must pass AC-3 before live pilot.

Config (`config/default.yaml`):

```yaml
paper:
  fill_model: queue_aware  # switch to touch_cross for debugging only
  partial_basket_timeout_sec: 30
execution:
  default_order_mode: maker
  taker_slippage_cap_cents: 5
```

---

## Risk policy defaults

```yaml
risk:
  starting_capital_usd: 2000
  max_single_market_usd: 100        # 5% of balance
  max_portfolio_deployed_usd: 1600  # 80% of balance
  max_cluster_usd: 300              # e.g. one World Cup group
  max_long_dated_pct: 0.40          # RC-5: >7 days to resolution
  daily_loss_halt_usd: 100          # 5% of balance
  drawdown_halt_pct: 0.15           # AC-6
  kelly_fraction: 0.25              # quarter-Kelly default
  live_pilot_max_usd: 200           # AC-7: 10%
kill_switch:
  flatten_on_trigger: true
  max_unwind_slippage_cents: 5
  hold_if_slippage_exceeded: true
strategies:
  arbitrage: true
  probability: false                # enable in Phase 3
hibernate:
  auto_after: "2026-07-20"          # stop strategies, keep dashboard
```

---

## Scope and plan split

The PRD spans six independent subsystems. This document is the **master plan**. Implement in order; each phase produces runnable, testable software.

| Phase | Focus | PRD mapping | Separate plan? |
|---|---|---|---|
| 0 | Foundation: connectivity, market data, persistence, paper shell | FR-1/2, FR-32/36, NFR-1/5/6 | Tasks 1–8, 5b |
| 1 | **Arbitrage-first MVP** — constraint engine + multi-leg execution | FR-11–15, FR-20–23 | Tasks 9–14, 7b |
| 2 | Resolution data + settlement (API-Football) | FR-5/7, FR-25–27 | Tasks 15–17 |
| 3 | Probability track + calibration (StatsBomb priors) | FR-8–10, FR-16 | Tasks 18–21 |
| 4 | Risk, gates, dashboard, Azure deploy, live pilot ($200) | FR-28–35, AC-1–7 | Tasks 22–28 |

---

## Target file structure

```
kalshiBot/
├── pyproject.toml
├── .env.example
├── config/
│   ├── default.yaml              # risk limits, strategy toggles, fill model
│   ├── gates.yaml                # AC-1–7 thresholds (immutable after paper start)
│   └── market_graph.yaml         # manual overrides only; auto-built by Task 5b
├── deploy/azure/
│   ├── setup-vm.sh               # Ubuntu 22.04, Python, systemd
│   ├── soccer-bot.service        # bot process
│   └── soccer-dashboard.service  # streamlit
├── src/soccer_bot/
│   ├── __init__.py
│   ├── main.py                   # asyncio entrypoint, wires components
│   ├── config.py                 # pydantic-settings loader
│   ├── types.py                  # OrderBook, TradeIntent, Position, etc.
│   ├── adapters/
│   │   ├── kalshi_ws.py          # WebSocket client, snapshot/delta apply
│   │   ├── kalshi_rest.py        # orders, positions, markets REST
│   │   ├── soccer_feed.py        # API-Football client (fixtures, results, standings)
│   │   └── statsbomb_loader.py   # offline xG priors for probability track
│   ├── market_data/
│   │   ├── orderbook.py          # in-memory book + seq-gap detection
│   │   └── subscription.py       # tiered soccer market discovery + subscribe set
│   ├── constraint_engine/        # built in-repo (PRD §13)
│   │   ├── complementary.py
│   │   ├── partition.py
│   │   ├── implication.py
│   │   └── fees_integration.py
│   ├── market_graph/
│   │   ├── builder.py            # auto-build from Kalshi metadata (Task 5b)
│   │   ├── loader.py             # YAML overrides → MarketGraph
│   │   └── models.py             # PartitionSet, ImplicationEdge
│   ├── strategies/
│   │   ├── base.py               # Strategy protocol
│   │   ├── arbitrage/
│   │   │   ├── detector.py       # wraps constraint_engine → ArbOpportunity
│   │   │   └── ranker.py
│   │   └── probability/
│   │       ├── match_result.py   # Poisson / Elo baseline
│   │       └── registry.py
│   ├── execution/
│   │   ├── engine.py             # shared path paper/live
│   │   ├── paper_broker.py       # touch_cross + queue_aware fill models
│   │   ├── live_broker.py        # kalshi-sdk order placement
│   │   ├── basket.py             # multi-leg coordinator
│   │   └── unwind.py             # partial-fill flatten policy
│   ├── risk/
│   │   ├── manager.py            # pre-trade checks
│   │   ├── calendar.py           # capital lockup by resolution date
│   │   └── kill_switch.py
│   ├── settlement/
│   │   ├── tracker.py            # position → resolution mapping
│   │   └── reconciler.py         # official result → P&L
│   ├── persistence/
│   │   ├── db.py                 # schema + migrations
│   │   └── writers.py            # async batch inserts
│   ├── fees.py                   # Kalshi fee curve
│   └── calibration/
│       └── metrics.py            # Brier, log loss, reliability bins
├── dashboard/
│   └── app.py                    # Streamlit monitoring UI
└── tests/
    ├── conftest.py
    ├── unit/
    ├── integration/
    └── fixtures/                 # recorded WS snapshots
```

---

## Phase 0 — Foundation

### Task 1: Project scaffold

**Files:**
- Create: `pyproject.toml`, `src/soccer_bot/__init__.py`, `tests/conftest.py`, `.env.example`, `.gitignore`

- [ ] **Step 1: Write the failing test**

```python
# tests/unit/test_import.py
def test_package_imports():
    import soccer_bot
    assert soccer_bot.__version__ == "0.1.0"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd C:\Users\owend\projects\kalshiBot && python -m pytest tests/unit/test_import.py -v`  
Expected: FAIL — `ModuleNotFoundError: No module named 'soccer_bot'`

- [ ] **Step 3: Write minimal implementation**

```toml
# pyproject.toml
[project]
name = "soccer-bot"
version = "0.1.0"
requires-python = ">=3.12"
dependencies = [
  "kalshi-sdk>=1.0",
  "pydantic>=2.0",
  "pydantic-settings>=2.0",
  "aiosqlite>=0.20",
  "structlog>=24.0",
  "pyyaml>=6.0",
  "httpx>=0.27",
]

[project.optional-dependencies]
dev = ["pytest>=8.0", "pytest-asyncio>=0.24", "ruff>=0.4"]
dashboard = ["streamlit>=1.35"]

[tool.pytest.ini_options]
asyncio_mode = "auto"
pythonpath = ["src"]

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[tool.hatch.build.targets.wheel]
packages = ["src/soccer_bot"]
```

```python
# src/soccer_bot/__init__.py
__version__ = "0.1.0"
```

```gitignore
# .gitignore
.env
*.pem
__pycache__/
.pytest_cache/
*.db
.venv/
```

```bash
# .env.example
KALSHI_API_KEY_ID=
KALSHI_PRIVATE_KEY_PATH=
KALSHI_ENV=demo
API_FOOTBALL_KEY=
TRADING_MODE=paper
AZURE_RESOURCE_GROUP=soccer-bot-rg
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pip install -e ".[dev]" && python -m pytest tests/unit/test_import.py -v`  
Expected: PASS

- [ ] **Step 5: Commit**

```bash
cd C:\Users\owend\projects\kalshiBot
git init
git add pyproject.toml src/ tests/ .env.example .gitignore config/
git commit -m "chore: scaffold soccer-bot Python project"
```

**Important:** Initialize git **only** in `kalshiBot/`, not the parent `C:\Users\owend` directory.

---

### Task 2: Core types and fee curve

**Files:**
- Create: `src/soccer_bot/types.py`, `src/soccer_bot/fees.py`, `tests/unit/test_fees.py`

- [ ] **Step 1: Write the failing test**

```python
# tests/unit/test_fees.py
from soccer_bot.fees import taker_fee_cents, complementary_arb_edge_cents

def test_taker_fee_at_midprice():
    # 0.07 * 0.50 * 0.50 = 0.0175 → 2 cents rounded up per PRD
    assert taker_fee_cents(50) == 2

def test_complementary_arb_detects_under_100_net():
    # yes_ask=48, no_ask=49 → gross 97, fees on both legs if taker
    edge = complementary_arb_edge_cents(yes_ask=48, no_ask=49, mode="taker")
    assert edge > 0
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/unit/test_fees.py -v`  
Expected: FAIL — `ModuleNotFoundError: soccer_bot.fees`

- [ ] **Step 3: Write minimal implementation**

```python
# src/soccer_bot/fees.py
import math

def taker_fee_cents(price_cents: int) -> int:
    p = price_cents / 100
    return math.ceil(0.07 * p * (1 - p) * 100)

def complementary_arb_edge_cents(
    yes_ask: int, no_ask: int, *, mode: str = "maker", buffer_cents: int = 1
) -> int:
    gross = 100 - (yes_ask + no_ask)
    if mode == "maker":
        net = gross - buffer_cents
    else:
        net = gross - taker_fee_cents(yes_ask) - taker_fee_cents(no_ask) - buffer_cents
    return net
```

```python
# src/soccer_bot/types.py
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
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/unit/test_fees.py -v`  
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/soccer_bot/types.py src/soccer_bot/fees.py tests/unit/test_fees.py
git commit -m "feat: add core types and Kalshi fee curve"
```

---

### Task 3: Order book snapshot/delta application

**Files:**
- Create: `src/soccer_bot/market_data/orderbook.py`, `tests/unit/test_orderbook.py`, `tests/fixtures/orderbook_snapshot.json`

- [ ] **Step 1: Write the failing test**

```python
# tests/unit/test_orderbook.py
import json
from pathlib import Path
from soccer_bot.market_data.orderbook import OrderBookStore

def test_apply_snapshot_then_delta():
    raw = json.loads(Path("tests/fixtures/orderbook_snapshot.json").read_text())
    store = OrderBookStore()
    store.apply_snapshot(raw["snapshot"])
    store.apply_delta(raw["delta"])
    book = store.get("KXMATCH-EXAMPLE")
    assert book.yes_bids[0].price_cents == raw["expected_best_yes_bid"]
    assert book.seq == raw["expected_seq"]
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/unit/test_orderbook.py -v`  
Expected: FAIL

- [ ] **Step 3: Write minimal implementation**

Implement `OrderBookStore` with:
- `apply_snapshot(msg)` — reset book from Kalshi `orderbook_snapshot`
- `apply_delta(msg)` — apply price-level changes; reject if `seq != book.seq + 1` (raise `SeqGapError`)
- `get(ticker) -> OrderBook`

Record a real demo-API snapshot into `tests/fixtures/orderbook_snapshot.json` during implementation (one-time manual capture script).

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/unit/test_orderbook.py -v`  
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/soccer_bot/market_data/ tests/
git commit -m "feat: in-memory orderbook with seq-gap detection"
```

---

### Task 4: Kalshi WebSocket adapter

**Files:**
- Create: `src/soccer_bot/adapters/kalshi_ws.py`, `src/soccer_bot/config.py`, `tests/integration/test_kalshi_ws.py`

- [ ] **Step 1: Write the failing test**

```python
# tests/integration/test_kalshi_ws.py
import pytest
from soccer_bot.adapters.kalshi_ws import KalshiWsClient
from soccer_bot.config import Settings

@pytest.mark.integration
async def test_connect_and_receive_snapshot(settings: Settings):
    client = KalshiWsClient(settings)
    await client.connect()
    await client.subscribe_orderbook(["KXMATCH-EXAMPLE"])
    msg = await client.recv_one(timeout=10)
    await client.close()
    assert msg["type"] in {"orderbook_snapshot", "orderbook_delta"}
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/integration/test_kalshi_ws.py -v -m integration`  
Expected: FAIL (or skip if no credentials — mark skip in conftest when `.env` missing)

- [ ] **Step 3: Write minimal implementation**

`KalshiWsClient` wraps `kalshi-sdk` async WebSocket:
- Auth from `Settings` (key id + PEM path)
- `subscribe_orderbook(tickers: list[str])`
- Push messages into `OrderBookStore`
- Exponential backoff reconnect; on reconnect call `get_snapshot` for subscribed tickers (FR-4)

- [ ] **Step 4: Run test to verify it passes**

Run with demo credentials in `.env`.  
Expected: PASS or explicit skip with reason.

- [ ] **Step 5: Commit**

```bash
git add src/soccer_bot/adapters/kalshi_ws.py src/soccer_bot/config.py tests/
git commit -m "feat: Kalshi WebSocket adapter with reconnect"
```

---

### Task 5: Soccer market discovery

**Files:**
- Create: `src/soccer_bot/market_data/subscription.py`, `tests/unit/test_subscription.py`

- [ ] **Step 1: Write the failing test**

```python
def test_filter_soccer_open_markets():
    from soccer_bot.market_data.subscription import filter_soccer_markets
    markets = [
        {"ticker": "KXMATCH-USA-ENG-26", "event_ticker": "KXWC26", "status": "open"},
        {"ticker": "KXNBA-FINALS", "event_ticker": "KXNBA", "status": "open"},
    ]
    result = filter_soccer_markets(markets)
    assert [m["ticker"] for m in result] == ["KXMATCH-USA-ENG-26"]
```

- [ ] **Step 2–5:** Implement `filter_soccer_markets()` using `SOCCER_EVENT_PREFIXES` and `infer_contract_type()`. Implement `tiered_subscription()` returning Tier-1/2/3 ticker lists. Unit test + commit.

---

### Task 5b: Automated market graph builder

**Files:**
- Create: `src/soccer_bot/market_graph/builder.py`, `tests/unit/test_market_graph_builder.py`

- [ ] **Step 1: Write the failing test**

```python
def test_builds_match_1x2_partition_from_kalshi_markets():
    from soccer_bot.market_graph.builder import build_market_graph
    markets = [
        {"ticker": "KXMATCH-USA-ENG-H", "event_ticker": "KXMATCH-USA-ENG-26", "title": "USA win"},
        {"ticker": "KXMATCH-USA-ENG-D", "event_ticker": "KXMATCH-USA-ENG-26", "title": "Draw"},
        {"ticker": "KXMATCH-USA-ENG-A", "event_ticker": "KXMATCH-USA-ENG-26", "title": "England win"},
    ]
    graph = build_market_graph(markets)
    assert len(graph.partition_sets) == 1
    assert len(graph.partition_sets[0].tickers) == 3
```

- [ ] **Step 2–5:** Group markets by `event_ticker` + contract type; emit partition sets for 1X2, group winner, tournament winner; emit implication edges only for **unconditional** advancement chains (skip bracket-path-dependent pairs per PRD §13). Merge with `config/market_graph.yaml` overrides. Test + commit.

---

### Task 6: Persistence schema

**Files:**
- Create: `src/soccer_bot/persistence/db.py`, `src/soccer_bot/persistence/writers.py`, `tests/unit/test_db.py`

- [ ] **Step 1: Write the failing test**

```python
async def test_init_schema_creates_tables(tmp_path):
    from soccer_bot.persistence.db import init_db
    db_path = tmp_path / "bot.db"
    await init_db(db_path)
    # verify tables: market_snapshots, fair_values, orders, fills, decisions, resolutions
```

- [ ] **Step 2–5:** Create schema matching FR-32/33; async writers for batch insert; test round-trip; commit.

**Schema (minimum columns):**
- `market_snapshots(id, ticker, seq, book_json, received_at)`
- `decisions(id, strategy, ticker, action, reason_json, created_at)`
- `orders(id, client_order_id, ticker, side, price_cents, qty, status, mode, created_at)`
- `fills(id, order_id, qty, price_cents, filled_at)`
- `fair_values(id, ticker, p_fair, inputs_json, created_at)`
- `resolutions(id, ticker, outcome, settled_at)`

---

### Task 7: Paper broker (shared execution path)

**Files:**
- Create: `src/soccer_bot/execution/paper_broker.py`, `src/soccer_bot/execution/engine.py`, `tests/unit/test_paper_broker.py`

- [ ] **Step 1: Write the failing test**

```python
async def test_paper_maker_fill_when_ask_crosses():
    from soccer_bot.execution.paper_broker import PaperBroker
    broker = PaperBroker(fill_model="touch")
    order = await broker.place_limit("TICK", side="yes", price_cents=45, qty=10)
    # simulate book update where yes_ask moves to 44
    broker.on_book_update(yes_ask=44)
    assert order.status == "filled"
    assert broker.position("TICK").qty == 10
```

- [ ] **Step 2–5:** Implement `PaperBroker` with `fill_model: touch_cross | queue_aware`; `ExecutionEngine` routes by `TRADING_MODE`. Default `queue_aware` in config. Commit.

---

### Task 7b: Paper fill sensitivity for AC-3

**Files:**
- Create: `tests/unit/test_queue_aware_fills.py`, extend `scripts/evaluate_gates.py` (stub)

- [ ] **Step 1: Write the failing test**

```python
def test_queue_aware_fills_less_often_than_touch_cross():
    from soccer_bot.execution.paper_broker import PaperBroker
    touch = PaperBroker(fill_model="touch_cross")
    queue = PaperBroker(fill_model="queue_aware")
    # same book state: queue_aware should not fill when size_at_price >> our_size
    ...
```

- [ ] **Step 2–5:** Implement queue-aware model; document in `config/default.yaml`; gate script accepts `--fill-model`. Commit.

---

### Task 8: Main loop wiring

**Files:**
- Create: `src/soccer_bot/main.py`, `config/default.yaml`

- [ ] **Step 1: Manual smoke test**

Run: `python -m soccer_bot.main --config config/default.yaml`  
Expected: Connects to demo WS, subscribes to discovered soccer markets, logs top-of-book every 5s, writes snapshots to SQLite, no orders placed.

- [ ] **Step 2: Commit**

```bash
git add src/soccer_bot/main.py config/
git commit -m "feat: wire market data ingestion and paper shell"
```

**Phase 0 exit criteria:** Demo WebSocket books update in memory and DB; paper broker can simulate a fill; `TRADING_MODE=paper|live` config toggle exists.

---

## Phase 1 — Arbitrage track (priority MVP)

### Task 9: Constraint engine — complementary detection

**Files:**
- Create: `src/soccer_bot/constraint_engine/complementary.py`, `tests/unit/test_constraint_complementary.py`

Detect YES+NO < 100¢ net of fees + buffer (FR-11, FR-14). Pure functions over `OrderBook` — no I/O.

### Task 10: Constraint engine — partition detection

**Files:**
- Create: `src/soccer_bot/constraint_engine/partition.py`, `tests/unit/test_constraint_partition.py`

Underround and overround baskets for each `PartitionSet` from market graph (FR-12).

### Task 11: Constraint engine — implication detection

**Files:**
- Create: `src/soccer_bot/constraint_engine/implication.py`, `tests/unit/test_constraint_implication.py`

Flag `price(narrow) > price(broad)` after fees; skip edges marked `conditional: true` in graph (FR-13).

### Task 12: Market graph loader + builder integration

**Files:**
- Create: `config/market_graph.yaml`, `src/soccer_bot/market_graph/models.py`, `src/soccer_bot/market_graph/loader.py`, wire Task 5b builder into main loop refresh (hourly)

### Task 13: Multi-leg basket execution + unwind

**Files:**
- Create: `src/soccer_bot/execution/basket.py`, `src/soccer_bot/execution/unwind.py`, `tests/unit/test_basket_unwind.py`

- Place all legs with shared `basket_id`
- On partial fill timeout (30s): taker unwind with max 5¢ slippage per leg; if exceeded, hold and alert (FR-22)
- Integration test with `PaperBroker` simulating 2/3 leg fill under `queue_aware` model

### Task 14: Arbitrage strategy orchestrator

**Files:**
- Create: `src/soccer_bot/strategies/arbitrage/detector.py`, `src/soccer_bot/strategies/arbitrage/ranker.py`, wire in `main.py`

Wraps `constraint_engine` → `ArbOpportunity`. Rank by `edge_cents / capital_locked_cents` (FR-15). Size by min depth across legs (FR-17). Log every decision. **Probability strategy disabled** (`strategies.probability: false`).

**Phase 1 exit criteria:** Paper arb trades on live Kalshi books; partial-fill unwind tested under `queue_aware`; fill ratio metric emitted; **ready for Phase 2 settlement in parallel**.

---

## Phase 2 — Resolution and settlement

### Task 15: API-Football adapter

**Files:**
- Create: `src/soccer_bot/adapters/soccer_feed.py`, `tests/unit/test_soccer_feed.py`, `tests/fixtures/api_football_fixture.json`

- [ ] **Step 1: Write the failing test**

```python
def test_fetch_world_cup_fixtures_parses_kickoff():
    from soccer_bot.adapters.soccer_feed import ApiFootballClient
    client = ApiFootballClient(api_key="test", league_id=1, season=2026)
    fixtures = client.parse_fixtures(load_fixture("api_football_fixture.json"))
    assert fixtures[0].fixture_id
    assert fixtures[0].kickoff_utc
```

- [ ] **Step 2–5:** Implement client with cached daily schedule + 60s in-play result polling; map `fixture_id → kalshi tickers` via `config/fixture_map.yaml` overrides. Commit.

### Task 16: Contract resolution mapping

**Files:**
- Create: `src/soccer_bot/settlement/tracker.py`, `tests/unit/test_resolution_mapping.py`

Every open position has `resolution_source`, `resolution_time`, `cluster_id` (for risk).

### Task 17: Settlement reconciler

**Files:**
- Create: `src/soccer_bot/settlement/reconciler.py`, `src/soccer_bot/risk/calendar.py`, `tests/unit/test_settlement.py`

On official result: book $1/$0 P&L, free capital on calendar (FR-25/26).

**Phase 2 exit criteria:** End-to-end paper position resolves correctly against injected result.

---

## Phase 3 — Probability track

### Task 18: Baseline match-result model

**Files:**
- Create: `src/soccer_bot/strategies/probability/match_result.py`, `src/soccer_bot/adapters/statsbomb_loader.py`, `tests/unit/test_match_result_model.py`

Poisson goals model from Elo ratings seeded by StatsBomb historical xG (offline); live team form from API-Football standings. Output deterministic `p_fair` per 1X2 contract (FR-8). Enable `strategies.probability: true` only after Phase 2 settlement works.

### Task 19: Fair value recorder

Wire model output to `fair_values` table with full input snapshot (FR-9).

### Task 20: Fractional Kelly sizer

**Files:**
- Modify: `src/soccer_bot/risk/manager.py`, `tests/unit/test_kelly_sizer.py`

`qty = floor(kelly_fraction * edge / variance)` capped by per-market and free capital (FR-16/18).

### Task 21: Calibration metrics

**Files:**
- Create: `src/soccer_bot/calibration/metrics.py`, `tests/unit/test_calibration.py`

Brier score, log loss, reliability bins over resolved `fair_values` join.

**Phase 3 exit criteria:** Probability track paper trades; calibration report generated for resolved sample.

---

## Phase 4 — Risk, dashboard, go-live

### Task 22: Risk manager

**Files:**
- Create: `src/soccer_bot/risk/manager.py`, `src/soccer_bot/risk/kill_switch.py`, `tests/unit/test_risk.py`

Enforce FR-28–31 with defaults from **Risk policy defaults** section: per-market $100 cap, portfolio $1600, cluster $300, 40% long-dated lockup, daily loss $100, drawdown 15%. Kill switch: halt new orders; flatten via taker unwind max 5¢ slippage; hold if slippage exceeded + alert.

### Task 23: Live broker

**Files:**
- Create: `src/soccer_bot/execution/live_broker.py`, `tests/integration/test_live_order.py`

Idempotent `client_order_id` (UUID); 429 backoff (FR-23). **`max_live_notional_usd: 200`** (AC-7).

### Task 24: Dashboard

**Files:**
- Create: `dashboard/app.py`

Streamlit panels: live P&L, exposure by cluster, capital utilization timeline, calibration chart, recent decisions, kill-switch button, **hibernate status**.

### Task 25: Alerting

**Files:**
- Create: `src/soccer_bot/alerts.py`

Azure-compatible webhook (Logic Apps or email) on kill switch, limit breach, feed disconnect > 5 minutes (FR-35).

### Task 26: Go-live gate evaluator

**Files:**
- Create: `config/gates.yaml`, `scripts/evaluate_gates.py`, `tests/unit/test_gates.py`

```yaml
# config/gates.yaml — copy to gates.locked.yaml when paper starts; do not edit locked file
ac1_arb_min_baskets: 20
ac1_prob_min_markets: 50
ac2_max_brier: 0.22
ac3_min_fill_ratio: 0.70
ac3_min_net_pnl_usd: 0
ac4_max_recon_usd: 5
ac4_max_recon_pct: 0.02
ac6_max_drawdown_pct: 0.15
ac7_live_pilot_max_usd: 200
required_fill_model: queue_aware
```

Run: `python scripts/evaluate_gates.py --db data/bot.db --gates config/gates.locked.yaml --fill-model queue_aware`

### Task 27: Azure deployment

**Files:**
- Create: `deploy/azure/setup-vm.sh`, `deploy/azure/soccer-bot.service`, `deploy/azure/soccer-dashboard.service`

- [ ] **Step 1:** Provision Azure VM (B2s, Ubuntu 22.04, east US), store secrets in Azure Key Vault or `.env` on VM (not in git)
- [ ] **Step 2:** `setup-vm.sh` — Python 3.12, venv, clone repo, systemd enable
- [ ] **Step 3:** Bot service runs `python -m soccer_bot.main`; dashboard runs `streamlit run dashboard/app.py --server.port 8501`
- [ ] **Step 4:** NSG: SSH from operator IP only; dashboard port 8501 via SSH tunnel or Azure Application Gateway with auth
- [ ] **Step 5:** SQLite on attached data disk; evaluate Postgres migration if snapshot write latency > 100ms

### Task 28: Hibernate mode

**Files:**
- Modify: `src/soccer_bot/main.py`, `config/default.yaml`

When `hibernate.auto_after` date passes (2026-07-20) or operator sets `hibernate.enabled: true`:

- Stop all strategy loops and new subscriptions beyond position monitoring
- Keep dashboard, settlement reconciliation for open positions, and data export
- Log `hibernate_entered` event; alert operator

**Phase 4 exit criteria:** All P0 requirements implemented; `evaluate_gates.py` pass on paper history under `queue_aware`; live pilot capped at $200 only if gates pass.

---

## Self-review (plan vs PRD)

### Spec coverage

| PRD requirement | Plan task |
|---|---|
| FR-1/2 WebSocket books | Tasks 3, 4 |
| FR-3 Queue position | **Mitigated** — estimated queue from book depth + own orders; not exact exchange queue |
| FR-4 Feed recovery | Task 4 |
| FR-5/7 Resolution data | Tasks 15–16 (API-Football) |
| FR-6 In-play/xG data | API-Football lineups (P1); StatsBomb xG for model priors only |
| FR-8–10 Probability | Tasks 18–21 (Phase 3, after arb MVP) |
| FR-11–15 Arbitrage | Tasks 9–14 (`constraint_engine`) |
| FR-16–19 Sizing | Tasks 14, 20 (+ correlation haircut Task 22 P1) |
| FR-20–24 Execution | Tasks 7, 7b, 13, 23 |
| FR-25–27 Settlement | Task 17 |
| FR-28–31 Risk | Task 22 (pinned defaults) |
| FR-32–35 Persistence/monitoring | Tasks 6, 24, 25 |
| FR-36–38 Config | Tasks 1, 8, 22 |
| NFR-1 Shared path | Task 7 |
| NFR-5 Secrets | Task 1 `.env` + Azure Key Vault |
| NFR-6 No lookahead | Timestamp `received_at` on all snapshots |
| NFR-7 Unattended | Task 27 Azure systemd |
| AC-1–7 Gates | Task 26 + `config/gates.yaml` |
| Hibernate post-WC | Task 28 |

### Placeholder scan

No TBD steps in Phase 0 Tasks 1–2 (fully specified). Tasks 3–8 reference implementation bodies that depend on captured Kalshi fixture format — fixture file is created during Task 3 implementation, not left open-ended.

### Type consistency

- `TradeIntent`, `ArbOpportunity`, `OrderBook` defined in `types.py` before strategy tasks reference them.
- `client_order_id: str` (UUID) used consistently in paper and live brokers.

---

## Remaining risks and mitigations

| Risk | Mitigation in plan |
|---|---|
| Calendar pressure (World Cup active) | Arbitrage-first Phases 0–1; probability deferred to Phase 3 |
| FR-3 exact queue position infeasible | `queue_aware` paper model + live fill feedback calibration |
| Manual market graph does not scale | Task 5b auto-builder + YAML overrides only |
| SQLite write bottleneck | Azure data disk; Postgres migration trigger if latency > 100ms (Task 27) |
| Optimistic paper fills | Task 7b; AC-3 requires `queue_aware` pass |
| CI cannot hit live Kalshi API | `pytest.mark.integration` skip; gates run on Azure VM |
| WS subscription flood | Tiered subscription (Tier 1 ≤ 50 tickers) |
| Parent git repo pollution | `git init` only in `kalshiBot/` (Task 1) |

---

## PRD amendments applied

The following improvements are merged into `soccer-bot-PRD.md` and reflected above:

1. Pinned numeric gates AC-1–AC-7 in Section 11
2. Market discovery rules and contract taxonomy in Section 13
3. Paper fill model dual-mode + AC-3 sensitivity requirement
4. Arbitrage-first execution priority in Section 15
5. `constraint_engine` built in-repo (Section 13)
6. API-Football + StatsBomb data provider decision (Section 13)
7. Capital lockup 40% / 7-day rule (RC-5)
8. Kill switch flatten semantics with 5¢ slippage cap (Section 11)
9. Unconditional implication edges only (Section 13)
10. Hibernate mode default after July 19 (Section 14)

---

## Execution handoff

Plan complete and saved to `docs/superpowers/plans/2026-06-20-soccer-bot.md`.

**Two execution options:**

1. **Subagent-Driven (recommended)** — dispatch a fresh subagent per task, review between tasks, fast iteration
2. **Inline Execution** — execute tasks in this session using executing-plans, batch execution with checkpoints

**Which approach?**
