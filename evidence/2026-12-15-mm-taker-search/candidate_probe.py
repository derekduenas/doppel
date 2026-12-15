import sys, pickle, math; sys.path.insert(0,'mm')
import numpy as np
from pathlib import Path
from datetime import datetime, UTC
from mmx.data import Cache
from mmx.sentinel import LeadFeed
from mmx.takers import build, score, _tte
S='/tmp/claude-0/s/731705863877/scratchpad/'
PER={'design2':((2026,11,28,3),(2026,12,3,0),['tracks-design2-received.pkl']),'devspent':((2026,11,25,22),(2026,11,26,20),['tracks-dev-received.pkl','tracks-spent-received.pkl'])}
FE={}
for per,(a,b,trs) in PER.items():
    for cap in (100,500,2000):
        fp=Path(S+f'takerfeat-{per}-{cap}.pkl')
        if cap==100 and Path(S+f'takerfeat-{per}.pkl').exists(): FE[(per,cap)]=pickle.load(open(S+f'takerfeat-{per}.pkl','rb')); continue
        if fp.exists(): FE[(per,cap)]=pickle.load(open(fp,'rb')); continue
        T0=int(datetime(*a,tzinfo=UTC).timestamp()); T1=int(datetime(*b,tzinfo=UTC).timestamp())
        c=Cache(Path(S+'mmcache')); tr={}
        for t in trs: tr.update(pickle.load(open(S+t,'rb')))
        FE[(per,cap)]=build(c,tr,None,T0,T1,cap=float(cap)); pickle.dump(FE[(per,cap)],open(fp,'wb'))
def tstat(x): return x.mean()/(x.std(ddof=1)/math.sqrt(len(x))) if x.std()>0 else 0.0
def run(name,fn,dur,cap=100,cool_s=10,max_n=3):
    res={}; pers={'reb':[],'base':[]}
    for per in PER:
        f,m=FE[(per,cap)]; side=np.nan_to_num(np.asarray(fn(f),dtype=float)).astype(int)
        r=score(f,m,np.where(f['dur']==dur,side,0),cool_s=cool_s,max_n=max_n); res[per]=r
        for k in pers: pers[k].append(r.get(f'per_{k}',np.zeros(len(m['all_blocks']))))
    pr=np.concatenate(pers['reb']); pb=np.concatenate(pers['base'])
    d,v=res['design2'],res['devspent']; days=len(pr)*900/86400
    print(f"{name:46s} cap {cap:4d} | D2 fills {d['fills']:4d} gross {d.get('gross_cpc',0):+6.2f}c t_reb {d['t_reb']:+5.2f} | DEV+SP fills {v['fills']:4d} gross {v.get('gross_cpc',0):+6.2f}c t_reb {v['t_reb']:+5.2f} | POOLED {len(pr)} blocks: reb ${pr.sum():+7.0f} (${pr.sum()/days:+6.0f}/day) t {tstat(pr):+5.2f} | base ${pb.sum():+7.0f} t {tstat(pb):+5.2f}")
tight=lambda f: f['ba']-f['bb']<=2
print('--- follow taker flow, 15m windows')
for T in (10,60):
    for X in ((1000,2000,3000,5000) if T==10 else (2000,3000,5000,8000,12000)):
        run(f'flow{T}>={X} follow, tte>=20',lambda f,T=T,X=X:_tte(f,20,1e9)*tight(f)*(1*(f[f'flow{T}']>=X)-1*(f[f'flow{T}']<=-X)),900)
print('--- same on 5m windows')
for T,X in ((10,2000),(60,5000),(60,8000)):
    run(f'flow{T}>={X} follow 5m',lambda f,T=T,X=X:_tte(f,20,1e9)*tight(f)*(1*(f[f'flow{T}']>=X)-1*(f[f'flow{T}']<=-X)),300)
print('--- size and frequency, flow60>=5000 follow 15m')
for cap in (100,500,2000):
    for max_n in (1,3,10):
        run(f'flow60>=5000 follow, max {max_n}/window',lambda f:_tte(f,20,1e9)*tight(f)*(1*(f['flow60']>=5000)-1*(f['flow60']<=-5000)),900,cap=cap,max_n=max_n)
print('--- buy the favourite late, 5m windows (one order per window)')
for lo,hi in ((70,95),(80,95),(85,95),(90,97)):
    for a,b in ((30,120),(60,120),(30,60),(120,300)):
        run(f'favourite {lo}-{hi}, tte {a}-{b}',lambda f,lo=lo,hi=hi,a=a,b=b:(f['ba']-f['bb']<=3)*_tte(f,a,b)*(1*((f['mid']>=lo)&(f['mid']<hi))-1*((f['mid']<=100-lo)&(f['mid']>100-hi))),300,cool_s=30,max_n=1)
print('--- favourite late, 15m windows')
for lo,hi in ((80,95),):
    for a,b in ((30,120),(120,300)):
        run(f'favourite {lo}-{hi}, tte {a}-{b}',lambda f,lo=lo,hi=hi,a=a,b=b:(f['ba']-f['bb']<=3)*_tte(f,a,b)*(1*((f['mid']>=lo)&(f['mid']<hi))-1*((f['mid']<=100-lo)&(f['mid']>100-hi))),900,cool_s=30,max_n=1)
