# Preregistration: evaluator v2, receipt-time settlement (frozen 2026-11-28, before any v2 code exists)

Approved by the owner 2026-11-28. Finding: Codex, `fix/pre-shadow-hardening` @ 2381f5f
(`docs/handoffs/CODEX-PRE-SHADOW-HARDENING-LOCAL.md`).

## Defect in v1 (kept as is)
`src/doppel/twin/engine.py:695` (evaluator hash `c2d01f50…`, protocol `received-raw-opening` v1) settles each window at
scheduled close: `settled.append((wt.end, net))`, and the open span ends at `wt.end`. A position's cash and its
`max_open_windows` slot come back before the outcome could have been received. On Codex's two-window fixture
(one-position limit, 10 s receipt delay), v1 filled 10 contracts in each window; receipt-timed settlement filled 10, then 0.

## v2 rule
1. **Settlement time.** A window settles at the receive time `tw` of the first recorded boundary observation that
   resolves it (the same boundary stream the reference uses), not at `wt.end`. Realized P&L enters the day-loss sum,
   and the window's open span ends, at that `tw`.
2. **No receipt.** A window with no recorded boundary observation stays open, holding its slot and exposure until the
   end of the run. Its result is `UNMEASURED`, and so is any run statistic that needs it. It is never settled at
   scheduled close.
3. **Corrections.** A later revision of a boundary is a new cash event at its own `tw`. It never rewrites an earlier
   decision, risk check or result.
4. Everything else is v1 unchanged: features, fills, fees as pinned by the run spec, and the decision clock
   (`tw`, no look-ahead).

## Equivalence to v1 (required before v2 is used)
With every window's settlement `tw` set to `wt.end` (zero receipt delay), v2 must reproduce v1 byte for byte:
- the same per-window results and registry result digests on every existing twin and paper test fixture;
- the same results on the H1–H4 inputs (registry seq 21–24).

Any difference blocks v2 until it is explained and fixed.

## Versioning and use
- **Built only after H4 is scored** (2026-12-01 or later, after the H4 scoring receipt is committed). Until then no
  frozen file changes.
- v2 is a new protocol, `received-raw-opening` v2, with its own code hash, recorded in the registry when built.
- v1 (hash `c2d01f50…`) stays bound to H1–H4. Their results keep their hash and are never rescored under v2.
- **Admission statistics come only from v2:** DSR, PBO, BH/FDR, HAC/bootstrap p, fill rate and markouts.
  `admit_shadow()` refuses a bundle whose statistics were produced by v1.
