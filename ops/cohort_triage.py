"""Cohort V1 + V2 triage ranking, exactly as evidence/prereg/2026-11-28-cohort-triage-ranking.md.

usage: python ops/cohort_triage.py COHORT_V1 COHORT_V2 COHORT_V2_STATS ABSORB_DONE_JSONL OUT_PREFIX
Writes OUT_PREFIX.json (top 15, with inputs' sha256) and OUT_PREFIX.md (top 10 table). Selection only, not evidence."""
import hashlib
import json
import math
import sys
from pathlib import Path

T_FLOOR, N_SET, N_SHOW = 1.0, 15, 10


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def absorption(done: Path) -> dict[str, str]:
    st: dict[str, str] = {}
    for line in done.read_text().splitlines():
        if line.strip():
            r = json.loads(line)
            st[r["wallet"]] = r["row"]["status"]  # last record per wallet wins (resumed runs append)
    return st


def rank(v1: dict, v2: dict, stats: dict, absorbed: dict[str, str]) -> list[dict]:
    pool: dict[str, set[str]] = {}
    for a in v1["candidates"]:
        pool.setdefault(a, set()).add("v1")
    for a in v2["sniper"]:
        pool.setdefault(a, set()).add("v2-sniper")
    rows = []
    for a, tags in pool.items():
        s = stats["wallets"].get(a)
        if s is None:
            continue
        t10 = s["markout"]["10s"]["sniper"]["t"]
        if t10 is None or not t10 > T_FLOOR:
            continue
        t60 = s["markout"]["60s"]["sniper"]["t"]
        rows.append({"wallet": a, "slices": "+".join(sorted(tags)), "t10": t10, "t60": t60,
                     "mean_w_c_10s": s["markout"]["10s"]["sniper"]["mean_w_c"], "windows": s["n_windows"],
                     "volume_rank": s["rank"], "maker_share": round(1 - s["taker_share"], 4), "usd": s["usd"],
                     "absorption": absorbed.get(a, "not absorbed")})
    rows.sort(key=lambda r: (-r["t10"], math.inf if r["t60"] is None else -r["t60"], r["wallet"]))
    for i, r in enumerate(rows, 1):
        r["rank"] = i
    return rows


def main(argv: list[str]) -> int:
    p1, p2, ps, pd, out = map(Path, argv)
    v1, v2, stats = (json.loads(p.read_text()) for p in (p1, p2, ps))
    rows = rank(v1, v2, stats, absorption(pd))
    doc = {"prereg": "evidence/prereg/2026-11-28-cohort-triage-ranking.md", "eligible": len(rows),
           "inputs": {str(p): sha(p) for p in (p1, p2, ps, pd)}, "triage_set": rows[:N_SET]}
    out.with_suffix(".json").write_text(json.dumps(doc, indent=2) + "\n")
    hdr = "| # | wallet | slices | t(+10s) | t(+60s) | mean +10s ¢ | windows | vol rank | maker share | absorption |\n|" + "---|" * 10
    lines = [hdr] + [f"| {r['rank']} | `{r['wallet'][:10]}…` | {r['slices']} | {r['t10']:.2f} | "
                     f"{'–' if r['t60'] is None else format(r['t60'], '.2f')} | {r['mean_w_c_10s']} | "
                     f"{r['windows']} | {r['volume_rank']} | {r['maker_share']:.0%} | {r['absorption']} |"
                     for r in rows[:N_SHOW]]
    out.with_suffix(".md").write_text(f"Eligible: {len(rows)} (pool v1 candidates ∪ v2 snipers, t(+10s) > {T_FLOOR}).\n\n"
                                      + "\n".join(lines) + "\n")
    print(out.with_suffix(".md").read_text())
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
