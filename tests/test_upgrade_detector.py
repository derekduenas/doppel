"""Tests for OperatorUpgradeDetector."""

from __future__ import annotations

from doppel.lab.upgrade_detector import OperatorUpgradeDetector


def test_upgrade_detector_triggers_reinvert_on_v2_jump_and_decay_on_collapse() -> None:
    det = OperatorUpgradeDetector(operator_id="op_whale", warmup_n=20, threshold_sigma=5.0)
    for i in range(20):
        res = det.observe(0.10 + (i % 2) * 0.02, 1.5 + (i % 2) * 0.1)
        assert res["action"] == "NONE"

    # Operator ships a v2 upgrade: inversion residual spikes AND markout jumps to +3.5c.
    triggered = None
    for _ in range(10):
        ev = det.observe(0.95, 3.5)
        if ev["action"] != "NONE":
            triggered = ev["action"]
            break
    assert triggered == "REINVERT_AND_PREREGISTER"

    # Later, operator's edge collapses to -2.0c -> DECAY_ALERT.
    decayed = None
    for _ in range(10):
        ev = det.observe(0.12, -2.0)
        if ev["action"] != "NONE":
            decayed = ev["action"]
            break
    assert decayed == "DECAY_ALERT"
