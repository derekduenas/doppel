"""Sizes only. For each snapshot: the favourite side's taker price q (yes ask = 1 - best no bid; no ask = 1 - best yes bid); when q is 0.90-0.98,
contracts resting at q and within 0.5 c and 1 c of q."""
import json, numpy as np, collections
R = collections.defaultdict(list); n = 0
for l in open('depth-raw.jsonl'):
    r = json.loads(l); b = r['book'].get('orderbook_fp');
    if not b or not b.get('yes_dollars') or not b.get('no_dollars'): continue
    n += 1
    for side, opp in (('yes', 'no_dollars'), ('no', 'yes_dollars')):
        L = sorted(((float(p), float(s)) for p, s in b[opp]), reverse=True)      # the other side's bids, best first: buying `side` at 1 - p
        q = 1 - L[0][0]
        if not 0.90 <= q <= 0.98: continue
        at = L[0][1]; h = sum(s for p, s in L if 1 - p <= q + 0.005 + 1e-9); c = sum(s for p, s in L if 1 - p <= q + 0.01 + 1e-9)
        R[r['coin']].append((q, at, h, c, abs(q * 100 - round(q * 100)) > 1e-6)); R['ALL'].append(R[r['coin']][-1])
print('snapshots with a two-sided book:', n)
for c, v in R.items():
    v = np.array(v, float); print(f"  {c:<5} favourite at 90-98 c: {len(v):>4} snapshots; resting at the best price: median {np.median(v[:, 1]):>7,.0f}, quartiles {np.percentile(v[:, 1], 25):,.0f} / {np.percentile(v[:, 1], 75):,.0f}, under 100 contracts {np.mean(v[:, 1] < 100) * 100:.0f}%; within 0.5 c median {np.median(v[:, 2]):,.0f}; within 1 c median {np.median(v[:, 3]):,.0f}; sub-penny best price {v[:, 4].mean() * 100:.0f}%")
