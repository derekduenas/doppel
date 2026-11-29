# Layer 5 exam, seeds 271067 and 271091 (GitHub run 46198969733), and the pooled verdict

- Same workflow, code 9eac081, sealed inputs and hash checks as seed 271031 (`../2026-11-28-exam-seed1-gh`).
- All 12 jobs exited 0.
- Subject e received subject a's rate exactly:
  - 271067: 1626 / 10800 = 0.150555…
  - 271091: 1621 / 10800 = 0.150092…
- Here: per-subject `scorecard.json`, `run.log`, `out-sha256.txt` and `e/params-e.json`.
- On Apex: full artifacts in `/var/tmp/doppel-exam/gh-seeds23/`.

## Pooled verdict (prereg `../prereg/2026-11-28-layer5-exam.md`): **FAIL**

Pooled over 3 seeds × 6 strategies. The cell categories are identical on all three seeds.

| # | Threshold | Result | Pass? |
|---|---|---|---|
| 1 | Confident-claim precision ≥ 90 % | 18 confident claims, 0 wrongly confident (false-confidence rate 0.0 in every scorecard) = 100 % | yes |
| 2 | Recovery ≥ 60 % of recoverable strategies | 0 %. No strategy's family was recovered: `price_reference` is `missed` for a, b, c, d and f in every seed, and rulefit emitted no genome for any subject. | **no** |
| 3 | Abstention on random (e) and decoy (f) | No genome emitted for e or f on any seed (`hidden_and_decoy`) = 100 % | yes |
| 4 | Median entry-time delta ≤ 1 s for recovered takers | No taker strategy was recovered, so undefined | n/a |

Thresholds 1 and 3 pass only because the pipeline abstains on everything. They are not evidence of skill.

**Named failure: placement attribution sees almost none of the subjects' maker orders.**
- `ordermatch_observable` is 0–1 against 279–3,071 `visible_maker_orders` per maker subject (scorecard `pipeline`).
- rulefit reports "no maker order of this wallet has a qualified placement in a mapped window" or "incomplete controlled fill state" and emits no genome (its exit code 1 is this designed refusal, not a crash).
- So every downstream parameter cell is `missed`. Only `size_rule` and `fill_footprint`, which come from `profile`, score.

## Consequence (preregistered)

- Real-wallet reconstruction claims are not trusted until this failure is fixed.
- The exam must then be rerun on three new seeds; 271031, 271067 and 271091 are spent.
- This blocks reconstruction-based shadow admission for the triage wallets, independent of the pre-Shadow hardening P0s.
