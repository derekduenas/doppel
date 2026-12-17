"""How crowded are the rewarded markets? Public order books of the 400 markets with the largest reward per day. Sizes and best prices only."""
import json, time, urllib.request, urllib.error, datetime as dt, concurrent.futures as cf
B='https://api.elections.kalshi.com/trade-api/v2'
def g(u):
    for k in range(40):
        try: return json.load(urllib.request.urlopen(urllib.request.Request(B+u,headers={'User-Agent':'research-client'}),timeout=30))
        except urllib.error.HTTPError as e:
            if e.code in (400,404): return {}
            time.sleep(min(5,0.4+0.3*k))
        except Exception: time.sleep(1)
    return {}
def days(x):
    a=dt.datetime.fromisoformat(x['start_date'].replace('Z','+00:00')); b=dt.datetime.fromisoformat(x['end_date'].replace('Z','+00:00')); return max((b-a).total_seconds()/86400,1e-9)
R=json.load(open('lip-active.json'))
for x in R: x['rpd']=x['period_reward']/1e4/days(x)
R.sort(key=lambda x:-x['rpd']); R=R[:400]
def one(x):
    ob=(g(f"/markets/{x['market_ticker']}/orderbook").get('orderbook_fp') or {}); out={'t':x['market_ticker'],'s':x['series_ticker'],'rpd':x['rpd']}
    for side in ('yes','no'):
        lv=sorted([(float(p),float(q)) for p,q in (ob.get(side+'_dollars') or [])],reverse=True)   # best bid first
        if not lv: out[side]=None; continue
        best=lv[0][0]; sc=sum(q*0.5**round((best-p)*100) for p,q in lv if best-p<=0.0501)   # assumed score: size halved per cent behind the best bid
        out[side]={'best':best,'at_best':lv[0][1],'score':sc}
    return out
with cf.ThreadPoolExecutor(6) as ex: O=list(ex.map(one,R))
json.dump(O,open('crowd.json','w')); print('done',len(O))
