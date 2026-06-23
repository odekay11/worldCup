from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from soccer_bot.alerts import (
    EVENT_FEED_DISCONNECT,
    EVENT_KILL_SWITCH,
    EVENT_RISK_LIMIT,
    AlertConfig,
    AlertService,
)


def test_alert_config_from_dict_defaults() -> None:
    config = AlertConfig.from_dict(None)
    assert config.enabled is False
    assert config.webhook_url_env == "ALERT_WEBHOOK_URL"
    assert config.feed_disconnect_sec == 300


def test_alert_config_from_dict_overrides() -> None:
    config = AlertConfig.from_dict(
        {
            "enabled": True,
            "webhook_url_env": "CUSTOM_WEBHOOK",
            "feed_disconnect_sec": 120,
        }
    )
    assert config.enabled is True
    assert config.webhook_url_env == "CUSTOM_WEBHOOK"
    assert config.feed_disconnect_sec == 120


def test_webhook_url_reads_from_env() -> None:
    service = AlertService(
        config=AlertConfig(enabled=True),
        _env={"ALERT_WEBHOOK_URL": "https://example.logic.azure.com/webhook"},
    )
    assert service.webhook_url() == "https://example.logic.azure.com/webhook"


def test_webhook_url_missing_when_env_empty() -> None:
    service = AlertService(config=AlertConfig(enabled=True), _env={})
    assert service.webhook_url() is None


@pytest.mark.asyncio
async def test_kill_switch_noop_when_disabled() -> None:
    service = AlertService(
        config=AlertConfig(enabled=False),
        _env={"ALERT_WEBHOOK_URL": "https://example.logic.azure.com/webhook"},
    )
    with patch("soccer_bot.alerts.httpx.AsyncClient") as mock_client:
        sent = await service.kill_switch_triggered("manual")
    assert sent is False
    mock_client.assert_not_called()


@pytest.mark.asyncio
async def test_kill_switch_noop_when_url_missing() -> None:
    service = AlertService(config=AlertConfig(enabled=True), _env={})
    with patch("soccer_bot.alerts.httpx.AsyncClient") as mock_client:
        sent = await service.kill_switch_triggered("manual")
    assert sent is False
    mock_client.assert_not_called()


def _mock_httpx_post() -> tuple[AsyncMock, MagicMock]:
    mock_response = MagicMock()
    mock_response.raise_for_status = MagicMock()

    mock_http = AsyncMock()
    mock_http.post.return_value = mock_response

    mock_client_ctx = AsyncMock()
    mock_client_ctx.__aenter__.return_value = mock_http
    mock_client_ctx.__aexit__.return_value = None
    return mock_client_ctx, mock_http


@pytest.mark.asyncio
async def test_kill_switch_posts_json_payload() -> None:
    service = AlertService(
        config=AlertConfig(enabled=True),
        _env={"ALERT_WEBHOOK_URL": "https://example.logic.azure.com/webhook"},
    )
    mock_client_ctx, mock_http = _mock_httpx_post()

    with patch("soccer_bot.alerts.httpx.AsyncClient", return_value=mock_client_ctx):
        sent = await service.kill_switch_triggered("operator", source="dashboard")

    assert sent is True
    mock_http.post.assert_awaited_once()
    call_kwargs = mock_http.post.await_args.kwargs
    assert call_kwargs["json"]["event"] == EVENT_KILL_SWITCH
    assert "Kill switch triggered: operator" in call_kwargs["json"]["message"]
    assert call_kwargs["json"]["details"]["reason"] == "operator"
    assert call_kwargs["json"]["details"]["source"] == "dashboard"
    assert "timestamp" in call_kwargs["json"]


@pytest.mark.asyncio
async def test_risk_limit_breach_posts_json_payload() -> None:
    service = AlertService(
        config=AlertConfig(enabled=True),
        _env={"ALERT_WEBHOOK_URL": "https://example.logic.azure.com/webhook"},
    )
    mock_client_ctx, mock_http = _mock_httpx_post()

    with patch("soccer_bot.alerts.httpx.AsyncClient", return_value=mock_client_ctx):
        sent = await service.risk_limit_breach("daily_loss_halt", current_usd=105.0)

    assert sent is True
    payload = mock_http.post.await_args.kwargs["json"]
    assert payload["event"] == EVENT_RISK_LIMIT
    assert "daily_loss_halt" in payload["message"]
    assert payload["details"]["limit_name"] == "daily_loss_halt"
    assert payload["details"]["current_usd"] == 105.0


@pytest.mark.asyncio
async def test_feed_disconnect_posts_json_payload() -> None:
    service = AlertService(
        config=AlertConfig(enabled=True, feed_disconnect_sec=300),
        _env={"ALERT_WEBHOOK_URL": "https://example.logic.azure.com/webhook"},
    )
    mock_client_ctx, mock_http = _mock_httpx_post()

    with patch("soccer_bot.alerts.httpx.AsyncClient", return_value=mock_client_ctx):
        sent = await service.feed_disconnect("api-football", 310.0)

    assert sent is True
    payload = mock_http.post.await_args.kwargs["json"]
    assert payload["event"] == EVENT_FEED_DISCONNECT
    assert "api-football" in payload["message"]
    assert payload["details"]["provider"] == "api-football"
    assert payload["details"]["disconnect_sec"] == 310.0
    assert payload["details"]["threshold_sec"] == 300


@pytest.mark.asyncio
async def test_check_feed_disconnect_no_alert_before_threshold() -> None:
    now = datetime(2026, 6, 23, 12, 0, 0, tzinfo=UTC)
    service = AlertService(
        config=AlertConfig(enabled=True, feed_disconnect_sec=300),
        _env={"ALERT_WEBHOOK_URL": "https://example.logic.azure.com/webhook"},
    )
    service.record_feed_success(at=now - timedelta(seconds=120))

    with patch("soccer_bot.alerts.httpx.AsyncClient") as mock_client:
        sent = await service.check_feed_disconnect("api-football", now=now)

    assert sent is False
    mock_client.assert_not_called()


@pytest.mark.asyncio
async def test_check_feed_disconnect_alerts_after_threshold() -> None:
    now = datetime(2026, 6, 23, 12, 0, 0, tzinfo=UTC)
    service = AlertService(
        config=AlertConfig(enabled=True, feed_disconnect_sec=300),
        _env={"ALERT_WEBHOOK_URL": "https://example.logic.azure.com/webhook"},
    )
    service.record_feed_success(at=now - timedelta(seconds=301))
    mock_client_ctx, mock_http = _mock_httpx_post()

    with patch("soccer_bot.alerts.httpx.AsyncClient", return_value=mock_client_ctx):
        sent = await service.check_feed_disconnect("api-football", now=now)

    assert sent is True
    mock_http.post.assert_awaited_once()


@pytest.mark.asyncio
async def test_check_feed_disconnect_dedupes_until_reconnect() -> None:
    now = datetime(2026, 6, 23, 12, 0, 0, tzinfo=UTC)
    service = AlertService(
        config=AlertConfig(enabled=True, feed_disconnect_sec=300),
        _env={"ALERT_WEBHOOK_URL": "https://example.logic.azure.com/webhook"},
    )
    service.record_feed_success(at=now - timedelta(seconds=400))
    mock_client_ctx, mock_http = _mock_httpx_post()

    with patch("soccer_bot.alerts.httpx.AsyncClient", return_value=mock_client_ctx):
        first = await service.check_feed_disconnect("api-football", now=now)
        second = await service.check_feed_disconnect("api-football", now=now + timedelta(seconds=60))

    assert first is True
    assert second is False
    mock_http.post.assert_awaited_once()

    service.record_feed_success(at=now + timedelta(seconds=60))
    with patch("soccer_bot.alerts.httpx.AsyncClient", return_value=mock_client_ctx):
        third = await service.check_feed_disconnect(
            "api-football",
            now=now + timedelta(seconds=700),
        )

    assert third is True
    assert mock_http.post.await_count == 2


@pytest.mark.asyncio
async def test_from_dict_factory() -> None:
    service = AlertService.from_dict(
        {"enabled": True, "feed_disconnect_sec": 300},
        env={"ALERT_WEBHOOK_URL": "https://example.logic.azure.com/webhook"},
    )
    mock_client_ctx, mock_http = _mock_httpx_post()

    with patch("soccer_bot.alerts.httpx.AsyncClient", return_value=mock_client_ctx):
        sent = await service.kill_switch_triggered("test")

    assert sent is True
    assert service.config.enabled is True
    mock_http.post.assert_awaited_once()
