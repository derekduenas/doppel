"""Build the answer-key token map for one 5-minute BTC exam range from the public Gamma market-by-slug endpoint.

Same format and checks as evidence/2026-11-27-answerkey-inputs (tokens.jsonl + gamma-provenance.json).
Usage: python build_tokens.py FROM_EPOCH TO_EPOCH OUT_DIR
"""

import hashlib
import json
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

URL = "https://gamma-api.polymarket.com/markets/slug/{slug}"


def iso(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def main(t0, t1, out):
    out.mkdir(parents=True, exist_ok=False)
    rows, prov = [], []
    start = datetime.now(timezone.utc).isoformat()
    for s in range(t0, t1, 300):
        slug = f"btc-updown-5m-{s}"
        req = urllib.request.Request(URL.format(slug=slug), headers={"User-Agent": "doppel-lab"})
        body = urllib.request.urlopen(req, timeout=30).read()
        m = json.loads(body)
        outcomes, tokens, prices = (json.loads(m[k]) for k in ("outcomes", "clobTokenIds", "outcomePrices"))
        ok = (m["slug"] == slug and m.get("closed") and m.get("umaResolutionStatus") == "resolved"
              and outcomes == ["Up", "Down"] and len(set(tokens)) == 2 and sorted(prices) == ["0", "1"]
              and m.get("eventStartTime") == iso(s) and m.get("endDate") == iso(s + 300))
        if not ok:
            raise SystemExit(f"{slug}: response fails the resolution checks")
        for idx in (0, 1):
            rows.append({"condition": m["conditionId"], "end": iso(s + 300), "idx": idx, "payout": int(prices[idx]),
                         "slug": slug, "status": "resolved", "token": tokens[idx]})
        prov.append({"closed_time": m.get("closedTime"), "event_start_time": m["eventStartTime"],
                     "market_id": m["id"], "sha256_response": hashlib.sha256(body).hexdigest(), "slug": slug})
        time.sleep(0.3)
    raw = "".join(json.dumps(r, sort_keys=True, separators=(",", ":")) + "\n" for r in rows).encode()
    (out / "tokens.jsonl").write_bytes(raw)
    doc = {"from_epoch": t0, "through_epoch_exclusive": t1, "markets": prov, "verified_markets": len(prov),
           "resolution_policy": "Closed market with UMA status resolved. Up and Down have complementary binary "
                                "outcome prices.",
           "retrieved_start_utc": start, "retrieved_end_utc": datetime.now(timezone.utc).isoformat(),
           "scope": "Answer-key laboratory only", "source_url_template": URL, "stream": "clob_btc_5m",
           "token_map_file": "tokens.jsonl", "tokens_sha256": hashlib.sha256(raw).hexdigest()}
    (out / "gamma-provenance.json").write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n")
    print(doc["tokens_sha256"], len(rows))


if __name__ == "__main__":
    main(int(sys.argv[1]), int(sys.argv[2]), Path(sys.argv[3]))
