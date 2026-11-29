"""Tests for Zero-Trust Production AlertDispatcher."""

from __future__ import annotations

import orjson

from doppel.desk.alerts import AlertDispatcher, AlertEvent


def test_alert_dispatcher_deduplicates_warn_and_always_delivers_critical() -> None:
    sent: list[tuple[str, dict]] = []

    def fake_send(url: str, body: bytes) -> None:
        sent.append((url, orjson.loads(body)))

    disp = AlertDispatcher(
        telegram_bot_token="tok",
        telegram_chat_id="12345",
        pagerduty_routing_key="pd-key",
        cooldown_s=60.0,
        sender=fake_send,
    )

    ev_warn = AlertEvent(key="recorder:pmus", severity="WARN", title="Recorder lag", detail="lag=12s")
    assert disp.emit(ev_warn, now_s=100.0) is True
    assert len(sent) == 2  # Telegram + PagerDuty

    # Repeated WARN within 60s cooldown is suppressed.
    assert disp.emit(ev_warn, now_s=120.0) is False
    assert len(sent) == 2

    # CRITICAL kill always bypasses cooldown suppression.
    ev_crit = AlertEvent(
        key="recorder:pmus",
        severity="CRITICAL",
        title="riskd KILL",
        detail="position drift > 1 contract",
    )
    assert disp.emit(ev_crit, now_s=125.0) is True
    assert len(sent) == 4


def test_first_channel_failure_does_not_block_fallback_or_suppress_retry() -> None:
    calls: list[str] = []
    fail_telegram = True

    def flaky_send(url: str, _body: bytes) -> None:
        calls.append(url)
        if "telegram" in url and fail_telegram:
            raise OSError("telegram timeout")

    disp = AlertDispatcher(
        telegram_bot_token="tok",
        telegram_chat_id="12345",
        pagerduty_routing_key="pd-key",
        cooldown_s=60.0,
        sender=flaky_send,
    )
    ev = AlertEvent(key="watch:g1", severity="WARN", title="Warn", detail="decay")
    first = disp.emit_detailed(ev, now_s=100.0)
    assert first == {"telegram": False, "pagerduty": True}

    # Immediate retry: Telegram retries (was not stamped), PagerDuty stays on cooldown.
    fail_telegram = False
    second = disp.emit_detailed(ev, now_s=105.0)
    assert second == {"telegram": True, "pagerduty": False}
