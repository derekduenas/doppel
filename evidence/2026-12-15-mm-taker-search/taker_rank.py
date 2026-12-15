import json, numpy as np, math, collections, sys
D=[json.loads(l) for l in open('taker-design2.jsonl')]; V={(r['fam'],json.dumps(r['params']),r['dur']):r for r in map(json.loads,open('taker-devspent.jsonl'))}
D=[r for r in D if r.get('fills',r.get('orders',0))>=30 or r['fam']=='coherence']
tb=np.array([r['t_base'] for r in D]); tr=np.array([r['t_reb'] for r in D])
print(f"{len(D)} strategy x window-type cells with >=30 fills on DESIGN2 (232 blocks)")
print(f"t_reb: share>0 {(tr>0).mean():.2f} median {np.median(tr):+.2f} p90 {np.percentile(tr,90):+.2f} max {tr.max():+.2f} min {tr.min():+.2f} | t_base: share>0 {(tb>0).mean():.2f} median {np.median(tb):+.2f} max {tb.max():+.2f}")
print(f"noise benchmark: largest t expected from {len(D)} independent zero-edge tries ~ {math.sqrt(2*math.log(len(D))):.2f}")
def line(r):
    v=V.get((r['fam'],json.dumps(r['params']),r['dur']))
    vs=f"| DEV+SPENT fills {v['fills']:5d} reb {v.get('usd_reb',0):+8.0f} t {v['t_reb']:+5.2f} base t {v['t_base']:+5.2f}" if v and v.get('fills',0)>0 else "| DEV+SPENT n/a"
    return f"{r['fam']:11s} {r['dur']:4s} {json.dumps(r['params']):58s} fills {r.get('fills',r['orders']):5d} ct {r['contracts']:9.0f} gross {r.get('gross_cpc',0):+5.2f}c | reb ${r['usd_reb']:+8.0f} t {r['t_reb']:+5.2f} | base ${r['usd_base']:+8.0f} t {r['t_base']:+5.2f} {vs}"
print('\nTOP 25 by t at the rebated fee'); [print(line(r)) for r in sorted(D,key=lambda r:-r['t_reb'])[:25]]
print('\nTOP 12 by t at the full fee'); [print(line(r)) for r in sorted(D,key=lambda r:-r['t_base'])[:12]]
print('\nby family: cells, share t_reb>0, best t_reb, best t_base')
fam=collections.defaultdict(list)
for r in D: fam[r['fam']].append(r)
for k,v in fam.items(): print(f"  {k:11s} {len(v):4d} {np.mean([r['t_reb']>0 for r in v]):5.2f} {max(r['t_reb'] for r in v):+6.2f} {max(r['t_base'] for r in v):+6.2f}")
print('\ncoherence:'); [print(' ',r) for r in D if r['fam']=='coherence']
# replication: among design top-decile by t_reb, how do they do on DEV+SPENT
top=sorted(D,key=lambda r:-r['t_reb'])[:max(len(D)//10,1)]
vv=[V[(r['fam'],json.dumps(r['params']),r['dur'])]['t_reb'] for r in top if (r['fam'],json.dumps(r['params']),r['dur']) in V and V[(r['fam'],json.dumps(r['params']),r['dur'])].get('fills',0)>=10]
print(f"\nreplication: top-decile cells on DESIGN2 ({len(top)}), {len(vv)} testable on DEV+SPENT: share positive there {np.mean(np.array(vv)>0):.2f}, mean t {np.mean(vv):+.2f}")
allv=[(r['t_reb'],V[(r['fam'],json.dumps(r['params']),r['dur'])]['t_reb']) for r in D if (r['fam'],json.dumps(r['params']),r['dur']) in V and V[(r['fam'],json.dumps(r['params']),r['dur'])].get('fills',0)>=10]
a=np.array(allv); print(f"rank correlation of t (DESIGN2 vs DEV+SPENT) over {len(a)} cells: {np.corrcoef(np.argsort(np.argsort(a[:,0])),np.argsort(np.argsort(a[:,1])))[0,1]:+.2f}")
