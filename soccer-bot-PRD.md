# Product Requirements Document: Soccer Prediction-Market Trading Bot

| Field | Value |
|---|---|
| Product | Automated trading bot for Kalshi soccer event contracts |
| Version | 1.0 |
| Date | June 20, 2026 |
| Owner | Quantitative Strategy (you) |
| Status | Draft for build |
| Starting capital | $2,000 |
| Primary venue | Kalshi (CFTC-regulated US event-contract exchange) |

---

## 1. Summary

This bot trades binary event contracts on Kalshi, specialized in soccer for the 2026 FIFA World Cup. It pursues two independent sources of edge: arbitrage, where logical relationships between contracts must hold and a violation locks a risk-free profit, and probability, where a calibrated forecast beats the market's implied odds. The bot runs headless with a monitoring dashboard, validates every strategy in a paper environment that mirrors live execution, and graduates to live trading only after passing predefined gates. It starts with $2,000, so capital efficiency and downside control outrank raw return.

## 2. Background and rationale

The 2026 World Cup runs June 11 to July 19 across the United States, Canada, and Mexico: 48 teams, 104 matches over 39 days. That schedule concentrates soccer liquidity on Kalshi into a single window and produces recurring, data-rich events. Three properties make soccer the right specialization:

- Match results are three-way (home, draw, away), which forms a clean partition arbitrage rather than the two-way structure of most US sports.
- The tournament's nested progression (group to Round of 32 to Round of 16 to quarterfinal to semifinal to final to champion) creates monotone implication constraints that must hold across markets.
- Matches recur daily, which builds the calibration sample the probability track depends on.

The window is finite. Volume drops sharply after July 19, so this PRD scopes the World Cup as Phase 1 and treats post-tournament generalization as a deliberate later decision rather than an afterthought.

## 3. Goals and non-goals

### Goals

| ID | Goal | Measure |
|---|---|---|
| G-1 | Preserve capital | Max drawdown under a set threshold (Section 9) |
| G-2 | Prove forecast skill | Calibration metrics clear go-live gate (Section 11) |
| G-3 | Prove live plumbing | Paper-to-live reconciliation matches within tolerance |
| G-4 | Generate net edge | Positive realized edge after fees across a resolved sample |

### Non-goals

- No high-frequency trading. Kalshi rate limits (~10 requests/second) make HFT impractical; the bot targets medium-frequency and event-driven trades.
- No cross-sectional multi-name book. The $2,000 balance cannot support it.
- No multi-venue arbitrage in Phase 1. Polymarket's US exchange has no public algo API and its international book is geoblocked for US IPs.
- Income is not a Phase 1 objective. Phase 1 proves calibration and execution.

## 4. Scope

### In scope

- Kalshi soccer markets: match result (1X2), goals and props (over/under, both-teams-to-score), group winner, stage advancement, tournament winner.
- Two strategy tracks: arbitrage (complementary, partition, implication) and probability (calibrated models).
- Paper trading and live trading through one shared code path.
- A monitoring and calibration dashboard.

### Out of scope (Phase 1)

- Other sports and non-soccer event categories.
- Other venues, asset classes, options, and futures.
- A manual order-entry interface beyond monitoring and the kill switch.

## 5. Users

A single operator runs the system: the quant developer who configures strategies, sets risk limits, monitors performance, and holds the kill switch. The bot is autonomous in execution and the operator is autonomous in control. No multi-user roles in Phase 1.

## 6. Functional requirements

Requirements map to the architecture components. Priority: P0 (must have for live), P1 (should have for live), P2 (later).

### 6.1 Market data ingestion

| ID | Priority | Requirement |
|---|---|---|
| FR-1 | P0 | Stream Kalshi order books over the WebSocket API and expose one interface consumed identically by paper, backtest, and live. |
| FR-2 | P0 | Maintain top-of-book and depth (yes/no bid and ask with sizes) for every subscribed soccer market. |
| FR-3 | P0 | Track queue position for resting orders, since maker fills depend on it. |
| FR-4 | P1 | Detect and recover from feed gaps and disconnects without losing position state. |

### 6.2 Resolution-source data

| ID | Priority | Requirement |
|---|---|---|
| FR-5 | P0 | Ingest the World Cup schedule, fixtures, and official results to drive settlement expectations. |
| FR-6 | P1 | Ingest match-level data (lineups, in-play state, xG or equivalent) to feed probability models. |
| FR-7 | P0 | Map every traded contract to its real-world resolution source and resolution time. |

### 6.3 Probability engine

| ID | Priority | Requirement |
|---|---|---|
| FR-8 | P0 | Produce a calibrated fair value (`p_fair`) per modeled contract, deterministic for a given input. |
| FR-9 | P0 | Record `p_fair` and the inputs behind it at decision time for later calibration analysis. |
| FR-10 | P1 | Support per-event-family models (match result, totals) configured independently. |

### 6.4 Constraint and arbitrage engine

| ID | Priority | Requirement |
|---|---|---|
| FR-11 | P0 | Detect complementary arbitrage (YES + NO under 100c net of fees) on any single market. |
| FR-12 | P0 | Detect partition arbitrage (mutually exclusive outcomes off 100c) for match 1X2, group winner, and tournament winner, checking both underround and overround baskets. |
| FR-13 | P0 | Detect implication arbitrage (price of a narrower event exceeding a broader one) across the advancement chain. |
| FR-14 | P0 | Fold the Kalshi fee curve into detection so no opportunity fires unless net edge clears fees and a configurable buffer. |
| FR-15 | P1 | Rank opportunities by return on capital deployed per resolution cycle, not by gross edge. |

### 6.5 Position sizing

| ID | Priority | Requirement |
|---|---|---|
| FR-16 | P0 | Size probability trades with fractional Kelly (configurable fraction, default quarter to half). |
| FR-17 | P0 | Size arbitrage by available depth across legs, capped by the thinnest leg. |
| FR-18 | P0 | Maintain a resolution calendar and compute free capital as a function of committed positions and their settlement dates. |
| FR-19 | P1 | Apply a correlation haircut so related markets cannot compound into one oversized position. |

### 6.6 Execution and order management

| ID | Priority | Requirement |
|---|---|---|
| FR-20 | P0 | Default to maker orders to capture zero fees, with explicit handling of fill uncertainty. |
| FR-21 | P0 | Place multi-leg arbitrage baskets and detect partial fills per leg. |
| FR-22 | P0 | Run a defined unwind policy when an arbitrage basket fills on some legs but not others, to flatten naked exposure. |
| FR-23 | P0 | Respect the rate limit with exponential backoff on HTTP 429 and idempotent order submission. |
| FR-24 | P1 | Support taker fills when an edge clears fees and immediate execution outweighs legging risk. |

### 6.7 Resolution and settlement

| ID | Priority | Requirement |
|---|---|---|
| FR-25 | P0 | Track each open position's resolution date and source, ingest the official settlement, and book the $1-or-$0 outcome. |
| FR-26 | P0 | Free settled capital back to the resolution calendar. |
| FR-27 | P1 | Flag disputed or delayed resolutions for operator review. |

### 6.8 Risk controls

| ID | Priority | Requirement |
|---|---|---|
| FR-28 | P0 | Enforce per-market max stake and a portfolio-level capital cap. |
| FR-29 | P0 | Enforce cluster limits on correlated markets (for example, one group's outcomes). |
| FR-30 | P0 | Provide a hard kill switch that halts new orders and optionally flattens open positions. |
| FR-31 | P0 | Halt new positions when a configurable daily loss or drawdown limit is hit. |

### 6.9 Persistence, audit, and monitoring

| ID | Priority | Requirement |
|---|---|---|
| FR-32 | P0 | Persist market snapshots, fair values, orders, fills, and resolutions with timestamps. |
| FR-33 | P0 | Maintain a decision log recording what the bot saw and why it acted. |
| FR-34 | P0 | Surface a dashboard with live P&L, exposure, capital utilization, and calibration. |
| FR-35 | P1 | Alert the operator on errors, limit breaches, and kill-switch events. |

### 6.10 Configuration and control

| ID | Priority | Requirement |
|---|---|---|
| FR-36 | P0 | Toggle paper versus live mode through configuration without code changes. |
| FR-37 | P0 | Enable or disable each strategy track independently. |
| FR-38 | P1 | Adjust risk limits and the Kelly fraction without a restart. |

## 7. Non-functional requirements

| ID | Priority | Requirement |
|---|---|---|
| NFR-1 | P0 | Paper and live share one execution code path; they differ only in the execution adapter and data source. |
| NFR-2 | P0 | REST latency tolerance of 50 to 200ms is acceptable; the design assumes no co-location advantage. |
| NFR-3 | P0 | Stay within the ~10 requests/second rate limit; prefer WebSocket for data over polling. |
| NFR-4 | P0 | Reconnect and resume after network or feed interruption without duplicate or lost orders. |
| NFR-5 | P0 | Store API keys outside source control; sign requests per Kalshi's scheme; never log secrets. |
| NFR-6 | P0 | Timestamp all data by availability, not event time, to prevent lookahead in any replay. |
| NFR-7 | P1 | Run unattended for the duration of a match day with operator alerting on faults. |

## 8. Data requirements

The bot consumes three data classes. Market data (order books, depth, trades) arrives over the Kalshi WebSocket and drives execution. Resolution data (schedule, fixtures, results, optional in-play state) drives settlement and the probability models. Historical resolved markets, where obtainable, support an out-of-sample calibration backtest. The persistence layer stores fair values at decision time, because calibration analysis is impossible to reconstruct after the fact otherwise.

## 9. Risk and compliance requirements

| ID | Priority | Requirement |
|---|---|---|
| RC-1 | P0 | Verify state eligibility before depositing or trading. State-level rules for prediction markets are contested, and Nevada sits in a gray zone. |
| RC-2 | P0 | Complete Kalshi KYC and confirm the account is funded and API-enabled. |
| RC-3 | P0 | Cap single-market exposure and total deployed capital to survive a worst-case resolution. |
| RC-4 | P0 | Size every position to a hold-to-resolution assumption, since thin books may prevent an early exit. |
| RC-5 | P0 | Treat capital lockup as a first-class risk: no more than **40%** of balance in markets resolving more than **7 days** out. |
| RC-6 | P1 | Diversify across uncorrelated markets to limit settlement-source and outcome concentration. |

## 10. Success metrics

| Metric | Definition | Target direction |
|---|---|---|
| Calibration | Brier score and log loss on resolved markets; reliability curve | Lower is better; curve near the diagonal |
| Realized vs modeled edge | Predicted edge minus realized edge per trade | Near zero, no persistent shortfall |
| Return per capital-time | Net P&L annualized by lockup duration, not trade count | Positive and stable |
| Arbitrage fill ratio | Fraction of multi-leg baskets that complete | High; low realized leg-risk loss |
| Net-of-fee P&L | Cumulative P&L after the fee curve | Positive over a resolved sample |
| Max drawdown | Largest peak-to-trough on deployed capital | Within the configured limit |

## 11. Acceptance criteria and go-live gates

Fix these thresholds before paper trading starts and do not move them afterward.

| ID | Gate | Threshold |
|---|---|---|
| AC-1 | Forward paper trading on live Kalshi data | **Arbitrage:** ≥ 20 resolved baskets. **Probability:** ≥ 50 resolved markets. |
| AC-2 | Probability track calibration on holdout resolved markets | **Brier score < 0.22** (or log loss < 0.65) on markets not used for model fitting |
| AC-3 | Arbitrage track net edge and execution | **Net-of-fee P&L > $0** over resolved sample; **fill ratio ≥ 70%**; partial-fill unwind verified in simulation |
| AC-4 | Paper-to-live reconciliation on live pilot | Within **$5 absolute** or **2% relative**, whichever is larger |
| AC-5 | Risk halts under test | Kill switch, daily-loss halt, and drawdown halt all fire correctly |
| AC-6 | Drawdown limit (ongoing) | Max peak-to-trough on deployed capital **≤ 15%** |
| AC-7 | Live pilot capital cap | Deploy at most **10%** of balance (**$200** on $2,000) until reconciliation passes |

**Paper fill model (AC-3 sensitivity):** Gates must pass under both `touch_cross` (optimistic) and `queue_aware` (realistic) fill models; live go-live requires `queue_aware` pass.

**Kill switch:** Halts new orders immediately; optional flatten uses taker unwind with max **5¢** slippage per leg; if slippage exceeded, hold-to-resolution and alert operator.

## 12. Assumptions and constraints

The bot trades only Kalshi soccer markets in Phase 1 with $2,000 of capital. Taker fees follow `0.07 × price × (1 − price)` per contract, rounded up per order, with maker orders free, so detection and sizing assume this curve. Capital is unavailable until each market resolves. Account access depends on Kalshi onboarding and state eligibility. Soccer volume is concentrated in the World Cup window and falls after July 19.

## 13. Dependencies

A funded, API-enabled Kalshi account and signed credentials. A market-data subscription over WebSocket. **API-Football (Pro, $19/mo)** for live World Cup schedule, standings, and official results (settlement). **StatsBomb Open Data (free, offline)** for historical xG and model priors in the probability track. Azure VM hosting for match-day uptime. The **`constraint_engine`** module (built in-repo under `src/soccer_bot/constraint_engine/`) for arbitrage detection. A probability-model framework for the forecast track.

### Market discovery (Kalshi)

Subscribe only to markets matching these patterns (prefix match on `event_ticker` unless noted):

| Pattern | Contract types |
|---|---|
| `KXWC26`, `KXWC` | Tournament winner, stage advancement |
| `KXMATCH`, `KXWCMATCH` | Match 1X2, totals, BTTS |
| `KXGROUP`, `KXWCGRP` | Group winner |

Contract taxonomy tags used by the constraint engine: `match_1x2`, `group_winner`, `advance_stage`, `tournament_winner`, `total_goals`, `btts`.

### Implication graph rules

Only enforce **unconditional** implication edges validated at graph build time:

- **Valid:** "Wins Group X" → "Advances to Round of 32"; "Reach Final" → "Reach Semifinal" (reverse monotone for advancement depth).
- **Invalid (skip):** Bracket-path-dependent edges (e.g. "Wins Group A" → "Reach QF") unless both contracts share the same resolution path in Kalshi metadata.

Automated graph builder (Task 5b) derives partition sets from Kalshi `markets` metadata; YAML overrides only for exceptions.

## 14. Milestones

| Phase | Window | Deliverable |
|---|---|---|
| 0 | Build | Data ingestion and settlement reconciliation correct end to end |
| 1 | Group stage and Round of 32 | Arbitrage track live in paper; constraint engine validated on real markets |
| 2 | Round of 16 onward | Probability track in paper; calibration sample accumulating |
| 3 | Before live | Go-live gates evaluated against the resolved sample |
| 4 | Final stages | Small live pilot if gates pass; reconciliation monitored |
| 5 | After July 19 | **Hibernate mode** (default): stop strategies, keep dashboard and data export; operator decides generalize vs wind down |

## 15. Open questions and risks

**Resolved:** Operator is not in Nevada; Kalshi API keys available; `constraint_engine` built in-repo; soccer data = API-Football + StatsBomb Open Data; Azure hosting; Streamlit dashboard; live pilot = 10% capital.

**Remaining risks:** Arbitrage capacity is thin and short-lived, which caps scale even if edge is real. The post-World-Cup volume drop forces a generalization decision that Phase 1 should inform but not pre-commit. Backtesting remains weak because each market is a non-stationary one-off, which is why forward paper trading carries the validation burden.

**Execution priority:** Ship **arbitrage track paper MVP (Phases 0–1)** before probability track (Phase 3) to validate execution plumbing during peak World Cup liquidity.
