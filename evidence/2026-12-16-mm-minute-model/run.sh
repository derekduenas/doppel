#!/bin/sh
# Download and build for a test step of amendment 1. Run only after the amendment is pushed.
#   RULE_FROZEN=yes sh run.sh "2026-05 2026-06 2026-07 2026-08"      (months of ARCHIVE-B)
# Steps: spot (Binance archive, one process per symbol), Kalshi historical lists and candles (three coins at a time),
# then one law per month and one panel per month. test.py is run separately, once.
PY=${PY:-/home/user/doppel/.venv/bin/python}; MONTHS="$1"; LOG=${MINUTE:-/tmp/claude-0/s/731705863877/scratchpad/minute}
[ "$RULE_FROZEN" = yes ] || { echo "RULE_FROZEN is not set"; exit 1; }
for s in ETHUSDT BTCUSDT SOLUSDT XRPUSDT DOGEUSDT BNBUSDT; do (for m in $MONTHS; do $PY fetchmin.py spot $s L$m; $PY fetchmin.py spot $s A$m; done > $LOG/spot-$s.log 2>&1) & done
(for m in $MONTHS; do $PY fetchmin.py perp HYPEUSDT L$m; $PY fetchmin.py perp HYPEUSDT A$m; done > $LOG/spot-HYPEUSDT.log 2>&1) &
for grp in "ETH SOL" "XRP DOGE" "BNB HYPE"; do (for c in $grp; do $PY fetchmin.py hist $c; for m in $MONTHS; do $PY fetchmin.py kalshi $c A$m; done; done > "$LOG/karch-$(echo $grp | tr ' ' '-').log" 2>&1) & done
wait
for m in $MONTHS; do $PY law.py fit L$m > $LOG/law-L$m.txt 2>&1; $PY panel.py A$m > $LOG/panel-A$m.txt 2>&1; done
echo built $MONTHS
