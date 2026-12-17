# Do the earliest PM US takers depend on CME being open? (design data, description only)

Date: 2026-12-17. DESIGN2 (2026-11-28 03:00 to 2026-12-03 00:00 UTC), already free design data.
No sealed period opened, no orders, no rule proposed. Prompted by Ohio's CME/Databento report
(atlas-omega `a850cd3`), which I have not reproduced.

Method: `race_cme.py` is `2026-12-15-mm-speed/jumprace.py` with one change: hours are split by
whether CME Globex was open (closed: Friday 22:00 to Sunday 23:00 UTC and 22:00 to 23:00 UTC
daily). Trigger: Binance perp trade price 3 bp away from 50 ms earlier after 500 ms of quiet.
Public PM US prints with the move, contracts per event per 10 ms, by time from the trigger trade.

| ms from the Binance trigger | 15m, CME open (330 events) | 15m, CME closed (47) | 5m, open (191) | 5m, closed (33) |
|---|---|---|---|---|
| -500 to -200 | 0.41 | 0.07 | 1.71 | 3.48 |
| -200 to -100 | 0.95 | 0.85 | 3.01 | 1.43 |
| -100 to -50 | 3.99 | 0.24 | 7.75 | 1.96 |
| -50 to -20 | 2.16 | 0.21 | 9.41 | 0.03 |
| -20 to 0 | 1.20 | 0.21 | 1.79 | 1.45 |
| 0 to 20 | 1.33 | 3.96 | 8.28 | 0.26 |
| 20 to 40 | 10.80 | 18.40 | 22.03 | 5.54 |
| 40 to 65 | 26.37 | 44.24 | 61.22 | 88.77 |
| 65 to 95 | 8.03 | 20.34 | 37.27 | 35.84 |

- With CME open there is a group of takers trading with the move 20 to 100 ms BEFORE the
  Binance trade that crosses the threshold. With CME closed that group is absent.
- That group earned +4.8 to +5.9 cents a contract after the taker fee at 5 s (open hours,
  -100 to -50 ms), but on small volume: about $180 a day on 15m and $320 a day on 5m in total.
- With CME closed the burst still starts 20 to 40 ms after the Binance trade, earlier than a
  Binance message can reach New York (82 ms). CME is not the only early signal.

Limits: 10 closed hours (one weekend plus halt hours), 47 and 33 events; no significance test;
PM US clock may be up to about 18 ms off ours. This supports the claim that some takers key off
CME. It says nothing about whether we would profit arriving 6 ms after CME.
