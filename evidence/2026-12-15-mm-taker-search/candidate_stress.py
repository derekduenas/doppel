import sys, pickle, math; sys.path.insert(0,'wt-fresh/mm')
import numpy as np
from pathlib import Path
from datetime import datetime, UTC
from mmx.data import Cache
import mmx.takers as T
from mmx.takers import build, score, entries, _tte, REBATE
S='/tmp/claude-0/s/731705863877/scratchpad/'
PER={'design2':((2026,11,28,3),(2026,12,3,0),['tracks-design2-received.pkl']),'devspent':((2026,11,25,22),(2026,11,26,20),['tracks-dev-received.pkl','tracks-spent-received.pkl'])}
def feats(per,lat):
    fp=Path(S+(f'takerfeat-{per}.pkl' if lat==50 else f'takerfeat-{per}-lat{lat}.pkl'))
    if fp.exists(): return pickle.load(open(fp,'rb'))
    a,b,trs=PER[per]; T0=int(datetime(*a,tzinfo=UTC).timestamp()); T1=int(datetime(*b,tzinfo=UTC).timestamp())
    tr={}
    for t in trs: tr.update(pickle.load(open(S+t,'rb')))
    T.LAT_MS=lat; r=build(Cache(Path(S+'mmcache')),tr,None,T0,T1); T.LAT_MS=50
    pickle.dump(r,open(fp,'wb')); return r
def tstat(x): return x.mean()/(x.std(ddof=1)/math.sqrt(len(x))) if x.std()>0 else 0.0
tight=lambda f: f['ba']-f['bb']<=2
def sig(X,extra=lambda f:1): return lambda f:_tte(f,20,1e9)*tight(f)*extra(f)*(1*(f['flow60']>=X)-1*(f['flow60']<=-X))
def detail(f,m,fn,dur=900,cool_s=10,max_n=3):
    side=np.where(f['valid']&(f['dur']==dur),np.nan_to_num(np.asarray(fn(f),dtype=float)).astype(int),0)
    e=entries(side,f['wi'],f['t'],cool_s,max_n); s=side[e]
    q=np.where(s>0,f['bq'][e],f['sq'][e]); cost=np.where(s>0,f['bcost'][e],f['scost'][e]); fee=np.where(s>0,f['bfee'][e],f['sfee'][e])
    gross=np.where(s>0,f['y'][e]*q-cost,cost-f['y'][e]*q)
    bi=np.searchsorted(m['all_blocks'],m['blk'][f['wi'][e]])
    return dict(e=e,s=s,q=q,cost=cost,fee=fee,gross=gross,bi=bi,nb=len(m['all_blocks']))
def pooled(fn,lat=50,**kw):
    pr=[];pb=[];orders=fills=0;q=0;g=0
    for per in PER:
        f,m=feats(per,lat); d=detail(f,m,fn,**kw)
        pr.append(np.bincount(d['bi'],weights=(d['gross']-(1-REBATE)*d['fee'])/100,minlength=d['nb']))
        pb.append(np.bincount(d['bi'],weights=(d['gross']-d['fee'])/100,minlength=d['nb']))
        orders+=len(d['e']); fills+=int((d['q']>0).sum()); q+=d['q'].sum(); g+=d['gross'].sum()
    pr=np.concatenate(pr); pb=np.concatenate(pb)
    return f"orders {orders:5d} fills {fills:5d} ({100*fills/max(orders,1):3.0f}%) contracts {q:8.0f} gross {g/max(q,1):+6.2f}c/ct | reb ${pr.sum():+7.0f} t {tstat(pr):+5.2f} | full fee ${pb.sum():+7.0f} t {tstat(pb):+5.2f}"
print('y values:',np.unique(feats('design2',50)[0]['y']))
print('\n== 1. P&L by day (rebated fee, cap 100, max 3 per window), 15m flow60 follow')
for X in (5000,8000):
    for per in PER:
        f,m=feats(per,50); d=detail(f,m,sig(X)); per_b=np.bincount(d['bi'],weights=(d['gross']-(1-REBATE)*d['fee'])/100,minlength=d['nb'])
        day=(m['all_blocks']*900)//86400; 
        print(f'  >={X} {per}: '+'  '.join(f"{datetime.fromtimestamp(int(dd)*86400,UTC):%m-%d} ${per_b[day==dd].sum():+.0f}" for dd in np.unique(day)), f"| blocks with a trade {int((np.bincount(d['bi'],minlength=d['nb'])>0).sum())}/{d['nb']}, winning blocks {int((per_b>0).sum())}, losing {int((per_b<0).sum())}, best block ${per_b.max():+.0f}, worst ${per_b.min():+.0f}")
print('\n== 2. Latency (ms from decision to arrival; fill only at the price seen or better)')
for lat in (50,250,1000,3000):
    for X in (5000,8000): print(f'  lat {lat:4d} flow60>={X}: '+pooled(sig(X),lat))
print('\n== 3. Markout instead of settlement: (mid H seconds after entry - price paid), pooled, block t')
for X in (5000,8000):
    for H in (10,60,180):
        tot=[];nq=0
        for per in PER:
            f,m=feats(per,50); d=detail(f,m,sig(X)); e=d['e']; ok=(e+H<len(f['wi']))
            e2=np.clip(e+H,0,len(f['wi'])-1); ok&=(f['wi'][e2]==f['wi'][e])&np.isfinite(f['mid'][e2])&(d['q']>0)
            mo=np.where(d['s']>0,f['mid'][e2]*d['q']-d['cost'],d['cost']-f['mid'][e2]*d['q'])
            tot.append(np.bincount(d['bi'][ok],weights=mo[ok]/100,minlength=d['nb'])); nq+=d['q'][ok].sum()
        x=np.concatenate(tot); print(f'  flow60>={X} H={H:3d}s: contracts {nq:7.0f} markout {100*x.sum()/max(nq,1):+5.2f}c/ct (before fee ~0.5c rebated, ~1.6c full) t {tstat(x):+5.2f}')
print('\n== 4. Where it works (flow60>=5000, pooled)')
cuts={'mid 20-80':lambda f:(f['mid']>=20)&(f['mid']<=80),'mid outside 20-80':lambda f:(f['mid']<20)|(f['mid']>80),
 'first 5 min':lambda f:f['tte']>600,'middle 5 min':lambda f:(f['tte']<=600)&(f['tte']>300),'last 5 min':lambda f:f['tte']<=300,
 'price already moved >=3c with flow (60s)':lambda f:np.sign(f['flow60'])*np.nan_to_num(f['dmid60'])>=3,
 'price moved <3c with flow (60s)':lambda f:np.sign(f['flow60'])*np.nan_to_num(f['dmid60'])<3,
 'buying the favourite (flow toward >50)':lambda f:np.sign(f['flow60'])*(f['mid']-50)>0,
 'buying the underdog':lambda f:np.sign(f['flow60'])*(f['mid']-50)<=0}
for k,ex in cuts.items(): print(f'  {k:42s} '+pooled(sig(5000,ex)))
print('\n== 5. Controls')
print('  price move only, dmid60 follow >=4c, 15m   '+pooled(lambda f:_tte(f,20,1e9)*tight(f)*(1*(f['dmid60']>=4)-1*(f['dmid60']<=-4))))
print('  fade the flow (flow60>=5000)               '+pooled(lambda f:-1*sig(5000)(f)))
print('  spread any (no tight filter) flow60>=5000  '+pooled(lambda f:_tte(f,20,1e9)*(1*(f['flow60']>=5000)-1*(f['flow60']<=-5000))))
