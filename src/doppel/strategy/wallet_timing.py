"""Score independently witnessed real-wallet execution intervals on a sealed forward panel."""

from collections import defaultdict
import hashlib
from statistics import median

import orjson

from ..lab.decision_book import MAX_PRINT_DELAY_NS
from ..lab.layer5b import MIN_EVENTS, MIN_MARKETS, MIN_PRECISION, MIN_RECALL, TOLERANCE_NS


def score_wallet_timing(receipt: dict, windows, *, genome_id, subject_id, plan_sha256, replay_sha256, input_sha256):
    def digest(value):
        return isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)

    if (receipt.get("schema") != "doppel.wallet-timing/v1" or receipt.get("genome_id") != genome_id
            or receipt.get("subject_id") != subject_id or receipt.get("replay_sha256") != replay_sha256
            or receipt.get("input_sha256") != input_sha256 or receipt.get("plan_sha256") != plan_sha256
            or not digest(receipt.get("execution_source_sha256"))
            or receipt.get("forecast_sha256") != hashlib.sha256(orjson.dumps(
                receipt.get("forecasts"), option=orjson.OPT_SORT_KEYS)).hexdigest()):
        raise ValueError("wallet timing evidence is unbound")
    panel = {(row["start"] * 10**9, row["end"] * 10**9): row["slug"] for row in windows if row["eligible"]}
    first = min(a for a, _ in panel)
    if type(receipt.get("fit_end_ns")) is not int or not 0 < receipt["fit_end_ns"] < first:
        raise ValueError("timing fit overlaps the held-out panel")
    preds, executions = defaultdict(list), defaultdict(list)
    counts = {}
    for name, groups in (("forecasts", preds), ("executions", executions)):
        events = receipt.get(name)
        if not isinstance(events, list) or not events:
            raise ValueError("unmeasured wallet execution or forecast stream")
        counts[name] = len(events)
        seen = set()
        for row in events:
            a, b = row["window_ns"]
            market, side = row["market_id"], row["side"]
            if (type(a) is not int or type(b) is not int or (a, b) not in panel or not isinstance(market, str)
                    or market != panel[(a, b)] or not market or side not in ("BUY_UP", "BUY_DOWN")):
                raise ValueError("wallet timing event outside held-out market")
            if name == "forecasts":
                lo = hi = row["ts_ns"]
                witness = row["latest_input_receipt_ns"]
                if type(lo) is not int or type(witness) is not int or not 0 < witness < lo:
                    raise ValueError("forecast lacks strictly prior public evidence")
            else:
                lo, hi = row.get("earliest_ns"), row.get("latest_ns")
                received = row.get("print_receipt_ns")
                if (type(lo) is not int or type(hi) is not int or type(received) is not int
                        or not lo <= hi <= received or received - lo > MAX_PRINT_DELAY_NS or row.get("clock") != "validated_venue_execution"
                        or not digest(row.get("execution_id"))):
                    raise ValueError("UNMEASURED wallet execution clock")
            key = (a, b, market, side)
            identity = (key, lo) if name == "forecasts" else row["execution_id"]
            if identity in seen or not a <= lo <= hi < b:
                raise ValueError("duplicate or out-of-window wallet event")
            seen.add(identity)
            groups[key].append((lo, hi))
    errors = []
    for key, truth in executions.items():
        predictions = iter(sorted(preds[key]))
        t = next(predictions, None)
        for lo, hi in sorted(truth):
            while t is not None and t[0] < hi - TOLERANCE_NS:
                t = next(predictions, None)
            if t is not None and t[0] <= lo + TOLERANCE_NS:
                errors.append(max(abs(t[0] - lo), abs(t[0] - hi)))
                t = next(predictions, None)
    n, m = counts["executions"], len(errors)
    markets = len({key[2] for key in executions})
    precision, recall = m / counts["forecasts"], m / n
    passed = n >= MIN_EVENTS and markets >= MIN_MARKETS and precision >= MIN_PRECISION and recall >= MIN_RECALL
    return {"status": "MEASURED_PASS" if passed else "MEASURED_FAIL", "matched": m, "truth": n,
            "truth_markets": markets, "predicted": counts["forecasts"], "precision": precision, "recall": recall,
            "median_absolute_error_upper_ns": median(errors) if errors else None}
