# Preregistration: Shadow watchdog block coverage (frozen 2026-11-28, before any implementation)

Approved by the owner 2026-11-28. This closes open item 5 of `docs/handoffs/CODEX-PRE-SHADOW-HARDENING-20261128.md`.
It replaces the all-or-nothing block rule in `paper/watchdog.py` (`ShadowWatchdog.consume`). In that rule, a block
mean is `None` unless all 100 values exist, so a single missing markout blanks the metric for the block.

Unchanged: the detectors (`delta_log_loss`, `markout_2s`, `markout_10s`), `MARKETS_PER_BLOCK = 100`,
`BASELINE_BLOCKS = 20`, `CONFIRM_BLOCKS = 20`, `BASELINE_SE = 2.86`, `DECLINE_SE = 3.5`, the sigma floors, and the
WARN/KILL thresholds.

## Rule, per metric and per block of 100 consumed markets
1. **Coverage** is the number of the block's 100 markets with a finite value for the metric. A market that is not
   monitor-eligible counts as missing. The block event reports the coverage of each metric.
2. **Sufficient block (coverage ≥ 95):**
   - **Observed mean:** the mean over the covered markets only. It feeds baseline calibration and the WARN decision.
   - **Adverse mean:** the mean over all 100 markets, with each missing market given its adverse value. It feeds the
     KILL decision. The adverse value is the metric's value when the outcome or mark goes fully against the Shadow
     position, which is bounded:
     - markouts: the mark at 0 for a long and 1 for a short;
     - `delta_log_loss`: the outcome opposite to the side the model favoured.

     Missing data can therefore never hide a loss from KILL.
3. **Insufficient block (coverage < 95):** no detector update. Calibration and confirmation state are kept, not reset.
   From `HEALTHY` or `UNARMED`, the watchdog reports `UNARMED`, never `HEALTHY`, for that block.
4. **Two consecutive insufficient blocks** on any metric keep the state `UNARMED` until a sufficient block arrives.
   A state of WARN or KILL is never downgraded by insufficient data.
5. **Calibration** (`armed`) uses observed means of sufficient blocks only. The state is `UNARMED` until every detector
   is armed (as implemented at 2381f5f).

## Required tests
- A block with 99 of 100 markouts updates every detector and does not disarm.
- A block with 94 of 100 reports `UNARMED` and leaves the detector state bit-identical.
- KILL fires on a block whose observed mean is healthy but whose missing markets, at their adverse value, cross the
  kill threshold.
- Two consecutive insufficient blocks leave the state `UNARMED`; a following sufficient block restores the computed state.
