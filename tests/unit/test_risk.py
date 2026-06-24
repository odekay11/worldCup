"""Task 22: full risk manager gates (FR-28–31) and kill switch."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from soccer_bot.execution.paper_broker import PaperBroker
from soccer_bot.risk.calendar import CapitalCalendar
from soccer_bot.risk.kill_switch import KillSwitch, KillSwitchConfig, OpenPosition
from soccer_bot.risk.manager import RiskConfig, RiskDecision, RiskManager, TradeIntent


def _default_config() -> RiskConfig:
    return RiskConfig(
        starting_capital_usd=2000.0,
        max_single_market_usd=100.0,
        max_portfolio_deployed_usd=1600.0,
        max_cluster_usd=300.0,
        max_long_dated_pct=0.40,
        long_dated_days=7,
        daily_loss_halt_usd=100.0,
        drawdown_halt_pct=0.15,
        kelly_fraction=0.25,
    )


def _intent(
    *,
    ticker: str = "KXMATCH-USA-ENG-H",
    cluster_id: str = "KXMATCH-USA-ENG",
    qty: int = 100,
    price_cents: int = 50,
    resolution_time: datetime | None = None,
) -> TradeIntent:
    return TradeIntent(
        ticker=ticker,
        side="yes",
        qty=qty,
        price_cents=price_cents,
        cluster_id=cluster_id,
        resolution_time=resolution_time,
    )


class TestRiskManagerGates:
    def test_allows_trade_within_all_limits(self) -> None:
        manager = RiskManager(config=_default_config())
        decision = manager.check_intent(_intent(qty=100, price_cents=50))
        assert decision.allowed is True
        assert decision.reason == ""

    def test_denies_when_single_market_cap_exceeded(self) -> None:
        manager = RiskManager(config=_default_config())
        manager.register_exposure(
            "KXMATCH-USA-ENG-H",
            cluster_id="KXMATCH-USA-ENG",
            amount_cents=60_00,
        )
        decision = manager.check_intent(_intent(qty=100, price_cents=50))
        assert decision.allowed is False
        assert "single market" in decision.reason.lower()

    def test_denies_when_portfolio_cap_exceeded(self) -> None:
        manager = RiskManager(config=_default_config())
        manager.register_exposure(
            "OTHER-A",
            cluster_id="CLUSTER-A",
            amount_cents=1550_00,
        )
        decision = manager.check_intent(
            _intent(ticker="OTHER-B", cluster_id="CLUSTER-B", qty=100, price_cents=60)
        )
        assert decision.allowed is False
        assert "portfolio" in decision.reason.lower()

    def test_denies_when_cluster_cap_exceeded(self) -> None:
        manager = RiskManager(config=_default_config())
        manager.register_exposure(
            "KXMATCH-USA-ENG-H",
            cluster_id="KXMATCH-USA-ENG",
            amount_cents=260_00,
        )
        decision = manager.check_intent(
            _intent(
                ticker="KXMATCH-USA-ENG-D",
                cluster_id="KXMATCH-USA-ENG",
                qty=100,
                price_cents=50,
            )
        )
        assert decision.allowed is False
        assert "cluster" in decision.reason.lower()

    def test_denies_when_long_dated_lockup_exceeded(self) -> None:
        manager = RiskManager(config=_default_config())
        far = datetime.now(UTC) + timedelta(days=30)
        manager.register_exposure(
            "LONG-A",
            cluster_id="CLUSTER-A",
            amount_cents=760_00,
            resolution_time=far,
        )
        decision = manager.check_intent(
            _intent(
                ticker="LONG-B",
                cluster_id="CLUSTER-B",
                qty=100,
                price_cents=50,
                resolution_time=far,
            )
        )
        assert decision.allowed is False
        assert "long-dated" in decision.reason.lower()

    def test_allows_near_term_trade_when_long_dated_cap_full(self) -> None:
        manager = RiskManager(config=_default_config())
        far = datetime.now(UTC) + timedelta(days=30)
        soon = datetime.now(UTC) + timedelta(days=2)
        manager.register_exposure(
            "LONG-A",
            cluster_id="CLUSTER-A",
            amount_cents=750_00,
            resolution_time=far,
        )
        decision = manager.check_intent(
            _intent(
                ticker="SHORT-B",
                cluster_id="CLUSTER-B",
                qty=100,
                price_cents=50,
                resolution_time=soon,
            )
        )
        assert decision.allowed is True

    def test_denies_when_daily_loss_halt_hit(self) -> None:
        manager = RiskManager(config=_default_config())
        manager.update_daily_pnl(-100.0)
        decision = manager.check_intent(_intent())
        assert decision.allowed is False
        assert "daily loss" in decision.reason.lower()

    def test_denies_when_drawdown_halt_hit(self) -> None:
        manager = RiskManager(config=_default_config())
        manager.update_equity(1700.0)
        decision = manager.check_intent(_intent())
        assert decision.allowed is False
        assert "drawdown" in decision.reason.lower()

    def test_denies_when_kill_switch_triggered(self) -> None:
        kill_switch = KillSwitch(KillSwitchConfig())
        kill_switch.trigger("operator halt")
        manager = RiskManager(config=_default_config(), kill_switch=kill_switch)
        decision = manager.check_intent(_intent())
        assert decision.allowed is False
        assert "kill switch" in decision.reason.lower()

    def test_approve_trade_records_exposure_on_calendar(self) -> None:
        calendar = CapitalCalendar()
        manager = RiskManager(config=_default_config(), calendar=calendar)
        until = datetime.now(UTC) + timedelta(days=1)
        intent = _intent(qty=40, price_cents=50, resolution_time=until)
        decision = manager.approve_trade(intent, lock_until=until)
        assert decision.allowed is True
        assert decision.qty == 40
        assert calendar.is_locked("KXMATCH-USA-ENG-H")
        assert calendar.deployed_capital() == 40 * 50

    def test_approve_trade_denied_does_not_record_exposure(self) -> None:
        calendar = CapitalCalendar()
        manager = RiskManager(config=_default_config(), calendar=calendar)
        manager.register_exposure("KXMATCH-USA-ENG-H", "KXMATCH-USA-ENG", 95_00)
        decision = manager.approve_trade(_intent(qty=20, price_cents=50))
        assert decision.allowed is False
        assert calendar.deployed_capital() == 0
        # $0.50 more on the same ticker fits under $100 cap only if the deny did not add exposure.
        follow_up = manager.check_intent(_intent(qty=1, price_cents=50))
        assert follow_up.allowed is True

    def test_size_position_returns_zero_when_halted(self) -> None:
        manager = RiskManager(config=_default_config())
        manager.update_daily_pnl(-150.0)
        assert manager.size_position(p_fair=0.60, market_price_cents=50) == 0


class TestKillSwitch:
    def test_trigger_halts_new_orders_via_risk_manager(self) -> None:
        kill_switch = KillSwitch(KillSwitchConfig())
        manager = RiskManager(config=_default_config(), kill_switch=kill_switch)
        kill_switch.trigger("test")
        assert manager.check_intent(_intent()).allowed is False

    @pytest.mark.asyncio
    async def test_flatten_unwinds_positions_within_slippage(self) -> None:
        broker = PaperBroker(fill_model="touch_cross")
        broker.on_book_update("POS-A", yes_ask=40, no_ask=60, no_size_at_price=100)
        broker.on_book_update("POS-B", yes_ask=40, no_ask=60, no_size_at_price=100)
        await broker.place_limit("POS-A", side="yes", price_cents=45, qty=10)
        await broker.place_limit("POS-B", side="yes", price_cents=45, qty=5)

        kill_switch = KillSwitch(KillSwitchConfig(max_unwind_slippage_cents=5))
        kill_switch.trigger("halt")
        positions = [
            OpenPosition("POS-A", "yes", 10, 45),
            OpenPosition("POS-B", "yes", 5, 45),
        ]
        result = await kill_switch.flatten(positions, broker)
        assert result.action == "unwound"
        assert broker.position("POS-A").qty == 0
        assert broker.position("POS-B").qty == 0

    @pytest.mark.asyncio
    async def test_flatten_holds_when_slippage_exceeded(self) -> None:
        broker = PaperBroker(fill_model="touch_cross")
        broker.on_book_update("POS-A", yes_ask=40, no_ask=66, no_size_at_price=100)
        await broker.place_limit("POS-A", side="yes", price_cents=45, qty=10)

        alerts: list[str] = []
        kill_switch = KillSwitch(
            KillSwitchConfig(
                max_unwind_slippage_cents=5,
                hold_if_slippage_exceeded=True,
            )
        )
        kill_switch.trigger("halt")
        result = await kill_switch.flatten(
            [OpenPosition("POS-A", "yes", 10, 45)],
            broker,
            on_alert=alerts.append,
        )
        assert result.action == "held"
        assert result.legs_held == ["POS-A"]
        assert broker.position("POS-A").qty == 10
        assert alerts

    @pytest.mark.asyncio
    async def test_flatten_forces_unwind_when_hold_disabled(self) -> None:
        broker = PaperBroker(fill_model="touch_cross")
        broker.on_book_update("POS-A", yes_ask=40, no_ask=66, no_size_at_price=100)
        await broker.place_limit("POS-A", side="yes", price_cents=45, qty=10)

        kill_switch = KillSwitch(
            KillSwitchConfig(
                max_unwind_slippage_cents=5,
                hold_if_slippage_exceeded=False,
            )
        )
        kill_switch.trigger("halt")
        result = await kill_switch.flatten(
            [OpenPosition("POS-A", "yes", 10, 45)],
            broker,
        )
        assert result.action == "unwound"
        assert broker.position("POS-A").qty == 0

    @pytest.mark.asyncio
    async def test_flatten_skipped_when_disabled(self) -> None:
        broker = PaperBroker(fill_model="touch_cross")
        kill_switch = KillSwitch(KillSwitchConfig(flatten_on_trigger=False))
        kill_switch.trigger("halt")
        result = await kill_switch.flatten(
            [OpenPosition("POS-A", "yes", 10, 45)],
            broker,
        )
        assert result.action == "skipped"
