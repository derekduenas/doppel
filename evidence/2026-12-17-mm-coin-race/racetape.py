"""Trade tape of the Coin Race markets of one set (public REST, one request per market).
  racetape.py SET   -> {OUT}/tape-{SET}.npz : ev (event index into race-{SET}.npz), coin, t (seconds, microsecond precision), price (yes price), n (contracts), side (+1 taker bought yes, -1 taker bought no)"""
import sys, os, time, datetime as dt, concurrent.futures as cf, numpy as np
import json, urllib.request, urllib.error
from racefetch import OUT, COINS, guard
B = 'https://api.elections.kalshi.com/trade-api/v2'
def get(u):
    """short back-off: about half of all requests are refused whatever the pace."""
    for k in range(200):
        try:
            with urllib.request.urlopen(urllib.request.Request(B + u, headers={'User-Agent': 'research-client'}), timeout=30) as r: return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code in (400, 404): return {}
            time.sleep(min(6, 0.4 + 0.3 * k))
        except Exception: time.sleep(min(6, 0.4 + 0.3 * k))
    raise SystemExit('gave up: ' + u)

def tape(name):
    guard(name); K = np.load(f'{OUT}/race-{name}.npz'); ev = K['event']; jobs = [(i, q, f'{e}-{c}') for i, e in enumerate(ev) for q, c in enumerate(COINS)]
    def one(job):
        i, q, t = job; rows, cur = [], ''
        while True:
            j = get(f'/markets/trades?ticker={t}&limit=1000' + (f'&cursor={cur}' if cur else '')); tr = j.get('trades', [])
            rows += [(i, q, dt.datetime.fromisoformat(x['created_time'].replace('Z', '+00:00')).timestamp(), float(x['yes_price_dollars']), float(x['count_fp']), 1.0 if x['taker_side'] == 'yes' else -1.0) for x in tr]
            cur = j.get('cursor') or ''; time.sleep(0.1)
            if not cur or not tr: return rows
    out, done = [], 0
    with cf.ThreadPoolExecutor(int(os.environ.get('THREADS', 6))) as ex:
        for rows in ex.map(one, jobs):
            out += rows; done += 1
            if done % 250 == 0: print(name, done, '/', len(jobs), 'trades', len(out), flush=True)
    A = np.array(out, float).reshape(-1, 6); o = np.lexsort((A[:, 2], A[:, 0])); A = A[o]
    np.savez_compressed(f'{OUT}/tape-{name}.npz', ev=A[:, 0].astype('i4'), coin=A[:, 1].astype('i1'), t=A[:, 2], price=A[:, 3], n=A[:, 4], side=A[:, 5].astype('i1')); print('done', name, len(A), 'trades', flush=True)
if __name__ == '__main__': tape(sys.argv[1])
