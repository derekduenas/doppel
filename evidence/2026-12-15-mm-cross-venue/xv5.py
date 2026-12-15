import sys, math, pickle; sys.path.insert(0,'wt-fresh/mm')
import numpy as np
from pathlib import Path
from mmx.data import Cache
def rmid(bid,ask):
    bid=np.asarray(bid,dtype=float); ask=np.asarray(ask,dtype=float)
    m=(bid+np.where(ask>0,ask,100.0))/2.0
    return np.where((bid<=0)&(ask<=0),np.nan,m)
NS=10**9; MS=10**6; S='/tmp/claude-0/s/731705863877/scratchpad/'
W=pickle.load(open(S+'xv-kdesign.pkl','rb')); c=Cache(Path(S+'mmcache'))
def tstat(x): return x.mean()/(x.std(ddof=1)/math.sqrt(len(x))) if len(x)>1 and x.std()>0 else 0.0
agree=0; gaps=[]
for d in W:
    b=c.window(d['slug']).book; t=(d['e']-30)*NS
    j=np.searchsorted(d['ktw'],t)-1; i=np.searchsorted(b.tw,t)-1
    km=float(rmid(d['kbid'][j,0],d['kask'][j,0])); pm=float(rmid(b.bid_px[i,0],b.ask_px[i,0])); gaps.append(km-pm)
    agree+=((km>50)==(d['y']==100))
print(f'30 s before the end: Kalshi on the side of the index settlement in {agree}/{len(W)} windows; Kalshi mid - PM mid then: max abs {np.max(np.abs(gaps)):.1f}c')
# maker view of PM taker prints: does Kalshi warn before the fills that hurt?
rec=[]
for wi,d in enumerate(W):
    w=c.window(d['slug']); b,tr=w.book,w.trades
    kt=d['ktw']; kmid=rmid(d['kbid'][:,0],d['kask'][:,0])
    pmid=rmid(b.bid_px[:,0],b.ask_px[:,0])
    at=lambda arr,tt,x: arr[np.clip(np.searchsorted(tt,x,side='right')-1,0,None)]
    tex=np.minimum(tr.tt,tr.tw); ok=(tex>kt[0]+2*NS)&(tex<(d['e']-40)*NS)
    t=tex[ok]; sgn=np.where(tr.taker_buy[ok],1.0,-1.0); q=tr.qty[ok]; px=tr.px[ok].astype(float)
    maker5=-sgn*(at(pmid,b.tw,t+5*NS)-px); maker30=-sgn*(at(pmid,b.tw,t+30*NS)-px)
    out=dict(wi=np.full(len(t),wi),q=q,m5=maker5,m30=maker30)
    for react in (20,50,100):
        for look in (250,1000):
            out[f'k{react}_{look}']=sgn*(at(kmid,kt,t-react*MS)-at(kmid,kt,t-react*MS-look*MS))
    out['p50_1000']=sgn*(at(pmid,b.tw,t-50*MS)-at(pmid,b.tw,t-1050*MS))
    rec.append(out)
R={k:np.concatenate([r[k] for r in rec]) for k in rec[0]}
fin=np.all([np.isfinite(v) for v in R.values()],axis=0); R={k:v[fin] for k,v in R.items()}
q=R['q']; wi=R['wi'].astype(int); n=len(W)
tot5=(R['m5']*q).sum()/100; tot30=(R['m30']*q).sum()/100
print(f'\nPM taker prints in 20 windows: {q.sum():.0f} contracts. Resting side of those trades (all makers together), before fees: 5 s markout {100*tot5/q.sum():+.2f}c/ct (${tot5:+.0f}), 30 s {100*tot30/q.sum():+.2f}c/ct (${tot30:+.0f})')
print('\nIf a maker pulled its quote whenever Kalshi had just moved against it (move over the look-back, known `react` ms before the trade):')
for key,label in (('k20_250','Kalshi moved >=1c in 250 ms, 20 ms to react'),('k50_250','Kalshi moved >=1c in 250 ms, 50 ms to react'),('k100_250','Kalshi moved >=1c in 250 ms, 100 ms to react'),('k50_1000','Kalshi moved >=1c in 1 s, 50 ms to react'),('k50_1000b','Kalshi moved >=2c in 1 s, 50 ms to react'),('p50_1000','PM own mid moved >=1c in 1 s (no Kalshi), 50 ms to react')):
    thr=2 if key.endswith('b') else 1; k=R[key.rstrip('b')]>=thr
    a=lambda m,col: (np.bincount(wi[m],weights=R[col][m]*q[m]/100,minlength=n))
    av5=a(k,'m5'); kp5=a(~k,'m5')
    print(f'  {label:52s}: avoids {q[k].sum()/q.sum():.0%} of fills; avoided fills {100*av5.sum()/q[k].sum():+.2f}c/ct at 5 s (t {tstat(av5):+.1f}), {100*a(k,"m30").sum()/q[k].sum():+.2f}c at 30 s | kept fills {100*kp5.sum()/q[~k].sum():+.2f}c/ct at 5 s (t {tstat(kp5):+.1f}), {100*a(~k,"m30").sum()/q[~k].sum():+.2f}c at 30 s (t {tstat(a(~k,"m30")):+.1f})')
