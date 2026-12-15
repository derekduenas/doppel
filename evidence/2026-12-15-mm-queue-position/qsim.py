"""Touch-joining maker under different queue places. Research replay on design data; no orders."""
import sys, json, math, time; sys.path.insert(0,'/tmp/claude-0/s/731705863877/scratchpad/wt-fresh/mm')
import numpy as np
from pathlib import Path
from datetime import datetime, UTC
from concurrent.futures import ProcessPoolExecutor
from mmx.data import Cache, settle_from_index
from mmx.sim import SimParams, run_window, MarketView
NS=10**9; C=Path('/tmp/claude-0/s/731705863877/scratchpad/mmcache')
ts=lambda *a:int(datetime(*a,tzinfo=UTC).timestamp())
PERIODS=[(ts(2026,11,25,22),ts(2026,11,27,1)),(ts(2026,11,28,3),ts(2026,12,3,0))]
class TouchJoin:
    """Rest `size` at the best bid and the best ask; stop `stop_s` before the end; no inventory logic."""
    def __init__(self,end,size=100.0,stop_s=35.0,lo=5,hi=95,min_spread=1): self.end=end; self.size=size; self.stop=stop_s; self.lo=lo; self.hi=hi; self.ms=min_spread
    def decide(self,mv:MarketView):
        if mv.t>=(self.end-self.stop)*NS or mv.best_bid<=0 or mv.best_ask<=0 or mv.best_ask-mv.best_bid<self.ms: return None,None
        b=(mv.best_bid,self.size) if self.lo<=mv.best_bid<=self.hi else None
        a=(mv.best_ask,self.size) if self.lo<=mv.best_ask<=self.hi else None
        return b,a
def rmid(bid,ask):
    bid=bid.astype(float); ask=ask.astype(float); return np.where((bid<=0)&(ask<=0),np.nan,(bid+np.where(ask>0,ask,100.0))/2)
def job(args):
    slug,y,frac,lat,size=args
    cache=Cache(C); w=cache.window(slug); b=w.book
    if len(b.tw)<10: return None
    res=run_window(w,TouchJoin(w.end,size),SimParams(latency_ms=lat,max_inv=10**9,queue_frac=frac),y,(w.start+5)*NS,(w.end-1)*NS)
    mid=rmid(b.bid_px[:,0],b.ask_px[:,0])
    out=[]
    for f in res.fills:
        m=lambda H: (float(y) if f.t+H*NS>=w.end*NS else float(mid[max(np.searchsorted(b.tw,f.t+H*NS,side='right')-1,0)]))
        out.append((f.source,f.qty,f.side*(m(5)-f.px),f.side*(m(30)-f.px),f.side*(y-f.px)))
    return slug,w.end-w.start,w.start//900,res.n_orders,out
if __name__=='__main__':
    frac=float(sys.argv[1]); lat=float(sys.argv[2]); size=float(sys.argv[3]); step5=int(sys.argv[4]); outp=sys.argv[5]
    cache=Cache(C); jobs=[]; blocks=set()
    for t0,t1 in PERIODS:
        brti=cache.brti_raw(t0-3600,t1+3600)
        for i,slug in enumerate(cache.slugs(t0,t1)):
            w_s=int(datetime.strptime(slug[-16:],'%Y-%m-%d-%H%Mz').replace(tzinfo=UTC).timestamp()); dur=900 if '-15m-' in slug else 300
            blocks.add(w_s//900)
            y=settle_from_index(brti,w_s,w_s+dur)
            if y is None: continue
            if dur==300 and (w_s//300)%step5!=0: continue
            jobs.append((slug,y,frac,lat,size))
    t=time.time()
    with ProcessPoolExecutor(4) as ex: rows=[r for r in ex.map(job,jobs,chunksize=8) if r]
    json.dump(dict(frac=frac,lat=lat,size=size,step5=step5,nblocks=len(blocks),rows=rows),open(outp,'w'))
    print(f'frac {frac} lat {lat} size {size}: {len(rows)} windows in {time.time()-t:.0f}s',flush=True)
