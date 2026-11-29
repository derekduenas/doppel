"""Zero-Trust Production Alerting (Telegram, PagerDuty & Webhook) with Deduplication.

Routes critical DOPPEL v4 events (recorder silence, Watchdog WARN/KILL, riskd
reconciliation drift, OperatorUpgradeDetector v2 triggers) with per-key cooldowns
so live paging never storms while CRITICAL kills always bypass suppression.
"""

from __future__ import annotations

import time
import urllib.request
from dataclasses import dataclass, field
from typing import Callable, Literal

import orjson

Severity = Literal["INFO", "WARN", "CRITICAL"]


@dataclass(frozen=True)
class AlertEvent:
    key: str
    severity: Severity
    title: str
    detail: str
    ts_ns: int = field(default_factory=time.time_ns)


@dataclass
class AlertDispatcher:
    telegram_bot_token: str | None = None
    telegram_chat_id: str | None = None
    pagerduty_routing_key: str | None = None
    webhook_url: str | None = None
    cooldown_s: float = 60.0
    sender: Callable[[str, bytes], None] | None = None
    _last_sent: dict[tuple[str, str], float] = field(default_factory=dict, init=False, repr=False)

    def _http_post(self, url: str, body: bytes) -> None:
        if self.sender is not None:
            self.sender(url, body)
            return
        req = urllib.request.Request(
            url,
            data=body,
            headers={"Content-Type": "application/json", "User-Agent": "doppel-alerts/1"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5.0):
            return

    def emit_detailed(self, ev: AlertEvent, *, now_s: float | None = None) -> dict[str, bool]:
        """Deliver alert independently per destination; failures never block fallbacks or set cooldown."""
        now = time.monotonic() if now_s is None else now_s
        targets: list[tuple[str, str, bytes]] = []

        if self.telegram_bot_token and self.telegram_chat_id:
            targets.append(
                (
                    "telegram",
                    f"https://api.telegram.org/bot{self.telegram_bot_token}/sendMessage",
                    orjson.dumps(
                        {
                            "chat_id": self.telegram_chat_id,
                            "text": f"[{ev.severity}] {ev.title}\n{ev.detail}",
                        }
                    ),
                )
            )
        if self.pagerduty_routing_key and ev.severity in ("WARN", "CRITICAL"):
            pd_sev = "critical" if ev.severity == "CRITICAL" else "warning"
            targets.append(
                (
                    "pagerduty",
                    "https://events.pagerduty.com/v2/enqueue",
                    orjson.dumps(
                        {
                            "routing_key": self.pagerduty_routing_key,
                            "event_action": "trigger",
                            "dedup_key": ev.key,
                            "payload": {
                                "summary": f"DOPPEL v4 [{ev.severity}] {ev.title}",
                                "severity": pd_sev,
                                "source": "doppel-control-plane",
                                "custom_details": {"detail": ev.detail, "ts_ns": ev.ts_ns},
                            },
                        }
                    ),
                )
            )
        if self.webhook_url:
            targets.append(
                (
                    "webhook",
                    self.webhook_url,
                    orjson.dumps(
                        {
                            "key": ev.key,
                            "severity": ev.severity,
                            "title": ev.title,
                            "detail": ev.detail,
                            "ts_ns": ev.ts_ns,
                        }
                    ),
                )
            )

        outcomes: dict[str, bool] = {}
        for channel, url, payload in targets:
            ckey = (ev.key, channel)
            last = self._last_sent.get(ckey)
            if ev.severity != "CRITICAL" and last is not None and (now - last) < self.cooldown_s:
                outcomes[channel] = False
                continue
            try:
                self._http_post(url, payload)
                self._last_sent[ckey] = now
                outcomes[channel] = True
            except Exception:
                # Never stamp cooldown on failure so an immediate retry is allowed.
                outcomes[channel] = False
        return outcomes

    def emit(self, ev: AlertEvent, *, now_s: float | None = None) -> bool:
        """Return True if at least one destination delivered the alert."""
        return any(self.emit_detailed(ev, now_s=now_s).values())
