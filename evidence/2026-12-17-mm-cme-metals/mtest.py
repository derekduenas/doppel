"""Amendment 1: the one look at TEST (TEST-A + TEST-B) for the frozen gold rules G1 and G2. Run once: RULE_FROZEN=yes python mtest.py"""
import mcfg, json, numpy as np
import mpanel
from mrules import score, trades, clus
SETS = ['TEST-A', 'TEST-B']
G = {'G1': {"name": "fav", "lo": 0.90, "hi": 0.98, "gap": 0.0, "tmin": 180, "tmax": 840}, 'G2': {"name": "fav", "lo": 0.90, "hi": 0.98, "gap": 0.02, "tmin": 180, "tmax": 840}}
for s in SETS: mpanel.build(s)
out = {}
for nm, R in G.items():
    print(f'\n===== {nm} headline (200,000 resamples) ====='); out[nm] = score(SETS, R, nboot=200000)
    T = [trades(s, R) for s in SETS]; pnl = np.concatenate([t['pnl'] for t in T]); g = np.concatenate([t['slot'] for t in T]); wk = (g - 1793664000) // (7 * 86400)   # weeks from 2026-11-03 00:00 UTC
    print('  by week: ' + '; '.join(f"w{int(w)} {clus(pnl[wk == w], g[wk == w])[0]:+.2f} (t {clus(pnl[wk == w], g[wk == w])[1]:+.1f}, n {int((wk == w).sum())})" for w in np.unique(wk)))
    for lab, extra in (('one minute later', {'delay': 1}), ('next whole cent', {'cent': 1})):
        print(f'--- {nm}, {lab}'); out[f'{nm} {lab}'] = score(SETS, {**R, **extra}, nboot=20000)
print('\n--- all favourites 0.90-0.98 without the law'); out['no law'] = score(SETS, {"name": "fav", "lo": 0.90, "hi": 0.98, "gap": -1, "tmin": 180, "tmax": 840}, nboot=20000)
json.dump(out, open('test-TEST.json', 'w'), indent=1, default=float)
