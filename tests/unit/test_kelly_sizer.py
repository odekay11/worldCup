"""Unit tests for fractional Kelly position sizing (FR-16/18)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from soccer_bot.risk.calendar import CapitalCalendar
from soccer_bot.risk.manager import KellySizer, RiskConfig, RiskManager


class TestKellySizer:
    def test_positive_edge_sizes_with_fractional_kelly(self) -> None:
        # p_fair=0.60, price=50c -> edge=0.10, var=0.24, f=0.25*0.10/0.24≈0.104
        # target_notional≈208.33 USD -> raw qty=416, capped at $100 market -> 200
        qty = KellySizer.size(
            p_fair=0.60,
            market_price_cents=50,
            kelly_fraction=0.25,
            max_single_market_usd=100.0,
            free_capital_usd=2000.0,
        )
        assert qty == 200

    def test_negative_edge_returns_zero(self) -> None:
        qty = KellySizer.size(
            p_fair=0.40,
            market_price_cents=50,
            kelly_fraction=0.25,
            max_single_market_usd=100.0,
            free_capital_usd=2000.0,
        )
        assert qty == 0

    def test_zero_edge_returns_zero(self) -> None:
        qty = KellySizer.size(
            p_fair=0.50,
            market_price_cents=50,
            kelly_fraction=0.25,
            max_single_market_usd=100.0,
            free_capital_usd=2000.0,
        )
        assert qty == 0

    def test_free_capital_cap_binds(self) -> None:
        # Large edge with only $10 free -> Kelly wants more than floor(10/0.40)=25
        qty = KellySizer.size(
            p_fair=0.99,
            market_price_cents=40,
            kelly_fraction=0.25,
            max_single_market_usd=100.0,
            free_capital_usd=10.0,
        )
        assert qty == 25

    def test_max_single_market_cap_binds(self) -> None:
        # Large Kelly raw qty, but $50 cap at 25c -> floor(50/0.25)=200
        qty = KellySizer.size(
            p_fair=0.80,
            market_price_cents=25,
            kelly_fraction=0.50,
            max_single_market_usd=50.0,
            free_capital_usd=5000.0,
        )
        assert qty == 200

    def test_zero_variance_returns_zero(self) -> None:
        assert (
            KellySizer.size(
                p_fair=0.0,
                market_price_cents=10,
                kelly_fraction=0.25,
                max_single_market_usd=100.0,
                free_capital_usd=2000.0,
            )
            == 0
        )
        assert (
            KellySizer.size(
                p_fair=1.0,
                market_price_cents=90,
                kelly_fraction=0.25,
                max_single_market_usd=100.0,
                free_capital_usd=2000.0,
            )
            == 0
        )

    def test_invalid_price_returns_zero(self) -> None:
        assert (
            KellySizer.size(
                p_fair=0.60,
                market_price_cents=0,
                kelly_fraction=0.25,
                max_single_market_usd=100.0,
                free_capital_usd=2000.0,
            )
            == 0
        )


class TestRiskManager:
    def test_size_position_delegates_to_kelly_sizer(self) -> None:
        config = RiskConfig(
            starting_capital_usd=2000.0,
            max_single_market_usd=100.0,
            kelly_fraction=0.25,
        )
        manager = RiskManager(config=config)
        qty = manager.size_position(p_fair=0.60, market_price_cents=50)
        assert qty == 200

    def test_size_position_uses_deployed_capital_from_calendar(self) -> None:
        config = RiskConfig(
            starting_capital_usd=2000.0,
            max_single_market_usd=100.0,
            kelly_fraction=0.25,
        )
        calendar = CapitalCalendar()
        calendar.lock_capital(
            "KXMATCH-USA-ENG-H",
            amount_cents=1990_00,
            until=datetime.now(UTC) + timedelta(hours=2),
        )
        manager = RiskManager(config=config, calendar=calendar)
        qty = manager.size_position(p_fair=0.99, market_price_cents=40)
        # Only $10 free -> floor(10/0.40)=25
        assert qty == 25
