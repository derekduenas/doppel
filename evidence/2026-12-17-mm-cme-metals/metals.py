"""Gold and silver 15-minute markets: the minute-model study's download code with the series, folder and set dates swapped.
  metals.py fetch     (PRE and DISCOVERY only; sealed sets need RULE_FROZEN=yes and an amendment)"""
import os, sys, datetime as dt
os.environ['MINUTE'] = os.environ.get('MINUTE_METALS', '/tmp/claude-0/s/731705863877/scratchpad/metals')
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '2026-12-16-mm-minute-model'))
import fetchmin
D = fetchmin.D
fetchmin.SETS.clear()
fetchmin.SETS.update({'DISCOVERY': (D(2026, 10, 12), D(2026, 11, 3)), 'PRE': (D(2026, 10, 12) - dt.timedelta(days=38), D(2026, 10, 12))})
SERIES = ('GOLD', 'SILVER'); PERP = ('XAUUSDT', 'XAGUSDT')
if sys.argv[1] == 'fetch':
    for c in SERIES: fetchmin.kalshi(c, 'DISCOVERY')
    for s in ('DISCOVERY', 'PRE'):
        for p in PERP: fetchmin.perp(p, s)
if sys.argv[1] == 'fetch-test':      # needs RULE_FROZEN=yes; amendment 1
    fetchmin.SETS.update({'TEST-A': (D(2026, 11, 3), D(2026, 11, 24)), 'TEST-B': (D(2026, 11, 24), D(2026, 12, 17))})
    for s in ('TEST-A', 'TEST-B'):
        fetchmin.kalshi('GOLD', s); fetchmin.perp('XAUUSDT', s)
