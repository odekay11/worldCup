from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from soccer_bot.risk.calendar import CapitalCalendar

if TYPE_CHECKING:
    from soccer_bot.risk.kill_switch import KillSwitch


@dataclass(frozen=True)
class RiskConfig:
    starting_capital_usd: float = 2000.0
    max_single_market_usd: float = 100.0
    max_portfolio_deployed_usd: float = 1600.0
    max_cluster_usd: float = 300.0
    max_long_dated_pct: float = 0.40
    long_dated_days: int = 7
    daily_loss_halt_usd: float = 100.0
    drawdown_halt_pct: float = 0.15
    kelly_fraction: float = 0.25


@dataclass(frozen=True)
class TradeIntent:
    ticker: str
    side: str
    qty: int
    price_cents: int
    cluster_id: str = ""
    resolution_time: datetime | None = None


@dataclass(frozen=True)
class RiskDecision:
    allowed: bool
    reason: str = ""
    qty: int = 0


@dataclass
class _Exposure:
    amount_cents: int
    cluster_id: str
    resolution_time: datetime | None = None


class KellySizer:
    """Fractional Kelly contract sizing for binary YES positions (FR-16).

    Computes a bankroll fraction ``kelly_fraction * edge / variance``, scales
    by ``free_capital_usd`` to get target notional, then converts to contracts
    at the market price. Variance uses the Bernoulli proxy ``p_fair * (1 - p_fair)``
    (unit variance of a {0,1} outcome with mean ``p_fair``), which matches
    standard binary-outcome Kelly sizing when payoff is normalized to $1.
    """

    @staticmethod
    def size(
        p_fair: float,
        market_price_cents: int,
        kelly_fraction: float,
        max_single_market_usd: float,
        free_capital_usd: float,
    ) -> int:
        if market_price_cents <= 0:
            return 0

        market_price = market_price_cents / 100.0
        edge = p_fair - market_price
        if edge <= 0.0:
            return 0

        variance = p_fair * (1.0 - p_fair)
        if variance <= 0.0:
            return 0

        kelly_bankroll_fraction = kelly_fraction * edge / variance
        target_notional_usd = kelly_bankroll_fraction * free_capital_usd
        raw_qty = int(target_notional_usd / market_price)

        max_qty_market = int(max_single_market_usd / market_price)
        max_qty_capital = int(free_capital_usd / market_price)

        return max(0, min(raw_qty, max_qty_market, max_qty_capital))


def _intent_notional_cents(intent: TradeIntent) -> int:
    return intent.qty * intent.price_cents


def _is_long_dated(
    resolution_time: datetime | None,
    *,
    now: datetime,
    long_dated_days: int,
) -> bool:
    if resolution_time is None:
        return False
    threshold = now + timedelta(days=long_dated_days)
    resolved = resolution_time
    if resolved.tzinfo is None:
        resolved = resolved.replace(tzinfo=UTC)
    return resolved > threshold


class RiskManager:
    """Portfolio risk gates for trade intents (FR-28–31)."""

    def __init__(
        self,
        config: RiskConfig,
        calendar: CapitalCalendar | None = None,
        kill_switch: KillSwitch | None = None,
        *,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self._config = config
        self._calendar = calendar
        self._kill_switch = kill_switch
        self._sizer = KellySizer()
        self._now = now or (lambda: datetime.now(UTC))
        self._exposures: dict[str, _Exposure] = {}
        self._daily_pnl_usd: float = 0.0
        self._peak_equity_usd: float = config.starting_capital_usd
        self._current_equity_usd: float = config.starting_capital_usd

    def free_capital_usd(self) -> float:
        deployed_cents = self._calendar.deployed_capital() if self._calendar else 0
        return self._config.starting_capital_usd - (deployed_cents / 100.0)

    def update_daily_pnl(self, pnl_usd: float) -> None:
        self._daily_pnl_usd = pnl_usd

    def update_equity(self, equity_usd: float) -> None:
        self._current_equity_usd = equity_usd
        if equity_usd > self._peak_equity_usd:
            self._peak_equity_usd = equity_usd

    def register_exposure(
        self,
        ticker: str,
        cluster_id: str,
        amount_cents: int,
        *,
        resolution_time: datetime | None = None,
    ) -> None:
        existing = self._exposures.get(ticker)
        if existing is None:
            self._exposures[ticker] = _Exposure(
                amount_cents=amount_cents,
                cluster_id=cluster_id,
                resolution_time=resolution_time,
            )
            return
        self._exposures[ticker] = _Exposure(
            amount_cents=existing.amount_cents + amount_cents,
            cluster_id=cluster_id or existing.cluster_id,
            resolution_time=resolution_time or existing.resolution_time,
        )

    def check_intent(self, intent: TradeIntent) -> RiskDecision:
        halt_reason = self._halt_reason()
        if halt_reason is not None:
            return RiskDecision(False, halt_reason)

        if intent.qty <= 0 or intent.price_cents <= 0:
            return RiskDecision(False, "invalid intent quantity or price")

        notional_cents = _intent_notional_cents(intent)
        notional_usd = notional_cents / 100.0

        market_exposure_usd = self._market_exposure_usd(intent.ticker)
        if market_exposure_usd + notional_usd > self._config.max_single_market_usd:
            return RiskDecision(False, "single market exposure cap exceeded")

        portfolio_exposure_usd = self._portfolio_exposure_usd()
        if portfolio_exposure_usd + notional_usd > self._config.max_portfolio_deployed_usd:
            return RiskDecision(False, "portfolio deployment cap exceeded")

        cluster_id = intent.cluster_id or intent.ticker
        cluster_exposure_usd = self._cluster_exposure_usd(cluster_id)
        if cluster_exposure_usd + notional_usd > self._config.max_cluster_usd:
            return RiskDecision(False, "cluster exposure cap exceeded")

        if _is_long_dated(
            intent.resolution_time,
            now=self._now(),
            long_dated_days=self._config.long_dated_days,
        ):
            long_dated_usd = self._long_dated_exposure_usd()
            cap_usd = self._config.starting_capital_usd * self._config.max_long_dated_pct
            if long_dated_usd + notional_usd > cap_usd:
                return RiskDecision(False, "long-dated capital lockup cap exceeded")

        return RiskDecision(True, "", intent.qty)

    def approve_trade(
        self,
        intent: TradeIntent,
        *,
        lock_until: datetime | None = None,
    ) -> RiskDecision:
        decision = self.check_intent(intent)
        if not decision.allowed:
            return decision

        notional_cents = _intent_notional_cents(intent)
        cluster_id = intent.cluster_id or intent.ticker
        self.register_exposure(
            intent.ticker,
            cluster_id,
            notional_cents,
            resolution_time=intent.resolution_time,
        )
        if self._calendar is not None:
            until = lock_until or intent.resolution_time or self._now() + timedelta(days=1)
            self._calendar.lock_capital(intent.ticker, notional_cents, until)

        return RiskDecision(True, "", intent.qty)

    def size_position(self, p_fair: float, market_price_cents: int) -> int:
        if self._halt_reason() is not None:
            return 0
        return self._sizer.size(
            p_fair=p_fair,
            market_price_cents=market_price_cents,
            kelly_fraction=self._config.kelly_fraction,
            max_single_market_usd=self._config.max_single_market_usd,
            free_capital_usd=self.free_capital_usd(),
        )

    def _halt_reason(self) -> str | None:
        if self._kill_switch is not None and self._kill_switch.is_triggered:
            return "kill switch active"
        if self._daily_pnl_usd <= -self._config.daily_loss_halt_usd:
            return "daily loss halt triggered"
        drawdown = (self._peak_equity_usd - self._current_equity_usd) / self._peak_equity_usd
        if drawdown >= self._config.drawdown_halt_pct:
            return "drawdown halt triggered"
        return None

    def _market_exposure_usd(self, ticker: str) -> float:
        exposure = self._exposures.get(ticker)
        if exposure is None:
            return 0.0
        return exposure.amount_cents / 100.0

    def _portfolio_exposure_usd(self) -> float:
        return sum(item.amount_cents for item in self._exposures.values()) / 100.0

    def _cluster_exposure_usd(self, cluster_id: str) -> float:
        total_cents = sum(
            item.amount_cents
            for item in self._exposures.values()
            if item.cluster_id == cluster_id
        )
        return total_cents / 100.0

    def _long_dated_exposure_usd(self) -> float:
        now = self._now()
        total_cents = sum(
            item.amount_cents
            for item in self._exposures.values()
            if _is_long_dated(
                item.resolution_time,
                now=now,
                long_dated_days=self._config.long_dated_days,
            )
        )
        return total_cents / 100.0
