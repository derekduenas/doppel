"""Shared settings for the gold/silver study: folder, sets, market hours."""
import os, sys, datetime as dt
os.environ['MINUTE'] = os.environ.get('MINUTE_METALS', '/tmp/claude-0/s/731705863877/scratchpad/metals')
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '2026-12-16-mm-minute-model'))
import numpy as np, fetchmin
from zoneinfo import ZoneInfo
D = fetchmin.D
fetchmin.SETS.clear()
fetchmin.SETS.update({'DISCOVERY': (D(2026, 10, 12), D(2026, 11, 3)), 'PRE': (D(2026, 10, 12) - dt.timedelta(days=38), D(2026, 10, 12)),
                      'TEST-A': (D(2026, 11, 3), D(2026, 11, 24)), 'TEST-B': (D(2026, 11, 24), D(2026, 12, 17))})
NY = ZoneInfo('America/New_York')
def mkt(t):
    """True where a 15-minute window may be listed: Sunday 18:00 to Friday 17:00 New York time, minus 17:00-18:00 daily."""
    out = np.zeros(len(t), bool); u, inv = np.unique(np.asarray(t) // 900, return_inverse=True); o = np.zeros(len(u), bool)
    for i, q in enumerate(u):
        d = dt.datetime.fromtimestamp(int(q) * 900, NY); wd, h = d.weekday(), d.hour
        o[i] = not (wd == 5 or h == 17 or (wd == 4 and h >= 17) or (wd == 6 and h < 18))
    return o[inv]
