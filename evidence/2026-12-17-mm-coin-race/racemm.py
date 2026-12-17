"""Replay of a repricing maker on the Coin Race trade tape. Paper only; nothing here places or simulates a real order.

Fair value each second: the market's own mid at the last one-minute close, moved by the change in the spot-only joint law
since that close (in logit). Its spot input is 1 to 2 s old. Quotes: bid = fair - h rounded down to a cent, ask = fair + h
rounded up, Q contracts a side, every market of every event while 180 <= time left <= 780 s. No maker fee.

Fills:
  tape   every real taker trade that paid a worse price than our quote at that second would have met our quote first:
         we fill min(trade size, Q) at our price. Trades at exactly our price are not counted (queue unknown).
  sniper a taker with spot 1 s fresher than ours takes Q whenever our quote is beyond its fair value by more than the fee
         plus x. This is the cost of being slow, charged at a full second of lag.
What the replay cannot know: takers who would have hit our quote but found no real quote worth hitting, other makers'
reaction to us, and queue position at a shared price. Usage: racemm.py SET"""
import sys, numpy as np
from racelib import lg, clus, fee, OUT, COINS
sg = lambda z: 1 / (1 + np.exp(-z))

def setup(name):
    R = np.load(f'{OUT}/race-{name}.npz'); S = np.load(f'{OUT}/racesec-{name}.npz'); T = np.load(f'{OUT}/tape-{name}.npz'); P = S['P'].astype('f4'); E, NG, _ = P.shape; g = np.arange(NG)
    jg = np.maximum((59 + g) // 60 - 1, 0); mid = ((R['bid'] + R['ask']) / 2)[:, :, :14]; midc = np.transpose(mid[:, :, jg], (0, 2, 1)); Pc = P[:, 60 * jg, :]
    fair = sg(lg(midc) + lg(P) - lg(Pc)); Pn = np.concatenate([P[:, 1:], P[:, -1:]], 1); fresh = sg(lg(midc) + lg(Pn) - lg(Pc))
    tau = 840 - g; live = S['ok'][:, :, None] & np.isfinite(fair) & (tau[None, :, None] >= 180) & (tau[None, :, None] <= 780) & (g[None, :, None] >= 1) & np.isfinite(R['y']).all(1)[:, None, None]
    return R, T, fair, fresh, live

def run(name, h=0.02, Q=100, x=0.005, verbose=True):
    R, T, fair, fresh, live = setup(name); y = R['y']; E = len(y)
    bid = np.floor((fair - h) * 100 + 1e-6) / 100; ask = np.ceil((fair + h) * 100 - 1e-6) / 100; okb = live & (bid >= 0.01); oka = live & (ask <= 0.99)
    # tape fills
    gi = np.floor(T['t']).astype(np.int64) - (R['close'][T['ev']] - 840); k = (gi >= 0) & (gi < fair.shape[1]); ev, co, gi, p, n, sd = T['ev'][k], T['coin'][k], gi[k], T['price'][k], T['n'][k], T['side'][k]
    a_ = ask[ev, gi, co]; b_ = bid[ev, gi, co]; fs = (sd > 0) & oka[ev, gi, co] & (a_ < p - 1e-9); fb = (sd < 0) & okb[ev, gi, co] & (b_ > p + 1e-9); yy = y[ev, co]
    usd_t = np.r_[(a_[fs] - yy[fs]) * np.minimum(n[fs], Q), (yy[fb] - b_[fb]) * np.minimum(n[fb], Q)]; ev_t = np.r_[ev[fs], ev[fb]]; ct_t = np.r_[np.minimum(n[fs], Q), np.minimum(n[fb], Q)]
    # sniper fills
    fa = fee(ask) / 100; fbid = fee(bid) / 100; hs = oka & (fresh - ask > fa + x); hb = okb & (bid - fresh > fbid + x); Y = np.broadcast_to(y[:, None, :], fair.shape)
    usd_s = np.r_[(ask[hs] - Y[hs]) * Q, (Y[hb] - bid[hb]) * Q]; ev_s = np.r_[np.nonzero(hs)[0], np.nonzero(hb)[0]]
    day = (R['close'] // 86400); nd = len(np.unique(day)); pe_t = np.bincount(ev_t, usd_t, E); pe_s = np.bincount(ev_s, usd_s, E); pe = pe_t + pe_s
    def tt(v): m = v.mean(); se = v.std(ddof=1) / np.sqrt(len(v)); return m, m / se
    out = dict(h=h, Q=Q, tape_fills=int(len(usd_t)), tape_contracts=float(ct_t.sum()), tape_c=float(usd_t.sum() / max(ct_t.sum(), 1) * 100), tape_usd_day=float(usd_t.sum() / nd), snipes=int(len(usd_s)), snipe_usd_day=float(usd_s.sum() / nd),
               total_usd_day=float(pe.sum() / nd), t_event=float(tt(pe)[1]), t_event_tape_only=float(tt(pe_t)[1]), days=nd)
    dd = np.bincount(np.unique(day, return_inverse=True)[1], pe); out.update(day_sd=float(dd.std()), pos_days=float((dd > 0).mean()), worst_day=float(dd.min()), worst_event=float(pe.min()))
    if verbose:
        print(f"h {h * 100:.0f} c, Q {Q}: tape fills {out['tape_fills']:,} ({out['tape_contracts'] / nd:,.0f} contracts a day) at {out['tape_c']:+.2f} c -> ${out['tape_usd_day']:,.0f} a day (event t {out['t_event_tape_only']:+.1f}); "
              f"snipes {out['snipes']:,} -> ${out['snipe_usd_day']:,.0f} a day; total ${out['total_usd_day']:,.0f} a day, event t {out['t_event']:+.2f}; days positive {out['pos_days'] * 100:.0f}%, day sd ${out['day_sd']:,.0f}, worst day ${out['worst_day']:,.0f}, worst event ${out['worst_event']:,.0f}")
    return out, pe

def tapestats(name):
    R = np.load(f'{OUT}/race-{name}.npz'); T = np.load(f'{OUT}/tape-{name}.npz'); y = R['y'][T['ev'], T['coin']]; ok = np.isfinite(y); nd = len(np.unique(R['close'] // 86400))
    pt = np.where(T['side'] > 0, T['price'], 1 - T['price']); win = np.where(T['side'] > 0, y, 1 - y); gross = (win - pt) * T['n']; f_ = fee(pt) / 100 * T['n']; tau = R['close'][T['ev']] - T['t']
    print(f"tape {name}: {ok.sum():,} trades, {T['n'][ok].sum() / nd:,.0f} contracts a day over {nd} days; median trade {np.median(T['n']):.0f} contracts")
    print(f"  takers: gross {gross[ok].sum() / T['n'][ok].sum() * 100:+.2f} c per contract (${gross[ok].sum() / nd:,.0f} a day), fees ${f_[ok].sum() / nd:,.0f} a day, net ${(gross - f_)[ok].sum() / nd:,.0f} a day;  makers as a group: ${-gross[ok].sum() / nd:,.0f} a day")
    for a_, b_ in ((840, 900), (540, 840), (180, 540), (60, 180), (0, 60), (-1e9, 0)):
        k = ok & (tau > a_) & (tau <= b_); m, t, _ = clus((gross / T['n'])[k] * 100, T['ev'][k]); w = gross[k].sum() / max(T['n'][k].sum(), 1) * 100
        print(f"    time left {a_:>5.0f}-{b_:<4.0f}: trades {k.sum():>7,}, contracts a day {T['n'][k].sum() / nd:>9,.0f}, taker gross per trade {m:+.2f} c (t {t:+.1f}), per contract {w:+.2f} c")
    for lo, hi in ((0, 10), (10, 100), (100, 1000), (1000, 1e9)):
        k = ok & (T['n'] > lo) & (T['n'] <= hi); print(f"    trade size {lo:>5.0f}-{hi:<6.0f}: trades {k.sum():>7,}, contracts a day {T['n'][k].sum() / nd:>9,.0f}, taker gross per contract {gross[k].sum() / max(T['n'][k].sum(), 1) * 100:+.2f} c")

if __name__ == '__main__':
    tapestats(sys.argv[1])
    for h in (0.01, 0.02, 0.03): run(sys.argv[1], h)
