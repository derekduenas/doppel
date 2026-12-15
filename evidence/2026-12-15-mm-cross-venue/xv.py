import sys, math, pickle; sys.path.insert(0,'wt-fresh/mm')
import numpy as np
from pathlib import Path
from datetime import datetime, UTC
from mmx.data import Cache, window_bounds, settle_from_index
NS=10**9; S='/tmp/claude-0/s/731705863877/scratchpad/'
T0=int(datetime(2026,11,26,20,tzinfo=UTC).timestamp()); T1=int(datetime(2026,11,27,1,tzinfo=UTC).timestamp())
c=Cache(Path(S+'mmcache'))
K={k:[] for k in ('tw','ts','end','bid_px','bid_qty','ask_px','ask_qty','t_tw','t_ts','t_end','t_px','t_qty','t_buy')}
for h in ('20261126/20','20261126/21','20261126/22','20261126/23','20261127/00'):
    z=np.load(S+f'mmcache/kalshi_ws/{h}.npz')
    for k in K: K[k].append(z[k])
K={k:np.concatenate(v) for k,v in K.items()}
brti=c.brti_raw(T0-3600,T1+60)
STEP=50_000_000
W=[]
for slug in c.slugs(T0,T1):
    s,e=window_bounds(slug)
    if e-s!=900 or s<T0 or e>T1: continue
    w=c.window(slug); b=w.book
    m=K['end']==e
    if m.sum()<100: print('no kalshi for',slug); continue
    ktw=K['tw'][m]; o=np.argsort(ktw,kind='stable'); ktw=ktw[o]
    kb=K['bid_px'][m][o]; ka=K['ask_px'][m][o]; kbq=K['bid_qty'][m][o]; kaq=K['ask_qty'][m][o]
    g0=max(ktw[0],b.tw[0],(s+5)*NS); g1=min(ktw[-1],(e-1)*NS)
    grid=np.arange(g0,g1,STEP,dtype=np.int64)
    ki=np.searchsorted(ktw,grid,side='right')-1; pi=np.searchsorted(b.tw,grid,side='right')-1
    d=dict(slug=slug,s=s,e=e,grid=grid,y=settle_from_index(brti,s,e),
      kb=kb[ki,0].astype(float),ka=ka[ki,0].astype(float),kbq=kbq[ki,0].astype(float),kaq=kaq[ki,0].astype(float),
      pb=b.bid_px[pi,0].astype(float),pa=b.ask_px[pi,0].astype(float),pbq=b.bid_qty[pi,0].astype(float),paq=b.ask_qty[pi,0].astype(float),
      page=(grid-b.tw[pi])/1e6, popen=b.open_[pi], ktw=ktw,kbid=kb,kask=ka,kbidq=kbq,kaskq=kaq)
    d['ok']=(d['kb']>0)&(d['ka']>0)&(d['pb']>0)&(d['pa']>0)&d['popen']&(d['page']<1500)
    W.append(d)
pickle.dump(W,open(S+'xv-kdesign.pkl','wb'))
print('windows matched',len(W),'grid points',sum(len(d['grid']) for d in W),'valid share',np.mean(np.concatenate([d['ok'] for d in W])).round(3))
cat=lambda k:np.concatenate([d[k][d['ok']] for d in W])
kb,ka,pb,pa=cat('kb'),cat('ka'),cat('pb'),cat('pa'); km=(kb+ka)/2; pm=(pb+pa)/2
P=lambda x,q=(1,10,25,50,75,90,99):np.round(np.percentile(x,q),2)
print('Kalshi spread c pcts',P(ka-kb),'| PM spread',P(pa-pb))
print('Kalshi mid - PM mid: mean %.3f sd %.3f pcts'%( (km-pm).mean(),(km-pm).std()),P(km-pm))
mid=(pm>15)&(pm<85); print('  mid 15-85 only: mean %.3f sd %.3f'%((km-pm)[mid].mean(),(km-pm)[mid].std()),P((km-pm)[mid]))
print('Kalshi top size pcts bid',P(cat('kbq')),'ask',P(cat('kaq')),'| PM bid',P(cat('pbq')),'ask',P(cat('paq')))
print('Kalshi price on whole cents share', np.mean(np.abs(kb-np.round(kb))<1e-6).round(3))
# lead-lag: 100 ms changes
print('\nlead-lag: corr of Kalshi mid change (100 ms) with PM mid change shifted by lag (positive = PM later)')
res={}
for L in range(-10,11):
    num=den1=den2=0.0
    for d in W:
        km_=(d['kb']+d['ka'])/2; pm_=(d['pb']+d['pa'])/2; ok=d['ok']
        dk=km_[2:]-km_[:-2]; dp=pm_[2:]-pm_[:-2]; o2=ok[2:]&ok[:-2]   # 100 ms changes on 50 ms grid
        n=len(dk); sh=2*L
        if sh>=0: a=dk[:n-sh]; b_=dp[sh:]; oo=o2[:n-sh]&o2[sh:]
        else: a=dk[-sh:]; b_=dp[:n+sh]; oo=o2[-sh:]&o2[:n+sh]
        num+=(a[oo]*b_[oo]).sum(); den1+=(a[oo]**2).sum(); den2+=(b_[oo]**2).sum()
    res[L]=num/math.sqrt(den1*den2)
print('  '+'  '.join(f'{L*100:+d}ms {v:+.3f}' for L,v in res.items()))
# crossed books
fee=lambda p,th: th*p*(100-p)/100.0   # cents per contract at price p cents
e1=kb-pa; e2=pb-ka   # buy PM yes + sell Kalshi yes ; buy Kalshi yes + sell PM yes
for name,e,pp,kp in (('buy PM / sell Kalshi',e1,pa,kb),('buy Kalshi / sell PM',e2,pb,ka)):
    fk=fee(kp,0.07); fpf=fee(pp,0.0695); fpr=0.3*fpf
    print(f'\n{name}: gross gap c pcts',P(e,(50,90,99,99.9)),'| share of time gap>0 %.4f, >=1c %.4f, >=2c %.4f'%((e>0).mean(),(e>=1).mean(),(e>=2).mean()))
    print('   net of both fees >0: PM rebated %.5f  PM full %.5f | net>=1c: rebated %.5f full %.5f'%((e-fk-fpr>0).mean(),(e-fk-fpf>0).mean(),(e-fk-fpr>=1).mean(),(e-fk-fpf>=1).mean()))
