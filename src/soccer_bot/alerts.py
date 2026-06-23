from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Mapping

import httpx

EVENT_KILL_SWITCH = "kill_switch_triggered"
EVENT_RISK_LIMIT = "risk_limit_breach"
EVENT_FEED_DISCONNECT = "feed_disconnect"
EVENT_HIBERNATE_ENTERED = "hibernate_entered"


@dataclass(frozen=True)
class AlertConfig:
    enabled: bool = False
    webhook_url_env: str = "ALERT_WEBHOOK_URL"
    feed_disconnect_sec: int = 300

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any] | None) -> AlertConfig:
        if not raw:
            return cls()
        return cls(
            enabled=bool(raw.get("enabled", False)),
            webhook_url_env=str(raw.get("webhook_url_env", "ALERT_WEBHOOK_URL")),
            feed_disconnect_sec=int(raw.get("feed_disconnect_sec", 300)),
        )


@dataclass
class AlertService:
    """Azure Logic Apps-compatible webhook alerts (FR-35)."""

    config: AlertConfig
    _env: Mapping[str, str] = field(default_factory=os.environ.copy)
    _last_feed_at: datetime | None = None
    _feed_disconnect_alerted: bool = False

    @classmethod
    def from_dict(
        cls,
        raw: Mapping[str, Any] | None,
        *,
        env: Mapping[str, str] | None = None,
    ) -> AlertService:
        return cls(config=AlertConfig.from_dict(raw), _env=env or os.environ)

    def webhook_url(self) -> str | None:
        url = self._env.get(self.config.webhook_url_env, "").strip()
        return url or None

    def record_feed_success(self, *, at: datetime | None = None) -> None:
        self._last_feed_at = at or datetime.now(UTC)
        self._feed_disconnect_alerted = False

    async def kill_switch_triggered(self, reason: str, **details: Any) -> bool:
        message = f"Kill switch triggered: {reason}"
        return await self._send(EVENT_KILL_SWITCH, message, reason=reason, **details)

    async def hibernate_entered(self, reason: str, **details: Any) -> bool:
        message = f"Hibernate mode entered: {reason}"
        return await self._send(EVENT_HIBERNATE_ENTERED, message, reason=reason, **details)

    async def risk_limit_breach(self, limit_name: str, **details: Any) -> bool:
        message = f"Risk limit breached: {limit_name}"
        return await self._send(EVENT_RISK_LIMIT, message, limit_name=limit_name, **details)

    async def feed_disconnect(self, provider: str, disconnect_sec: float, **details: Any) -> bool:
        message = (
            f"Feed disconnected for {disconnect_sec:.0f}s "
            f"(threshold {self.config.feed_disconnect_sec}s): {provider}"
        )
        return await self._send(
            EVENT_FEED_DISCONNECT,
            message,
            provider=provider,
            disconnect_sec=disconnect_sec,
            threshold_sec=self.config.feed_disconnect_sec,
            **details,
        )

    async def check_feed_disconnect(
        self,
        provider: str,
        *,
        now: datetime | None = None,
        **details: Any,
    ) -> bool:
        if self._last_feed_at is None or self._feed_disconnect_alerted:
            return False

        current = now or datetime.now(UTC)
        elapsed = (current - self._last_feed_at).total_seconds()
        if elapsed <= self.config.feed_disconnect_sec:
            return False

        sent = await self.feed_disconnect(provider, elapsed, **details)
        if sent:
            self._feed_disconnect_alerted = True
        return sent

    async def _send(self, event: str, message: str, **details: Any) -> bool:
        if not self.config.enabled:
            return False

        url = self.webhook_url()
        if url is None:
            return False

        payload = {
            "event": event,
            "message": message,
            "timestamp": datetime.now(UTC).isoformat(),
            "details": details,
        }
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.post(url, json=payload)
            response.raise_for_status()
        return True
