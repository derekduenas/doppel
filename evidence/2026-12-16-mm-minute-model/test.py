"""The one run for a test step of amendment 1. Prints and saves every number the amendment names.

  RULE_FROZEN=yes test.py ARCHIVE-B | ARCHIVE-AB | FORWARD | DISCOVERY

Sets must already be downloaded and their panels and laws built (run.sh). Nothing here chooses anything.
"""
import sys, json, numpy as np
from lib import *
from rules import score, trades
from fetchmin import SETS, ARCHIVE, OUT, guard

R1 = {"name": "fav", "lo": 0.90, "hi": 0.98, "gap": 0.0, "tmin": 180, "tmax": 840}
R2 = {"name": "blend", "c": [-0.0218, 0.7226, 0.3344], "margin": 0.01, "tmin": 180, "tmax": 840}
R3 = dict(R1, kind="maker")
NBOOT = 200000      # resamples for the bootstrap-t p-value (the pass marks are 0.00025 and 0.0001, so resolution must be far below those)
STEPS = {'ARCHIVE-B': ARCHIVE[4:], 'ARCHIVE-AB': ARCHIVE, 'FORWARD': ['FORWARD'], 'SPARE': ['SPARE'], 'DISCOVERY': ['DISCOVERY']}

def main(step):
    names = STEPS[step]; [guard(n) for n in names]; res = {}
    print(f'=== {step}: sets {names} ===')
    for n in names:
        K_ = {c: np.load(f'{OUT}/k-{c}-{n}.npz') for c in COINS if __import__('os').path.exists(f'{OUT}/k-{c}-{n}.npz')}
        print(f"  {n}: windows downloaded " + ', '.join(f"{c} {len(k['close']):,} (candles with quotes {np.isfinite(k['bid'][:, :14]).mean() * 100:.1f}%, result matches expv>=strike {np.mean((k['expv'] >= k['strike']) == k['yes']) * 100:.2f}%)" for c, k in K_.items()))
        D = load(n); print(f"  {n}: rows {len(D['Y']):,}; windows by coin " + ', '.join(f"{COINS[int(c)]} {len(np.unique(D['slot'][D['coin'] == c])):,}" for c in np.unique(D['coin'])))
    for lab, R in (('R1', R1), ('R2', R2), ('R3', R3)):
        print(f'\n--- {lab} ---'); res[lab] = score(names, R, nboot=NBOOT)
        T = [trades(n, R) for n in names]; pnl = np.concatenate([t['pnl'] for t in T]); g = np.concatenate([t['slot'] for t in T]); md, td, nd = clus(pnl, g // 86400)
        print(f'  clustered by UTC day instead: t {td:+.2f} ({nd} days)'); res[lab]['t_day'] = float(td)
    print('\n--- description only (not tests) ---')
    for lab, R in (('R1, entry one minute later', dict(R1, delay=1)), ('R1, worst quote of the next minute', dict(R1, delay='worst')), ('R1 without the law', dict(R1, gap=-99)), ('R1, fee rounded up to a whole cent', dict(R1, fee1=True)),
                   ('R1, entry at the next whole cent', dict(R1, cent=True))):
        o = score(names, R, verbose=False, nboot=2000); res[lab] = o; print(f"  {lab:<38} trades {o['trades']:>7,}  mean {o['mean_c']:+.3f} c  t {o['t_slot']:+.2f}")
    json.dump(res, open(f'{OUT}/test-{step}.json', 'w'), indent=1); print(f'\nsaved test-{step}.json')

if __name__ == '__main__': main(sys.argv[1])
