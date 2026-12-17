"""Public list of Kalshi incentive programs (rewards for resting orders or volume). Metadata only."""
import json, time, urllib.request, urllib.error, collections, re
B='https://api.elections.kalshi.com/trade-api/v2'
def g(u):
    for k in range(12):
        try: return json.load(urllib.request.urlopen(urllib.request.Request(B+u,headers={'User-Agent':'research-client'}),timeout=30))
        except urllib.error.HTTPError as e:
            if e.code==429: time.sleep(0.5+0.3*k); continue
            return {'err':e.code,'body':e.read()[:200].decode('utf8','replace')}
rows=[];cur=''
for _ in range(200):
    r=g('/incentive_programs?status=active&limit=1000'+(f'&cursor={cur}' if cur else ''))
    if 'err' in r: print(r); break
    rows+=r.get('incentive_programs',[]); cur=r.get('next_cursor') or r.get('cursor') or ''
    if not cur: break
json.dump(rows,open('lip-active.json','w'))
print('programs',len(rows)); 
if rows: print('fields',sorted(rows[0].keys())); print('sample',json.dumps(rows[0])[:600])
