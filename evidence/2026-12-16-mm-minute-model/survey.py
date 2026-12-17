"""Depth survey allowed by evidence/prereg/2026-12-17-mm-minute-model-live.md: public book snapshots at minute marks,
sizes only. No outcomes are fetched and no rule is scored. Raw JSON lines to depth-raw.jsonl."""
import json, time, urllib.request, datetime as dt, zoneinfo, sys
B = 'https://api.elections.kalshi.com/trade-api/v2'; NY = zoneinfo.ZoneInfo('America/New_York'); COINS = ('ETH', 'SOL', 'XRP', 'DOGE', 'BNB', 'HYPE')
def tick(coin, close):
    l = dt.datetime.fromtimestamp(close, NY); return f"KX{coin}15M-{l.strftime('%y%b%d%H%M').upper()}-{l.strftime('%M')}"
def get(u):
    for k in range(3):
        try:
            with urllib.request.urlopen(urllib.request.Request(B + u, headers={'User-Agent': 'research-client'}), timeout=10) as r: return json.load(r)
        except Exception as e: err = str(e)[:60]; time.sleep(0.7)
    return {'error': err}
end = time.time() + float(sys.argv[1]) * 3600; out = open('depth-raw.jsonl', 'a')
while time.time() < end:
    now = time.time(); T = (int(now) // 60 + 1) * 60; time.sleep(max(0, T - now + 0.05)); close = (T // 900 + 1) * 900; left = close - T
    if not 180 <= left <= 840: continue
    for c in COINS:
        t = tick(c, close); j = get(f'/markets/{t}/orderbook'); out.write(json.dumps({'T': T, 'recv': time.time(), 'left': left, 'coin': c, 'ticker': t, 'book': j}) + '\n'); out.flush(); time.sleep(0.15)
