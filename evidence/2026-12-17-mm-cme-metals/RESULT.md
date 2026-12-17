# Kalshi 15-minute gold market: discovery (in progress)

See `../prereg/2026-12-17-mm-cme-metals-split.md` and amendment 1. Files: `mcfg.py` (sets, market
hours), `mpanel.py`, `mlaw.py`, `mlib.py`, `mrules.py` (the minute-model study's code with point-price
settlement: 5 s mean of the Binance XAUUSDT perp at the window marks, volatility to the close,
market hours, gold as the companion series), `mlaw-fit.txt`, `mexplore1.txt`, `mexplore2.txt`.
DISCOVERY only so far; nothing here is a finding.
