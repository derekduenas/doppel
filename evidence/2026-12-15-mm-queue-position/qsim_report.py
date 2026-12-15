import json, sys, math, glob
import numpy as np
def tstat(x): return x.mean()/(x.std(ddof=1)/math.sqrt(len(x))) if x.std()>0 else 0.0
runs=[json.load(open(f)) for f in sorted(glob.glob('/tmp/claude-0/s/731705863877/scratchpad/qsim/*.json'))]
runs.sort(key=lambda r:(r['size'],r['lat'],-r['frac']))
for dn,dur in (('15m',900),('5m',300)):
    print(f'\n=== {dn} windows: maker resting {{size}} contracts at the best bid and best ask, re-joining after every fill or price change')
    for r in runs:
        rows=[x for x in r['rows'] if x[1]==dur]; days=r['nblocks']*900/86400
        blocks=sorted({x[2] for x in r['rows']}); bi={b:i for i,b in enumerate(blocks)}
        per={h:np.zeros(len(blocks)) for h in (0,1,2)}; src={}
        for slug,d,blk,n_orders,fills in rows:
            for s,q,m5,m30,st in fills:
                for h,v in enumerate((m5,m30,st)):
                    if v==v: per[h][bi[blk]]+=q*v/100
                a=src.setdefault(s,[0.0,0.0,0.0,0.0]); a[0]+=q
                for h,v in enumerate((m5,m30,st)):
                    if v==v: a[1+h]+=q*v/100
        Q=sum(a[0] for a in src.values())
        line=f"  place {100*r['frac']:3.0f}% back, latency {r['lat']:3.0f} ms, size {r['size']:3.0f}: {Q/days:9,.0f} contracts/day | 5 s ${per[0].sum()/days:+9,.0f}/day ({100*per[0].sum()/Q:+.2f}c, t {tstat(per[0]):+5.1f}) | 30 s ${per[1].sum()/days:+9,.0f}/day ({100*per[1].sum()/Q:+.2f}c) | settle ${per[2].sum()/days:+9,.0f}/day ({100*per[2].sum()/Q:+.2f}c, t {tstat(per[2]):+5.1f})"
        print(line)
        print('      '+' | '.join(f"{name}: {100*src.get(k,[0])[0]/Q:4.1f}% of fills, 5 s {100*src[k][1]/src[k][0]:+.2f}c, settle {100*src[k][3]/src[k][0]:+.2f}c" for k,name in (('print_at','queue fill at our price'),('print_through','trade went through our price'),('cross','book moved through us')) if k in src))
