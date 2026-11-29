# Preregistration: PMUS adaptation and signed probability scorer (frozen 2026-11-28, before any producer exists)

Approved by the owner 2026-11-28. This closes open item 2 of `docs/handoffs/CODEX-PRE-SHADOW-HARDENING-20261128.md`.
Admission already hard-requires both artifacts (`fix/pre-shadow-hardening` @ 2381f5f). This fixes how they are made.
It applies only to genomes from a reconstruction pipeline that has passed the Layer 5 exam.

## Inputs
A genome and a probability model fitted on Intl development windows only, under the hardened development/holdout
split (`lab/inversion.py`, `lab/rulefit.py` at or after 2381f5f).

## 1. Adaptation: fixed transforms only
No parameter is estimated, tuned or selected on PM US data. The Intl genome becomes a PM US genome only through:
- **Fees:** `lab/xvenue.py:pmus_fee` at `api_live_rebated` (headline), also reported at `api_base_0695` and
  `gateway_0095`. Passive maker fee 0.
- **Price grid:** each quote is rounded to the PM US tick, in the less aggressive direction.
- **Size:** each size is rounded down to the PM US lot. A size below the PM US minimum makes the genome
  non-executable, and it is refused rather than resized upward.
- **Latency:** the Layer 5b measured PM US decision-to-book latency (its preregistered upper bound) is added to every
  action.
- **Market map:** each Intl BTC up/down window maps to the PM US contract with the same underlying, horizon and
  window start. A window with no PM US contract is not traded.

If any transform cannot be applied (for example missing venue metadata), the genome is non-executable.

## 2. Scorer: `probability.json`
- It is the probability model from the development fit, serialized deterministically.
- Its sha256 is recorded, and it is signed with the shadow-bundle signing key.
- It is committed before any PM US holdout data is read. The genome's executable digest is bound in the same receipt.
- It is never refit after that point.

## 3. Validation on PM US holdout (one shot)
- **Holdout windows:** recorded PM US tape (`pmus_ws_5m` / `pmus_ws_15m`), strictly after the development period
  ends, with no overlap.
- **(a) Scorer.** Take the per-market improvement in log loss over the PM US midpoint at decision time. Its 95% CI
  must have a lower bound above 0. The CI uses the same block bootstrap by window as the shadow gate.
- **(b) Executable genome.** Replay on the same holdout under evaluator v2 (`2026-11-28-evaluator-v2-receipt-settlement.md`).
  The shadow gate applies unchanged: DSR ≥ 0.95, PBO < 0.15, BH, HAC/bootstrap p ≤ 0.05, `api_live_rebated` net > 0 with
  fill ≥ 50%, markouts ≥ 0.
- **One shot.** A failure is final for that genome version. There is no refit or retry after reading the holdout.
  Every validation attempt counts in `M_trials`.
