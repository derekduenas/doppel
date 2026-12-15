"""Touch-joining maker with a Kalshi guard, K-DESIGN 15m windows only. Research replay; no orders."""
import sys, math, pickle; sys.path.insert(0,'/tmp/claude-0/s/731705863877/scratchpad/wt-fresh/mm')
import numpy as np
from concurrent.futures import ProcessPoolExecutor
from mmx.data import Cache
from mmx.sim import SimParams, run_window, MarketView
import qsim
NS=10**9; S='/tmp/claude-0/s/731705863877/scratchpad/'
W=pickle.load(open(S+'xv-kdesign.pkl','rb'))
class KGuard:
    """Join the best bid only while Kalshi's mid is at least theta cents above it; mirror for the ask.
    theta=None means no guard. kview_ms delays the Kalshi view (0 = as received at the recorder)."""
    def __init__(self,end,ktw,kmid,theta,size=100.0,stop_s=35.0,kview_ms=0.0):
        self.end=end; self.ktw=ktw; self.kmid=kmid; self.th=theta; self.size=size; self.stop=stop_s; self.kd=int(kview_ms*1e6)
    def decide(self,mv:MarketView):
        if mv.t>=(self.end-self.stop)*NS or mv.best_bid<=0 or mv.best_ask<=0 or mv.best_ask<=mv.best_bid: return None,None
        b=(mv.best_bid,self.size) if 5<=mv.best_bid<=95 else None
        a=(mv.best_ask,self.size) if 5<=mv.best_ask<=95 else None
        if self.th is not None:
            j=np.searchsorted(self.ktw,mv.t-self.kd,side='right')-1
            if j<0 or mv.t-self.ktw[j]>2*NS: return None,None
            km=self.kmid[j]
            if not km==km: return None,None
            if b and km-mv.best_bid<self.th: b=None
            if a and mv.best_ask-km<self.th: a=None
        return b,a
def job(args):
    i,theta,frac,lat,size,kview=args
    d=W[i]; cache=Cache(qsim.C); w=cache.window(d['slug']); b=w.book
    kb=d['kbid'][:,0].astype(float); ka=d['kask'][:,0].astype(float)
    kmid=np.where((kb<=0)&(ka<=0),np.nan,(kb+np.where(ka>0,ka,100.0))/2)
    chg=np.r_[True,kmid[1:]!=kmid[:-1]]
    ticks=(d['ktw'][chg]+int(kview*1e6)) if theta is not None else None
    t_from=max((w.start+5)*NS,int(d['ktw'][0])+NS)
    res=run_window(w,KGuard(w.end,d['ktw'],kmid,theta,size,kview_ms=kview),SimParams(latency_ms=lat,max_inv=10**9,queue_frac=frac),d['y'],t_from,(w.end-1)*NS,extra_ticks=ticks)
    mid=qsim.rmid(b.bid_px[:,0],b.ask_px[:,0]); out=[]
    for f in res.fills:
        m=lambda H: (float(d['y']) if f.t+H*NS>=w.end*NS else float(mid[max(np.searchsorted(b.tw,f.t+H*NS,side='right')-1,0)]))
        out.append((f.source,f.qty,f.side*(m(5)-f.px),f.side*(m(30)-f.px),f.side*(d['y']-f.px)))
    return i,res.n_orders,out
def tstat(x): return x.mean()/(x.std(ddof=1)/math.sqrt(len(x))) if x.std()>0 else 0.0
if __name__=='__main__':
    hours=len(W)*0.25
    print(f'K-DESIGN, {len(W)} fifteen-minute windows ({hours:.1f} h). Maker rests 100 at the best bid and ask; t-scores are across the 20 windows.')
    cfgs=[(None,1.0,100,0),(None,0.0,100,0)]+[(th,fr,lat,kv) for th in (0.0,0.5,1.0,1.5) for fr in (1.0,0.0) for lat,kv in ((100,0),)]+[(1.0,1.0,20,0),(1.0,0.0,20,0),(1.0,1.0,100,100),(1.0,0.0,100,100)]
    with ProcessPoolExecutor(4) as ex:
        for th,fr,lat,kv in cfgs:
            rows=list(ex.map(job,[(i,th,fr,lat,100.0,kv) for i in range(len(W))]))
            per={h:np.zeros(len(W)) for h in (0,1,2)}; src={}; Q=0; n_ord=sum(r[1] for r in rows)
            for i,_,fills in rows:
                for s,q,m5,m30,st in fills:
                    Q+=q; a=src.setdefault(s,[0.0,0.0,0.0,0.0]); a[0]+=q
                    for h,v in enumerate((m5,m30,st)):
                        if v==v: per[h][i]+=q*v/100; a[1+h]+=q*v/100
            lab=('no guard' if th is None else f'Kalshi mid >= {th:.1f}c beyond our price')+f', place {100*fr:.0f}% back, latency {lat} ms'+(f', Kalshi seen {kv} ms late' if kv else '')
            print(f"  {lab}: orders {n_ord/hours:,.0f}/h, {Q:,.0f} contracts ({Q/hours*24:,.0f}/day) | 5 s ${per[0].sum():+,.0f} ({100*per[0].sum()/max(Q,1):+.2f}c, t {tstat(per[0]):+.1f}, ${per[0].sum()/hours*24:+,.0f}/day) | 30 s ${per[1].sum():+,.0f} ({100*per[1].sum()/max(Q,1):+.2f}c, t {tstat(per[1]):+.1f}) | settle ${per[2].sum():+,.0f} (t {tstat(per[2]):+.1f})")
            print('      '+' | '.join(f"{name}: {100*src[k][0]/Q:4.1f}%, 5 s {100*src[k][1]/src[k][0]:+.2f}c" for k,name in (('print_at','queue fill'),('print_through','trade through us'),('cross','book through us')) if k in src),flush=True)
