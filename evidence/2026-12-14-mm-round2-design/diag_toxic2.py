"""DESIGN2: for each candidate fast feed, how much of Sentinel's fill volume (and loss) was
preceded by an adverse move of that feed (in cents of P(Up), via the model's dP/dD)?
Fills come from one fixed Sentinel run (h 2c, lead_beta 1, guard $10, latency 50 ms) on every
third DESIGN2 window."""
import sys, pickle; sys.path.insert(0,'wt-fresh/mm')
import numpy as np
from pathlib import Path
from datetime import datetime, UTC
from mmx.data import Cache
from mmx.run import run
from mmx.sentinel import LeadFeed, SentinelParams
from mmx.sim import SimParams
NS=10**9
C=Cache(Path('mmcache'))
T0=int(datetime(2026,11,28,3,tzinfo=UTC).timestamp()); T1=int(datetime(2026,12,3,0,tzinfo=UTC).timestamp())
tracks=pickle.load(open('tracks-design2-received.pkl','rb'))
def feed(stream, kind):
    d=(C.spot if kind=='spot' else C.lead)(stream,T0-120,T1+120); return LeadFeed(d['tw'],d['px'])
F={'binance_perp':feed('lead_binance_perp_trades','lead'),'coinbase_trades':feed('spot_coinbase','spot'),
   'coinbase_l2mid':feed('spot_l2_coinbase','lead'),'gemini_l2mid':feed('spot_l2_gemini','lead')}
br=C.brti_raw(T0-3600,T1+3600)
slugs=C.slugs(T0,T1)[::3]
fills_p=Path('d2-sentinel-fills.pkl')
if fills_p.exists(): fills=pickle.load(open(fills_p,'rb'))
else:
    rows=run(C,slugs,tracks,SentinelParams(h_c=2,lead_beta=1.0,guard_usd=10),SimParams(max_inv=50,latency_ms=50),br,lead=F['binance_perp'])
    fills=[f|{'slug':r['slug']} for r in rows if 'excluded' not in r for f in r['fills'] if np.isfinite(f['mk5'])]
    pickle.dump(fills,open(fills_p,'wb'))
q=np.array([f['qty'] for f in fills]); mk5=np.array([f['mk5'] for f in fills])
dp=np.array([tracks[f['slug']].dpdd_c[max(tracks[f['slug']].at(f['t']),0)] for f in fills])
loss=-(mk5*q).sum()
print(f"fills {len(fills)} contracts {q.sum():.0f} qty-weighted mk5 {np.average(mk5,weights=q):+.2f}c  total 5s markout loss ${loss/100:.0f}")
for W in (100,300,1000):
    print(f"\nadverse move of each feed in the {W} ms before the fill (cents of P(Up)):")
    print(f"{'feed':16s} {'>=0.5c share':>13s} {'its mk5':>8s} {'its loss share':>15s} {'<0.5c mk5':>10s} {'after-1s corr':>14s}")
    for name,L in F.items():
        a=np.array([L.at(f['t'])[0] for f in fills]); b=np.array([L.at(f['t']-W*1_000_000)[0] for f in fills])
        c=np.array([L.at(f['t']+NS)[0] for f in fills])
        side=np.array([f['side'] for f in fills])
        adv=-side*dp*(a-b); aft=-side*dp*(c-a)
        ok=np.isfinite(adv); m=ok&(adv>=0.5); n_=ok&(adv<0.5)
        ls=(-(mk5[m]*q[m]).sum())/loss
        cr=np.corrcoef(aft[ok&np.isfinite(aft)],-mk5[ok&np.isfinite(aft)])[0,1]
        print(f"{name:16s} {q[m].sum()/q[ok].sum():13.1%} {np.average(mk5[m],weights=q[m]):+8.2f} {ls:15.1%} {np.average(mk5[n_],weights=q[n_]):+10.2f} {cr:14.2f}")
