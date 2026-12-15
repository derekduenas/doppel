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
feeK=lambda p: 0.07*p*(100-p)/100.0; feeP=lambda p: 0.0695*p*(100-p)/100.0
P=lambda x,q=(10,50,90):np.round(np.percentile(x,q),2) if len(x) else 'n/a'
# 1. crossed books with the right fee
cat=lambda k:np.concatenate([d[k][d['ok']] for d in W])
kb,ka,pb,pa=cat('kb'),cat('ka'),cat('pb'),cat('pa')
print('== crossed books on a 50 ms grid (share of time), 20 windows')
for name,e,pp,kp in (('buy PM / sell Kalshi',kb-pa,pa,kb),('buy Kalshi / sell PM',pb-ka,pb,ka)):
    n_r=e-feeK(kp)-0.3*feeP(pp); n_f=e-feeK(kp)-feeP(pp)
    print(f'  {name}: gap>0 {100*(e>0).mean():.2f}%  after both fees (PM rebated) >0 {100*(n_r>0).mean():.3f}%  (PM full) >0 {100*(n_f>0).mean():.3f}%  >=1c {100*(n_f>=1).mean():.3f}%')
BOOKS={d['slug']:c.window(d['slug']) for d in W}
def sim(theta, L=10, Lk=50, cap=100.0, cool_ms=500, direction='k->pm'):
    """Take PM when Kalshi's opposite quote is theta cents through PM's quote. Per-fill records."""
    out=[]
    for wi,d in enumerate(W):
        w=BOOKS[d['slug']]; b=w.book
        lag=b.tt_lag_ms if b.tt_lag_ms is not None else np.full(len(b.tw),-50.0)
        content=np.maximum.accumulate(b.tw+np.where(np.isfinite(lag),lag,-50.0)*MS).astype(np.int64)
        kt=d['ktw']; kbid=d['kbid'][:,0].astype(float); kask=d['kask'][:,0].astype(float)
        pi=np.searchsorted(b.tw,kt,side='right')-1; ok=(pi>=0)
        pj=np.clip(pi,0,None)
        pbid=b.bid_px[pj,0].astype(float); pask=b.ask_px[pj,0].astype(float)
        ok&=(pbid>0)&(pask>0)&b.open_[pj]&(kt-b.tw[pj]<1_500_000_000)&(kbid>0)&(kask>0)&(kt<(d['e']-5)*NS)
        pmid_at=lambda t: (lambda j:rmid(b.bid_px[j,0],b.ask_px[j,0]))(np.clip(np.searchsorted(b.tw,t,side='right')-1,0,None))
        def kq(t):
            j=np.clip(np.searchsorted(kt,t,side='right')-1,0,None); return kbid[j],kask[j]
        for s in (1,-1):
            edge=(kbid-pask) if s>0 else (pbid-kask)
            cand=np.nonzero(ok&(edge>=theta))[0]; last=-10**18
            for i in cand:
                t=kt[i]
                if t-last<cool_ms*MS: continue
                last=t
                px0=pask[i] if s>0 else pbid[i]
                jn=np.searchsorted(content,t+L*MS,side='left')
                q=cost=0.0
                if jn<len(b.tw) and b.tw[jn]-t<1_500_000_000 and b.open_[jn]:
                    lp=(b.ask_px[jn] if s>0 else b.bid_px[jn]).astype(float); lq=(b.ask_qty[jn] if s>0 else b.bid_qty[jn]).astype(float)
                    m=(lp>0)&((lp<=px0) if s>0 else (lp>=px0)); tk=np.diff(np.minimum(np.cumsum(lq*m),cap),prepend=0.0)
                    q=tk.sum(); cost=(tk*lp).sum()
                shown=float(((b.ask_qty[pj[i]] if s>0 else b.bid_qty[pj[i]])[(b.ask_px[pj[i]] if s>0 else b.bid_px[pj[i]])==px0]).sum())
                rec=dict(wi=wi,t=t,s=s,edge=edge[i],px0=px0,q=q,shown=shown,tte=d['e']-t/NS)
                if q>0:
                    ap=cost/q; rec['ap']=ap
                    for H in (1,5,30):
                        rec[f'mo{H}']=s*(pmid_at(np.array([t+H*NS]))[0]-ap)
                    kb2,ka2=kq(np.array([t+Lk*MS])); hp=kb2[0] if s>0 else ka2[0]
                    rec['lock']=s*(hp-ap); rec['feeK']=feeK(hp); rec['feeP']=feeP(ap)
                    rec['settle']=s*(d['y']-ap) if d['y'] is not None else np.nan
                out.append(rec)
    return out
def tstat(x): return x.mean()/(x.std(ddof=1)/math.sqrt(len(x))) if len(x)>1 and x.std()>0 else 0.0
def report(out,label):
    n=len(out); f=[r for r in out if r['q']>0]
    if not f: print(f'  {label}: signals {n}, fills 0'); return
    q=np.array([r['q'] for r in f]); wi=np.array([r['wi'] for r in f]); nb=len(W); hours=sum(d['e']-d['s'] for d in W)/3600
    def col(k,fee): 
        v=np.nan_to_num(np.array([ (r[k]-fee(r))*r['q'] for r in f]))/100; per=np.bincount(wi,weights=v,minlength=nb); return v.sum(), tstat(per), 100*v.sum()/q.sum()
    z=lambda r:0.0; fr=lambda r:0.3*r['feeP']; ff=lambda r:r['feeP']
    s=f"  {label}: signals {n} ({n/hours:.0f}/h) fills {len(f)} ({100*len(f)/n:.0f}%) contracts {q.sum():.0f} | PM markout before fee: "
    s+=' '.join(f"{H}s {col(f'mo{H}',z)[2]:+.2f}c (t {col(f'mo{H}',z)[1]:+.1f})" for H in (1,5,30))
    lr=col('lock',lambda r:r['feeK']+0.3*r['feeP']); lf=col('lock',lambda r:r['feeK']+r['feeP']); lg=col('lock',z)
    s+=f"\n      30s markout after PM fee: rebated ${col('mo30',fr)[0]:+.0f} (t {col('mo30',fr)[1]:+.1f}), full ${col('mo30',ff)[0]:+.0f} (t {col('mo30',ff)[1]:+.1f})"
    s+=f" | hedged on Kalshi: gross {lg[2]:+.2f}c, after both fees rebated ${lr[0]:+.0f} ({lr[2]:+.2f}c, t {lr[1]:+.1f}), full ${lf[0]:+.0f} ({lf[2]:+.2f}c, t {lf[1]:+.1f})"
    st=col('settle',fr); s+=f" | to settlement rebated ${st[0]:+.0f} (t {st[1]:+.1f})"
    print(s)
print('\n== take PM when Kalshi is theta cents through PM (cap 100, 500 ms cooldown). L = ms from Kalshi update seen to order at PM')
for L in (10,50):
    for th in (1,2,3,4):
        report(sim(th,L),f'theta {th} L {L:3d}')
pickle.dump(sim(2,10),open(S+'xv-fills-th2-L10.pkl','wb'))
