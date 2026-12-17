"""Objection 3: placebos and a deliberate leak. Each line: R1 trades, mean c, slot-clustered t, at entry delay 0 / 1 / 2 minutes
(delay k = closing quote k minutes later, whatever it is; signal fixed at T)."""
import sys, numpy as np
sys.path.insert(0, '/tmp/claude-0/s/731705863877/scratchpad/adv2')
from common import *

def k2(D):
    """closing bid/ask two minutes later, for each row."""
    out = {'ask2': np.full(len(D['Y']), np.nan), 'bid2': np.full(len(D['Y']), np.nan)}
    for m in MONTHS:
        for ci, c in enumerate(COINS):
            K = kal(c, m); sel = (D['month'] == int(m[-2:])) & (D['coin'] == ci); jj = D['j'][sel] + 2; ww = D['w'][sel]; okj = jj <= 14
            a = np.full(sel.sum(), np.nan); b = a.copy(); a[okj] = K['ask'][ww[okj], jj[okj]]; b[okj] = K['bid'][ww[okj], jj[okj]]
            out['ask2'][sel] = a; out['bid2'][sel] = b
    return out

def line(lab, D, p=None, mirror=False):
    by, sn = r1(D, p, mirror=mirror); s = []
    for pa, pb in ((D['ask'], D['bid']), (D['ask_n'], D['bid_n']), (D['ask2'], D['bid2'])):
        v, ix, _ = pnl_at(D, by, sn, pa, pb); m, t, n = clus(v, D['slot'][ix]); s.append(f'{len(v):>7,} {m:+6.2f} c (t {t:+5.1f})')
    print(f'{lab:<52}' + ' | '.join(s), flush=True)

base = panel(); base.update(k2(base))
print(f"{'':<52}{'delay 0':<26}| {'delay 1 min':<24}| delay 2 min")
line('R1 as frozen', base)
line('R1 mirror (law DISAGREES)', base, mirror=True)
line('R1 no law (any p)', base, p=np.where(np.isfinite(base['p']), 0.5, np.nan) * 0 + np.where(base['ask'] >= 0.9, 1.0, 0.0))
# windows shuffled within coin-day: law vector of another window of the same coin and day, same minute j
rng = np.random.default_rng(7); key = base['coin'] * 100000 + base['slot'] // 86400
P = []
for rep in range(5):
    perm = {}
    wid = base['coin'] * 10 ** 7 + base['month'] * 10 ** 5 + base['w']
    for kk in np.unique(key):
        ws = np.unique(wid[key == kk]); perm.update(zip(ws, rng.permutation(ws)))
    newwid = np.array([perm[x] for x in wid]); lut = {(a, b): i for i, (a, b) in enumerate(zip(wid, base['j']))}
    src = np.array([lut.get((a, b), -1) for a, b in zip(newwid, base['j'])]); p = np.where(src >= 0, base['p'][np.maximum(src, 0)], np.nan)
    by, sn = r1(base, p); v, ix, _ = pnl_at(base, by, sn); m, t, n = clus(v, base['slot'][ix]); P.append((len(v), m, t))
print('R1 with law of another window, same coin-day (5 shuffles):', '; '.join(f'{a:,} {b:+.2f} c (t {c:+.1f})' for a, b, c in P), flush=True)
del base
for lab, kw in (('law from spot 15 min earlier', dict(shift=900)), ('law from spot 1 h earlier', dict(shift=3600)), ('law from spot 1 day earlier', dict(shift=86400)),
                ('law from another coin path (ETH<-SOL<-XRP<-DOGE<-BNB<-HYPE<-ETH)', dict(path_map=dict(ETH='SOLUSDT', SOL='XRPUSDT', XRP='DOGEUSDT', DOGE='BNBUSDT', BNB='HYPEUSDT', HYPE='ETHUSDT'))),
                ('law from BTC path', dict(path_map={c: 'BTCUSDT' for c in COINS})),
                ('window shifted 60 s (ref and spot both 60 s earlier)', dict(shift=60)), ('window shifted 10 s', dict(shift=10)),
                ('law with spot 60 s STALER, true reference', dict(lead=-60)), ('law with spot 10 s staler, true reference', dict(lead=-10)), ('law with spot 3 s staler, true reference', dict(lead=-3)),
                ('LEAK: distance from spot 30 s in the future', dict(lead=31)), ('LEAK: distance from spot 60 s in the future', dict(lead=61)),
                ('LEAK: distance from spot 5 s in the future', dict(lead=6))):
    D = panel(**kw); D.update(k2(D)); line(lab, D); del D
