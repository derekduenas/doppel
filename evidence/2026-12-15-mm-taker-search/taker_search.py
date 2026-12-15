"""Run the taker catalog on a period; write one JSON line per (strategy, window type)."""
import sys, json, pickle; sys.path.insert(0,'mm')
import numpy as np
from pathlib import Path
from datetime import datetime, UTC
from mmx.data import Cache
from mmx.sentinel import LeadFeed
from mmx.takers import build, catalog, score, coherence
S='/tmp/claude-0/s/731705863877/scratchpad/'
PER={'design2':((2026,11,28,3),(2026,12,3,0),['tracks-design2-received.pkl'],True),
     'devspent':((2026,11,25,22),(2026,11,26,20),['tracks-dev-received.pkl','tracks-spent-received.pkl'],False)}
per=sys.argv[1]; a,b,trs,has_lead=PER[per]
T0=int(datetime(*a,tzinfo=UTC).timestamp()); T1=int(datetime(*b,tzinfo=UTC).timestamp())
fp=Path(S+f'takerfeat-{per}.pkl')
if fp.exists(): f,m=pickle.load(open(fp,'rb'))
else:
    c=Cache(Path(S+'mmcache')); tr={}
    for t in trs: tr.update(pickle.load(open(S+t,'rb')))
    lead=None
    if has_lead:
        d=c.lead('lead_binance_perp_trades',T0-120,T1+120); lead=LeadFeed(d['tw'],d['px'])
    f,m=build(c,tr,lead,T0,T1); pickle.dump((f,m),open(fp,'wb'))
print(per,'rows',len(f['t']),'windows',len(m['slug']),'blocks',len(m['all_blocks']),flush=True)
out=open(S+f'taker-{per}.jsonl','w')
for fam,params,fn,pol in catalog():
    if fam.startswith('lead') and not has_lead: continue
    side=np.nan_to_num(np.asarray(fn(f),dtype=float)).astype(int)
    for dn,dv in (('5m',300),('15m',900)):
        r=score(f,m,np.where(f['dur']==dv,side,0),**pol)
        out.write(json.dumps(dict(fam=fam,params=params,dur=dn,**{k:(round(v,2) if isinstance(v,float) else v) for k,v in r.items() if not k.startswith('per_')}))+'\n')
for th in (0,1,2,3):
    r=coherence(f,m,th); out.write(json.dumps(dict(fam='coherence',params={'theta':th},dur='pair',**{k:(round(v,2) if isinstance(v,float) else v) for k,v in r.items() if not k.startswith('per_')}))+'\n')
out.close(); print('done')
