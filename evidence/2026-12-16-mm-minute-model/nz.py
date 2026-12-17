"""Amendment 2: the study's code on KXNEAR15M and KXZEC15M. Only the coin list, the output folder and the set dates differ.
  nz.py fetch | build | test            (NZ-RECENT)
  nz.py fetch-hist | build-hist | test-hist   (NZ-HIST, only after NZ-RECENT is printed)"""
import os, sys, glob, datetime as dt
SRC = '/tmp/claude-0/s/731705863877/scratchpad/minute'; os.environ['MINUTE'] = os.environ.get('MINUTE_NZ', '/tmp/claude-0/s/731705863877/scratchpad/minute-nz'); os.environ['RULE_FROZEN'] = 'yes'
import fetchmin, panel, lib, rules, law, test
D = fetchmin.D; OUT = fetchmin.OUT; os.makedirs(OUT, exist_ok=True)
panel.SYM.clear(); panel.SYM.update({'NEAR': 'NEARUSDT', 'ZEC': 'ZECUSDT'}); lib.COINS = rules.COINS = test.COINS = ('NEAR', 'ZEC')
fetchmin.SETS.update({'PRE': (D(2026, 11, 3) - dt.timedelta(days=38), D(2026, 11, 3)), 'DEC': (D(2026, 12, 8, 12), D(2026, 12, 12))})
RECENT = ['FORWARD', 'SPARE', 'DEC']; HIST = ['A2026-07', 'A2026-08', 'A2026-09', 'A2026-10']
for m in (9, 10): fetchmin.SETS[f'A2026-{m:02d}'] = (D(2026, m, 1), D(2026, m + 1, 1)); fetchmin.SETS[f'L2026-{m:02d}'] = (D(2026, m, 1) - dt.timedelta(days=38), D(2026, m, 1))
fetchmin.SETS['A2026-10'] = (D(2026, 10, 1), D(2026, 11, 3))
test.STEPS.update({'NZ-RECENT': RECENT, 'NZ-HIST': HIST})
for f in glob.glob(f'{SRC}/s-BTCUSDT-*.npz'):
    if not os.path.exists(f'{OUT}/{os.path.basename(f)}'): os.symlink(f, f'{OUT}/{os.path.basename(f)}')
cmd = sys.argv[1]; sets = RECENT if '-hist' not in cmd else HIST; laws = ['PRE'] if '-hist' not in cmd else ['L' + s[1:] for s in HIST]
if cmd.startswith('fetch'):
    for s in laws + sets:
        for sym in ('BTCUSDT', 'NEARUSDT', 'ZECUSDT'): fetchmin.spot(sym, s)
    for s in sets:
        for c in ('NEAR', 'ZEC'): fetchmin.kalshi(c, s)
elif cmd.startswith('build'):
    for l in laws: law.fit(l)
    for s in sets: panel.build(s)
elif cmd.startswith('test'): test.main('NZ-RECENT' if cmd == 'test' else 'NZ-HIST')
