"""Post hoc description on the spent FORWARD set: R1 and R2 with the law refitted on the 38 days before the set (the archive
procedure) instead of the frozen law.json (fitted 2026-09-01 to 10-09). Decides nothing; FORWARD's verdict stands."""
import os, datetime as dt, numpy as np
os.environ['RULE_FROZEN'] = 'yes'
import fetchmin; fetchmin.SETS['LFWD'] = (fetchmin.D(2026, 11, 3) - dt.timedelta(days=38), fetchmin.D(2026, 11, 3))
import law, lib, rules
from test import R1, R2
if not os.path.exists(f'{fetchmin.OUT}/law-LFWD.json'): law.fit('LFWD')
for lf in ('law.json', 'law-LFWD.json'):
    D = lib.load('FORWARD'); sig, z, pc = lib.law_apply(D, lf); ok = np.isfinite(pc); D = {k: v[ok] for k, v in D.items()}; pc = pc[ok]
    for lab, R in (('R1', R1), ('R2', R2)):
        by, sn = rules.signals(D, pc, R); pnl, r, g, ix = lib.taker(D, by, sn); m, t, n = lib.clus(pnl, g); ci, p0, pt = rules.boot(pnl, g, 20000)
        print(f"  {lf:<14} {lab}: trades {len(pnl):,} in {n:,} slots, mean {m:+.3f} c, t {t:+.2f}, bootstrap-t p {pt:.4f}")
