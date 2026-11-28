# Preregistration: Cohort V1 + V2 triage ranking (2026-11-28 ~21:40 UTC, before the cohort v2 freeze output exists)

**Purpose:** choose which wallets go to reconstruction first: absorption, then inversion, canonical replay, signed shadow bundle and `admit_shadow()`. This ranking only chooses. It is never evidence of edge. Judgement is the Period-B forward score (Nov 28 00:00 onwards) and the promotion gate.

**Pool**
- Cohort v1 `candidates` (100, the profit-blind volume top 100) ∪ cohort v2 `sniper` (100).
- Excluded: controls (both cohorts) and the v2 `donor` slice. Donors are a negative-edge comparison, not a copy target.

**Statistic:** the cohort v2 Period-A stats file (frozen at 2026-11-28 00:00, builder d1eb412 or the perf-equivalent 9146a49). One computation serves both cohorts:
- winsorized Newey–West t of the +10 s gross markout, `markout.10s.sniper.t`;
- then +60 s, `markout.60s.sniper.t`.

**Eligibility**
- The wallet has v2 stats.
- t(+10 s) is defined and > 1.0 (the same floor as the v2 sniper slice).

**Order**
- t(+10 s) descending, then t(+60 s) descending (undefined last), then address.
- The triage set is the top 15. The report shows the top 10.

**Each row reports:**
- rank and slice membership (v1, v2-sniper or both);
- Period-A t(+10 s), t(+60 s), winsorized mean markout, windows, volume rank, maker share;
- absorption status (chain-reconciled or not);
- later, the reconstructability verdicts.

**Blocking rule:** a wallet without exact chain reconciliation is ranked but not reconstructed until it is absorbed.

No other ranking will be computed or reported as "the" ranking.
