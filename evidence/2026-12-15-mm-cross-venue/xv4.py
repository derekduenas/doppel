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
print('== outcome check: mids 5 s before the end')
agree=0
for d in W:
    b=c.window(d['slug']).book; t=(d['e']-5)*NS
    j=np.searchsorted(d['ktw'],t)-1; i=np.searchsorted(b.tw,t)-1
    km=float(rmid(d['kbid'][j,0],d['kask'][j,0])); pm=float(rmid(b.bid_px[i,0],b.ask_px[i,0]))
    ok=(km>50)==(d['y']==100); agree+=ok
    if not ok or abs(km-pm)>10: print('  ',d['slug'][-10:],'kalshi mid',km,'pm mid',pm,'index settle',d['y'], 'kalshi last row age s',round((t-d['ktw'][j])/1e9,1))
print(f'  Kalshi price 5 s before end on the same side as the index settlement: {agree}/{len(W)}')
# PM taker prints vs the Kalshi-PM gap just before
rows=[]
for wi,d in enumerate(W):
    w=c.window(d['slug']); b,tr=w.book,w.trades
    kt=d['ktw']; kmid=rmid(d['kbid'][:,0],d['kask'][:,0])
    pmid=rmid(b.bid_px[:,0],b.ask_px[:,0])
    tex=np.minimum(tr.tt,tr.tw)   # execution time estimate
    ok=(tex>kt[0]+NS)&(tex<(d['e']-35)*NS)
    for lead_ms in (0,50,100,200):
        t0=tex[ok]-lead_ms*MS
        kj=np.clip(np.searchsorted(kt,t0,side='right')-1,0,None); pj=np.clip(np.searchsorted(b.tw,t0-50*MS,side='right')-1,0,None)
        gap=kmid[kj]-pmid[pj]   # Kalshi mid minus PM mid as known just before the trade
        sgn=np.where(tr.taker_buy[ok],1.0,-1.0)
        m30=pmid[np.clip(np.searchsorted(b.tw,tex[ok]+30*NS,side='right')-1,0,None)]
        k1=kmid[np.clip(np.searchsorted(kt,tex[ok]-1000*MS,side='right')-1,0,None)]
        rows.append((np.full(ok.sum(),lead_ms),np.full(ok.sum(),wi),sgn*gap,tr.qty[ok],sgn*(m30-tr.px[ok]),sgn*(kmid[kj]-k1)))
R=[np.concatenate([r[i] for r in rows]) for i in range(6)]
fin=np.isfinite(R[2])&np.isfinite(R[4])&np.isfinite(R[5]); R=[x[fin] for x in R]
print('\n== do PM takers trade in the direction Kalshi has already moved? (20 windows, taker prints, volume-weighted)')
for lead in (0,50,100,200):
    m=R[0]==lead; g=R[2][m]; q=R[3][m]; mo=R[4][m]; km1=R[5][m]; wi=R[1][m].astype(int)
    print(f'  Kalshi mid {lead:3d} ms before the trade minus PM mid, in the taker\'s direction: mean {np.average(g,weights=q):+.2f}c | share of volume with gap >=1c: {q[g>=1].sum()/q.sum():.2f}, <=-1c: {q[g<=-1].sum()/q.sum():.2f} | Kalshi move over prior 1 s in taker direction {np.average(km1,weights=q):+.2f}c')
m=R[0]==50; g=R[2][m]; q=R[3][m]; mo=R[4][m]; wi=R[1][m].astype(int)
print('  PM taker 30 s markout (before fee) by Kalshi gap 50 ms before the trade:')
for lo,hi in ((-99,-1),(-1,-0.01),(-0.01,0.99),(0.99,1.99),(1.99,99)):
    k=(g>lo)&(g<=hi)
    per=np.bincount(wi[k],weights=mo[k]*q[k],minlength=len(W)); pq=np.bincount(wi[k],weights=q[k],minlength=len(W))
    print(f'    gap ({lo:+.0f},{hi:+.0f}]c: volume share {q[k].sum()/q.sum():.2f} contracts {q[k].sum():9.0f} markout {np.average(mo[k],weights=q[k]):+.2f}c/ct (t {tstat(per):+.1f})')
