"""Streamlit operator dashboard — read-only monitoring for the soccer bot."""

from __future__ import annotations

import asyncio
import sqlite3
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import aiosqlite
import yaml

from soccer_bot.calibration.metrics import (
    calibration_pairs_from_resolved,
    compute_calibration,
    load_resolved_fair_values,
)
from soccer_bot.settlement.reconciler import settlement_pnl_cents

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = REPO_ROOT / "data" / "bot.db"
DEFAULT_CONFIG_PATH = REPO_ROOT / "config" / "default.yaml"
KILL_SWITCH_PATH = REPO_ROOT / "data" / "kill_switch.trigger"

_MATCH_SUFFIXES = frozenset({"H", "D", "A"})


@dataclass(frozen=True)
class NetPosition:
    ticker: str
    side: str
    qty: int
    avg_price_cents: float


@dataclass(frozen=True)
class PnLSummary:
    realized_cents: int
    open_cost_cents: int
    resolved_count: int
    open_position_count: int


def load_yaml_config(config_path: Path = DEFAULT_CONFIG_PATH) -> dict[str, Any]:
    if not config_path.exists():
        return {}
    loaded = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    return loaded if isinstance(loaded, dict) else {}


def open_readonly_db(db_path: Path = DEFAULT_DB_PATH) -> sqlite3.Connection:
    if not db_path.exists():
        raise FileNotFoundError(f"Database not found: {db_path}")
    uri = f"file:{db_path.as_posix()}?mode=ro"
    return sqlite3.connect(uri, uri=True)


def cluster_from_ticker(ticker: str) -> str:
    parts = ticker.rsplit("-", 1)
    if len(parts) == 2 and parts[1].upper() in _MATCH_SUFFIXES | {"YES", "NO"}:
        return parts[0]
    return ticker


def _position_won(side: str, ticker: str, winning_outcome: str) -> bool:
    normalized_side = side.strip().lower()
    suffix = ticker.rsplit("-", 1)[-1].upper()
    normalized_outcome = winning_outcome.strip().upper()

    if suffix in _MATCH_SUFFIXES:
        if normalized_side == "yes":
            return suffix == normalized_outcome
        if normalized_side == "no":
            return suffix != normalized_outcome
        raise ValueError(f"unsupported side: {side!r}")

    if normalized_side == "yes":
        return normalized_outcome == "YES"
    if normalized_side == "no":
        return normalized_outcome == "NO"
    raise ValueError(f"unsupported side: {side!r}")


def fetch_net_positions(conn: sqlite3.Connection) -> list[NetPosition]:
    cursor = conn.execute(
        """
        SELECT
            o.ticker,
            o.side,
            SUM(f.qty) AS qty,
            CAST(SUM(f.qty * f.price_cents) AS REAL) / SUM(f.qty) AS avg_price_cents
        FROM fills AS f
        INNER JOIN orders AS o ON o.id = f.order_id
        GROUP BY o.ticker, o.side
        HAVING SUM(f.qty) > 0
        ORDER BY o.ticker, o.side
        """
    )
    return [
        NetPosition(
            ticker=str(ticker),
            side=str(side),
            qty=int(qty),
            avg_price_cents=float(avg_price_cents),
        )
        for ticker, side, qty, avg_price_cents in cursor.fetchall()
    ]


def fetch_resolutions(conn: sqlite3.Connection) -> dict[str, str]:
    cursor = conn.execute("SELECT ticker, outcome FROM resolutions ORDER BY settled_at")
    return {str(ticker): str(outcome) for ticker, outcome in cursor.fetchall()}


def compute_pnl_summary(
    positions: list[NetPosition],
    resolutions: dict[str, str],
) -> PnLSummary:
    realized_cents = 0
    open_cost_cents = 0
    resolved_count = 0
    open_position_count = 0

    for position in positions:
        outcome = resolutions.get(position.ticker)
        entry_cents = int(round(position.avg_price_cents))
        if outcome is None:
            open_cost_cents += entry_cents * position.qty
            open_position_count += 1
            continue

        won = _position_won(position.side, position.ticker, outcome)
        realized_cents += settlement_pnl_cents(
            position.side,
            entry_cents,
            position.qty,
            won,
        )
        resolved_count += 1

    return PnLSummary(
        realized_cents=realized_cents,
        open_cost_cents=open_cost_cents,
        resolved_count=resolved_count,
        open_position_count=open_position_count,
    )


def exposure_by_cluster(
    positions: list[NetPosition],
    resolutions: dict[str, str],
) -> list[dict[str, Any]]:
    clusters: dict[str, int] = {}
    for position in positions:
        if position.ticker in resolutions:
            continue
        cluster_id = cluster_from_ticker(position.ticker)
        exposure_cents = int(round(position.avg_price_cents * position.qty))
        clusters[cluster_id] = clusters.get(cluster_id, 0) + exposure_cents

    return [
        {
            "cluster": cluster,
            "exposure_usd": exposure_cents / 100.0,
            "exposure_cents": exposure_cents,
        }
        for cluster, exposure_cents in sorted(clusters.items(), key=lambda item: -item[1])
    ]


def capital_utilization(
    positions: list[NetPosition],
    resolutions: dict[str, str],
    starting_capital_usd: float,
    max_portfolio_deployed_usd: float,
) -> dict[str, float]:
    deployed_cents = sum(
        int(round(position.avg_price_cents * position.qty))
        for position in positions
        if position.ticker not in resolutions
    )
    starting_cents = int(starting_capital_usd * 100)
    max_deployed_cents = int(max_portfolio_deployed_usd * 100)
    utilization = deployed_cents / starting_cents if starting_cents > 0 else 0.0
    headroom_cents = max(0, max_deployed_cents - deployed_cents)

    return {
        "deployed_usd": deployed_cents / 100.0,
        "free_usd": max(0.0, (starting_cents - deployed_cents) / 100.0),
        "utilization_pct": utilization * 100.0,
        "max_deployed_usd": max_portfolio_deployed_usd,
        "headroom_usd": headroom_cents / 100.0,
    }


def capital_timeline(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    cursor = conn.execute(
        """
        SELECT
            f.filled_at,
            SUM(f.qty * f.price_cents) AS fill_cost_cents
        FROM fills AS f
        WHERE f.filled_at IS NOT NULL
        GROUP BY f.filled_at
        ORDER BY f.filled_at
        """
    )
    cumulative_cents = 0
    timeline: list[dict[str, Any]] = []
    for filled_at, fill_cost_cents in cursor.fetchall():
        if filled_at is None:
            continue
        cumulative_cents += int(fill_cost_cents or 0)
        timeline.append(
            {
                "filled_at": str(filled_at),
                "deployed_usd": cumulative_cents / 100.0,
            }
        )
    return timeline


def fetch_recent_decisions(conn: sqlite3.Connection, limit: int = 50) -> list[dict[str, Any]]:
    cursor = conn.execute(
        """
        SELECT strategy, ticker, action, reason_json, created_at
        FROM decisions
        ORDER BY created_at DESC, id DESC
        LIMIT ?
        """,
        (limit,),
    )
    return [
        {
            "strategy": strategy,
            "ticker": ticker,
            "action": action,
            "reason_json": reason_json,
            "created_at": created_at,
        }
        for strategy, ticker, action, reason_json, created_at in cursor.fetchall()
    ]


async def load_calibration(db_path: Path) -> dict[str, Any]:
    async with aiosqlite.connect(db_path) as conn:
        rows = await load_resolved_fair_values(conn)
    return compute_calibration(calibration_pairs_from_resolved(rows))


def hibernate_status(config: dict[str, Any], *, today: date | None = None) -> dict[str, Any]:
    hibernate = config.get("hibernate") or {}
    enabled = bool(hibernate.get("enabled", False))
    auto_after_raw = str(hibernate.get("auto_after", "")).strip()
    auto_after = date.fromisoformat(auto_after_raw) if auto_after_raw else None
    current = today or datetime.now(UTC).date()
    auto_triggered = auto_after is not None and current >= auto_after
    active = enabled or auto_triggered

    return {
        "active": active,
        "enabled": enabled,
        "auto_after": auto_after_raw or None,
        "auto_triggered": auto_triggered,
        "days_until_auto": (auto_after - current).days if auto_after and not auto_triggered else 0,
    }


def kill_switch_status() -> dict[str, Any]:
    if not KILL_SWITCH_PATH.exists():
        return {"triggered": False, "triggered_at": None}
    return {
        "triggered": True,
        "triggered_at": KILL_SWITCH_PATH.read_text(encoding="utf-8").strip() or None,
    }


def trigger_kill_switch() -> None:
    KILL_SWITCH_PATH.parent.mkdir(parents=True, exist_ok=True)
    KILL_SWITCH_PATH.write_text(datetime.now(UTC).isoformat(), encoding="utf-8")


def render() -> None:
    import streamlit as st

    st.set_page_config(page_title="Soccer Bot Dashboard", layout="wide")
    st.title("Soccer Bot — Operator Dashboard")

    config = load_yaml_config()
    risk = config.get("risk") or {}
    starting_capital_usd = float(risk.get("starting_capital_usd", 2000))
    max_portfolio_deployed_usd = float(risk.get("max_portfolio_deployed_usd", 1600))

    db_path = DEFAULT_DB_PATH
    if not db_path.exists():
        st.warning(f"No database at `{db_path}`. Start the bot to create `data/bot.db`.")
        st.stop()

    @st.cache_data(ttl=30)
    def _load_snapshot(_db_mtime: float) -> dict[str, Any]:
        del _db_mtime
        with open_readonly_db(db_path) as conn:
            positions = fetch_net_positions(conn)
            resolutions = fetch_resolutions(conn)
            pnl = compute_pnl_summary(positions, resolutions)
            exposure = exposure_by_cluster(positions, resolutions)
            capital = capital_utilization(
                positions,
                resolutions,
                starting_capital_usd,
                max_portfolio_deployed_usd,
            )
            timeline = capital_timeline(conn)
            decisions = fetch_recent_decisions(conn)
        calibration = asyncio.run(load_calibration(db_path))
        return {
            "positions": positions,
            "resolutions": resolutions,
            "pnl": pnl,
            "exposure": exposure,
            "capital": capital,
            "timeline": timeline,
            "decisions": decisions,
            "calibration": calibration,
        }

    snapshot = _load_snapshot(db_path.stat().st_mtime)
    pnl: PnLSummary = snapshot["pnl"]
    capital: dict[str, float] = snapshot["capital"]
    calibration: dict[str, Any] = snapshot["calibration"]

    status_col, kill_col = st.columns([3, 1])
    with status_col:
        hibernate = hibernate_status(config)
        if hibernate["active"]:
            st.error("Hibernate mode active — strategies should be stopped.")
        else:
            days = hibernate["days_until_auto"]
            st.info(
                f"Hibernate inactive. Auto-hibernate on {hibernate['auto_after']} "
                f"({days} day(s) remaining)."
            )
    with kill_col:
        ks = kill_switch_status()
        if ks["triggered"]:
            st.error(f"Kill switch triggered at {ks['triggered_at']}")
        else:
            st.success("Kill switch clear")

    st.subheader("Live P&L")
    pnl_col1, pnl_col2, pnl_col3, pnl_col4 = st.columns(4)
    pnl_col1.metric("Realized P&L", f"${pnl.realized_cents / 100:,.2f}")
    pnl_col2.metric("Open cost basis", f"${pnl.open_cost_cents / 100:,.2f}")
    pnl_col3.metric("Resolved positions", pnl.resolved_count)
    pnl_col4.metric("Open positions", pnl.open_position_count)

    left, right = st.columns(2)

    with left:
        st.subheader("Exposure by cluster")
        exposure_rows = snapshot["exposure"]
        if exposure_rows:
            st.dataframe(exposure_rows, use_container_width=True, hide_index=True)
        else:
            st.caption("No open exposure.")

    with right:
        st.subheader("Capital utilization")
        cap_col1, cap_col2 = st.columns(2)
        cap_col1.metric("Deployed", f"${capital['deployed_usd']:,.2f}")
        cap_col2.metric("Utilization", f"{capital['utilization_pct']:.1f}%")
        st.progress(min(capital["utilization_pct"] / 100.0, 1.0))
        st.caption(
            f"Free: ${capital['free_usd']:,.2f} · "
            f"Headroom to cap (${capital['max_deployed_usd']:,.0f}): "
            f"${capital['headroom_usd']:,.2f}"
        )

        timeline = snapshot["timeline"]
        if timeline:
            import pandas as pd

            chart_df = pd.DataFrame(timeline).set_index("filled_at")[["deployed_usd"]]
            st.line_chart(chart_df)
        else:
            st.caption("No fills recorded yet.")

    st.subheader("Calibration")
    if calibration["n_samples"] == 0:
        st.caption("No resolved fair-value pairs yet.")
    else:
        cal_col1, cal_col2, cal_col3 = st.columns(3)
        cal_col1.metric("Samples", calibration["n_samples"])
        cal_col2.metric("Brier score", f"{calibration['brier_score']:.4f}")
        cal_col3.metric("Log loss", f"{calibration['log_loss']:.4f}")

        chart_rows = [
            {
                "mean_predicted": row["mean_predicted"],
                "mean_observed": row["mean_observed"],
            }
            for row in calibration["reliability_bins"]
            if row["count"] > 0
            and row["mean_predicted"] is not None
            and row["mean_observed"] is not None
        ]
        if chart_rows:
            st.caption("Reliability diagram (predicted vs observed by bin)")
            st.scatter_chart(
                chart_rows,
                x="mean_predicted",
                y="mean_observed",
            )

    st.subheader("Recent decisions")
    decisions = snapshot["decisions"]
    if decisions:
        st.dataframe(decisions, use_container_width=True, hide_index=True)
    else:
        st.caption("No decisions logged yet.")

    st.subheader("Controls")
    if st.button("Activate kill switch", type="primary"):
        trigger_kill_switch()
        st.rerun()


if __name__ == "__main__":
    render()
