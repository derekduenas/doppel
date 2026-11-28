# Cohort v1+v2 triage ranking (2026-11-28)

Rule: `evidence/prereg/2026-11-28-cohort-triage-ranking.md` (26c33c6, committed before the freeze output existed).
Tool: `ops/cohort_triage.py` (d549a24), run on Apex 2026-11-28 ~22:45 UTC.

Inputs (sha256 in the JSON): cohort-v1.json, the cohort v2 builder output (`cohort-v2.json`, `cohort-v2-stats.json`,
builder 3c84d5fd, freeze-at 2026-11-28T00:00Z, exit 0), and the v1 absorption log `done.jsonl`.

- Freeze: sniper 43 (shortfall 57 of the target 100; sign-flip null expected 29.15 from a pool of 273), donor 50, controls 50.
- Eligible for triage: 85. Triage set = top 15: 11 v1 (all reconciled), 4 v2 snipers (not yet absorbed).
- The seal (`ops/seal_cohort_v2.py`) runs separately; its receipt hash is added when it completes.
