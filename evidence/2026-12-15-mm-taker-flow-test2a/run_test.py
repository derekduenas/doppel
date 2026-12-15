"""One look at TEST2a for evidence/prereg/2026-12-15-mm-taker-flow-follow.md.

Committed before any TEST2a hour was decoded. Usage: run_test.py <cache dir> <out file>
The rule does not read the fair-value track, so a placeholder track is passed to build();
no window is dropped for lack of a track.
"""

import math
import sys
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "mm"))
import mmx.takers as T
from mmx.data import Cache
from mmx.takers import REBATE, _tte, build, entries

T0 = int(datetime(2026, 12, 3, 0, tzinfo=UTC).timestamp())
T1 = int(datetime(2026, 12, 6, 0, tzinfo=UTC).timestamp())
PLACEHOLDER = SimpleNamespace(
    grid_ns=np.array([0], dtype=np.int64), dpdd_c=np.array([np.nan]), p_up_c=np.array([np.nan])
)


class AnyTrack(dict):
    def get(self, key, default=None):
        return PLACEHOLDER


def tstat(x: np.ndarray) -> float:
    sd = x.std(ddof=1)
    return float(x.mean() / (sd / math.sqrt(len(x)))) if sd > 0 else 0.0


def sig(key: str, x: float):
    return lambda f: (
        _tte(f, 20, 1e9) * (f["ba"] - f["bb"] <= 2) * (1 * (f[key] >= x) - 1 * (f[key] <= -x))
    )


def run(f, m, fn, dur=900, cool_s=10, max_n=3):
    """Frozen scoring; blocks = 15-minute blocks that have a recorded window of this duration."""
    side = np.where(
        f["valid"] & (f["dur"] == dur), np.nan_to_num(np.asarray(fn(f), dtype=float)).astype(int), 0
    )
    e = entries(side, f["wi"], f["t"], cool_s, max_n)
    s = side[e]
    q = np.where(s > 0, f["bq"][e], f["sq"][e])
    cost = np.where(s > 0, f["bcost"][e], f["scost"][e])
    fee = np.where(s > 0, f["bfee"][e], f["sfee"][e])
    gross = np.where(s > 0, f["y"][e] * q - cost, cost - f["y"][e] * q)
    blocks = np.unique(m["blk"][m["dur"] == dur])
    bi = np.searchsorted(blocks, m["blk"][f["wi"][e]])
    reb = np.bincount(bi, weights=(gross - (1 - REBATE) * fee) / 100, minlength=len(blocks))
    full = np.bincount(bi, weights=(gross - fee) / 100, minlength=len(blocks))
    return {"e": e, "s": s, "q": q, "cost": cost, "gross": gross, "bi": bi, "blocks": blocks, "reb": reb, "full": full}  # fmt: skip


def line(d) -> str:
    q = d["q"].sum()
    return (
        f"orders {len(d['e']):5d} fills {int((d['q'] > 0).sum()):5d} contracts {q:8.0f} "
        f"gross {d['gross'].sum() / max(q, 1):+6.2f}c/ct | rebated ${d['reb'].sum():+8.0f} "
        f"t {tstat(d['reb']):+5.2f} | full fee ${d['full'].sum():+8.0f} t {tstat(d['full']):+5.2f}"
    )


def main() -> None:
    cache, out_path = Cache(Path(sys.argv[1])), Path(sys.argv[2])
    out: list[str] = []
    f, m = build(cache, AnyTrack(), None, T0, T1)
    d = run(f, m, sig("flow60", 5000))
    nb = len(d["blocks"])
    fills = int((d["q"] > 0).sum())
    t_reb, full = tstat(d["reb"]), float(d["full"].sum())
    out.append("TEST2a 2026-12-03 00:00Z to 2026-12-06 00:00Z. Simulation; no orders.")
    out.append(f"15m windows in table {int((m['dur'] == 900).sum())}, blocks {nb} of 288 "
               f"({288 - nb} dropped: no recorded 15m window); 5m windows {int((m['dur'] == 300).sum())}")  # fmt: skip
    out.append("\nPRIMARY (frozen): flow60 >= 5000, 15m, cap 100, 3 per window, strict 50 ms")
    out.append("  " + line(d))
    out.append(f"  rule 1  t rebated >= +1.65 : {t_reb:+.2f}  {'PASS' if t_reb >= 1.65 else 'FAIL'}")
    out.append(f"  rule 2  full-fee P&L > 0   : ${full:+.0f}  {'PASS' if full > 0 else 'FAIL'}")
    out.append(f"  rule 3  fills >= 150       : {fills}  {'PASS' if fills >= 150 else 'FAIL'}")
    ok = t_reb >= 1.65 and full > 0 and fills >= 150
    out.append(f"  VERDICT: {'PASS' if ok else 'DEAD'}")
    day = (d["blocks"] * 900) // 86400
    out.append("  by day (rebated): " + "  ".join(
        f"{datetime.fromtimestamp(int(x) * 86400, UTC):%m-%d} ${d['reb'][day == x].sum():+.0f}"
        for x in np.unique(day)))  # fmt: skip
    out.append(f"  winning blocks {int((d['reb'] > 0).sum())}, losing {int((d['reb'] < 0).sum())}, "
               f"best ${d['reb'].max():+.0f}, worst ${d['reb'].min():+.0f}")  # fmt: skip
    out.append("\nSECONDARY (reported, not decisive)")
    for h in (10, 60, 180):
        e = d["e"]
        e2 = np.clip(e + h, 0, len(f["wi"]) - 1)
        okm = (e + h < len(f["wi"])) & (f["wi"][e2] == f["wi"][e]) & np.isfinite(f["mid"][e2]) & (d["q"] > 0)  # fmt: skip
        mo = np.where(d["s"] > 0, f["mid"][e2] * d["q"] - d["cost"], d["cost"] - f["mid"][e2] * d["q"])  # fmt: skip
        x = np.bincount(d["bi"][okm], weights=mo[okm] / 100, minlength=nb)
        out.append(f"  markout {h:3d} s: {100 * x.sum() / max(d['q'][okm].sum(), 1):+5.2f}c/ct t {tstat(x):+5.2f}")  # fmt: skip
    out.append("  flow60 >= 8000            " + line(run(f, m, sig("flow60", 8000))))
    out.append("  flow10 >= 2000            " + line(run(f, m, sig("flow10", 2000))))
    out.append("  flow60 >= 5000 on 5m      " + line(run(f, m, sig("flow60", 5000), dur=300)))
    for cap in (500, 2000):
        fc, mc = build(cache, AnyTrack(), None, T0, T1, cap=float(cap))
        out.append(f"  cap {cap:4d}, 10 per window  " + line(run(fc, mc, sig("flow60", 5000), max_n=10)))  # fmt: skip
    for lat in (250, 1000):
        T.LAT_MS = lat
        fl, ml = build(cache, AnyTrack(), None, T0, T1)
        T.LAT_MS = 50
        out.append(f"  latency {lat:4d} ms           " + line(run(fl, ml, sig("flow60", 5000))))
    out_path.write_text("\n".join(out) + "\n")
    print("\n".join(out))


if __name__ == "__main__":
    main()
