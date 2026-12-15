import sys, math, pickle; sys.path.insert(0,'wt-fresh/mm')
import numpy as np
from pathlib import Path
from mmx.data import Cache
NS=10**9; MS=10**6; S='/tmp/claude-0/s/731705863877/scratchpad/'
W=pickle.load(open(S+'xv-kdesign.pkl','rb')); c=Cache(Path(S+'mmcache'))
feeK=lambda p: 0.07*p*(100-p)/100.0; feeP=lambda p: 0.0695*p*(100-p)/100.0
BOOKS={d['slug']:c.window(d['slug']) for d in W}
HOURS=sum(d['e']-d['s'] for d in W)/3600
# outcome agreement: Kalshi final mid vs PM settlement from the index
agree=0
for d in W:
    kf=(d['kbid'][-200:,0].astype(float).mean()+d['kask'][-200:,0].astype(float).mean())/2
    agree+=0

def tstat(x): return x.mean()/(x.std(ddof=1)/math.sqrt(len(x))) if len(x)>1 and x.std()>0 else 0.0
def sim(x, persist_ms=0, L=20, Lk=50, cap=100.0, cool_ms=500, fullfee=True, kslack=0.0):
    """Two-leg lock: fire when net edge after both fees >= x cents and has held persist_ms.
    PM leg: IOC at the price seen, filled against the first snapshot whose content time is >= arrival.
    Kalshi leg: for the PM-filled size, IOC at the Kalshi quote seen minus kslack, against the Kalshi
    book observed Lk ms later; whatever is not hedged is closed at that later Kalshi quote regardless."""
    out=[]
    for wi,d in enumerate(W):
        b=BOOKS[d['slug']].book
        lag=b.tt_lag_ms if b.tt_lag_ms is not None else np.full(len(b.tw),-50.0)
        content=np.maximum.accumulate(b.tw+np.where(np.isfinite(lag),lag,-50.0)*MS).astype(np.int64)
        kt=d['ktw']; kbid=d['kbid'][:,0].astype(float); kask=d['kask'][:,0].astype(float); kbq=d['kbidq'][:,0].astype(float); kaq=d['kaskq'][:,0].astype(float)
        pi=np.searchsorted(b.tw,kt,side='right')-1; pj=np.clip(pi,0,None)
        pbid=b.bid_px[pj,0].astype(float); pask=b.ask_px[pj,0].astype(float)
        ok=(pi>=0)&(pbid>0)&(pask>0)&b.open_[pj]&(kt-b.tw[pj]<1_500_000_000)&(kbid>0)&(kask>0)&(kt<(d['e']-5)*NS)
        for s in (1,-1):
            pp=pask if s>0 else pbid; kp=kbid if s>0 else kask
            gross=(kbid-pask) if s>0 else (pbid-kask)
            net=gross-feeK(kp)-(feeP(pp) if fullfee else 0.3*feeP(pp))
            on=ok&(net>=x)
            # time since the condition last turned on
            start=np.where(on&~np.r_[False,on[:-1]],kt,0); since=np.maximum.accumulate(start)
            cand=np.nonzero(on&(kt-since>=persist_ms*MS))[0]; last=-10**18
            for i in cand:
                t=kt[i]
                if t-last<cool_ms*MS: continue
                last=t; px0=pp[i]
                jn=np.searchsorted(content,t+L*MS,side='left'); q=cost=0.0
                if jn<len(b.tw) and b.tw[jn]-t<1_500_000_000 and b.open_[jn]:
                    lp=(b.ask_px[jn] if s>0 else b.bid_px[jn]).astype(float); lq=(b.ask_qty[jn] if s>0 else b.bid_qty[jn]).astype(float)
                    m=(lp>0)&((lp<=px0) if s>0 else (lp>=px0)); room=min(cap,(kbq[i] if s>0 else kaq[i]))
                    tk=np.diff(np.minimum(np.cumsum(lq*m),room),prepend=0.0); q=tk.sum(); cost=(tk*lp).sum()
                rec=dict(wi=wi,t=t,s=s,net=net[i],gross=gross[i],px0=px0,kp0=kp[i],q=q,tte=d['e']-t/NS)
                if q>0:
                    ap=cost/q; j=np.clip(np.searchsorted(kt,t+Lk*MS,side='right')-1,0,None)
                    hp=kbid[j] if s>0 else (kask[j] if kask[j]>0 else 100.0)
                    rec.update(ap=ap,hp=hp,slip=s*(hp-kp[i]),pnl_full=(s*(hp-ap)-feeK(hp)-feeP(ap))*q/100,pnl_reb=(s*(hp-ap)-feeK(hp)-0.3*feeP(ap))*q/100,
                               settle_unhedged=(s*(d['y']-ap)-0.3*feeP(ap))*q/100)
                out.append(rec)
    return out
def report(out,label):
    f=[r for r in out if r['q']>0]; n=len(out)
    if not f: print(f'  {label}: signals {n}, no fills'); return
    wi=np.array([r['wi'] for r in f]); q=np.array([r['q'] for r in f])
    pf=np.array([r['pnl_full'] for r in f]); pr=np.array([r['pnl_reb'] for r in f]); slip=np.array([r['slip'] for r in f])
    bf=np.bincount(wi,weights=pf,minlength=len(W)); br=np.bincount(wi,weights=pr,minlength=len(W))
    print(f"  {label}: signals {n} ({n/HOURS:.0f}/h) PM fills {len(f)} ({100*len(f)/n:.0f}%) contracts {q.sum():.0f} | Kalshi quote moved against us in {100*(slip<0).mean():.0f}% (avg {slip.mean():+.2f}c)"
          f" | locked P&L full fees ${pf.sum():+.0f} ({100*pf.sum()/q.sum():+.2f}c/ct, t {tstat(bf):+.1f}, ${pf.sum()/HOURS*24:+.0f}/day, windows + {int((bf>0).sum())} - {int((bf<0).sum())}) | PM rebated ${pr.sum():+.0f} (t {tstat(br):+.1f}, ${pr.sum()/HOURS*24:+.0f}/day)")
print(f'\n== two-leg lock, K-DESIGN ({HOURS:.1f} h, {len(W)} windows). net edge threshold x is after BOTH full fees')
for persist in (0,200,1000):
    for x in (0.0,0.5,1.0,2.0):
        report(sim(x,persist),f'x>={x:3.1f}c held {persist:4d} ms, cap 100')
print('\n== size and speed, x>=0.5c held 200 ms')
for cap in (100,500,2000): report(sim(0.5,200,cap=cap),f'cap {cap}')
for L,Lk in ((20,50),(100,150),(300,400),(1000,1200)): report(sim(0.5,200,L=L,Lk=Lk),f'PM latency {L} ms, Kalshi observed {Lk} ms')
print('\n== where (x>=0.5c held 200 ms, cap 500)')
o=sim(0.5,200,cap=500); f=[r for r in o if r['q']>0]
for name,fn in (('PM price 0-15 / 85-100',lambda r:r['px0']<15 or r['px0']>85),('PM price 15-85',lambda r:15<=r['px0']<=85),('last 60 s',lambda r:r['tte']<60),('60-300 s to end',lambda r:60<=r['tte']<300),('>300 s to end',lambda r:r['tte']>=300),('buy PM / sell Kalshi',lambda r:r['s']>0),('buy Kalshi / sell PM',lambda r:r['s']<0)):
    g=[r for r in f if fn(r)]; q=sum(r['q'] for r in g)
    print(f"  {name:26s} fills {len(g):4d} contracts {q:7.0f} full fees ${sum(r['pnl_full'] for r in g):+7.0f} ({100*sum(r['pnl_full'] for r in g)/max(q,1):+.2f}c/ct)")
pickle.dump(o,open(S+'xv3-fills.pkl','wb'))
