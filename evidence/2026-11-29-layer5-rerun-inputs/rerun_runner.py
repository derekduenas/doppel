"""Layer 5 rerun scheduler (prereg evidence/prereg/2026-11-29-layer5-exam-rerun.md). Runs on Apex as root."""

import hashlib
import json
import subprocess
import threading
import time
from pathlib import Path

CODE = Path("/var/tmp/doppel-rerun-code")
SEAL = Path("/var/backups/doppel-sealed-rerun-20261127")
OUT = Path("/var/tmp/doppel-rerun")
PARAMS = CODE / "evidence/2026-11-27-answerkey-inputs/exam-params.json"
SEEDS = (549472, 555836, 563344)
FROM, SPLIT, TO = "2026-11-27T06:00:00Z", "2026-11-27T09:00:00Z", "2026-11-27T12:00:00Z"
SLOTS = 3
STATUS = OUT / "status.jsonl"
lock = threading.Lock()


def log(**kw):
    with lock, STATUS.open("a") as f:
        f.write(json.dumps({"t": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), **kw}) + "\n")


def card(seed, subj):
    hits = list((OUT / f"{seed}-{subj}" / "out").glob("scorecard.json"))
    return json.loads(hits[0].read_text()) if hits else None


def params_for(seed, subj):
    if subj != "e":
        return PARAMS
    a = card(seed, "a")
    lo, split, _ = a["range"]
    p = json.loads(PARAMS.read_text())
    p["e"]["rate_per_s"] = max(a["strategies"]["a"]["train_visible_maker_orders"], 1) / (split - lo)
    path = OUT / f"{seed}-e" / "params-e.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(p))
    log(seed=seed, subj="e", rate_per_s=p["e"]["rate_per_s"])
    return path


def run(seed, subj, attempt):
    d = OUT / f"{seed}-{subj}"
    d.mkdir(parents=True, exist_ok=True)
    out = d / "out"
    if out.exists():
        subprocess.run(["mv", str(out), str(d / f"out.failed-{attempt - 1}")], check=True)
    subprocess.run(["chown", "-R", "doppel:doppel", str(d)], check=True)
    p = params_for(seed, subj)
    cmd = (f"/opt/doppel/.venv/bin/python -m doppel.lab.answerkey --data {SEAL}/tape --tokens {SEAL}/tokens.jsonl "
           f"--stream clob_btc_5m --from {FROM} --split {SPLIT} --to {TO} --strategies {subj} --seed {seed} "
           f"--policy-params {p} --slice-s 600 --out {out} > {d}/run-{attempt}.log 2>&1")
    unit = f"doppel-rerun-{seed}-{subj}-{attempt}"
    log(seed=seed, subj=subj, attempt=attempt, event="start", unit=unit)
    r = subprocess.run(["systemd-run", f"--unit={unit}", "--wait", "--collect", "-p", "User=doppel",
                        "-p", "Nice=10", "-p", "MemoryHigh=1800M", "-p", "MemoryMax=2000M", "-p", "MemorySwapMax=0",
                        "-p", f"WorkingDirectory={CODE}", "-E", f"PYTHONPATH={CODE}/src", "/bin/sh", "-c", cmd],
                       capture_output=True, text=True)
    ok = r.returncode == 0 and card(seed, subj) is not None
    log(seed=seed, subj=subj, attempt=attempt, event="end", rc=r.returncode, ok=ok, detail=r.stderr[-300:])
    return ok


def worker(queue):
    while True:
        with lock:
            job = next((j for j in queue if j["state"] == "todo" and
                        (j["subj"] != "e" or card(j["seed"], "a") is not None)), None)
            if job is None:
                if all(j["state"] != "todo" for j in queue):
                    return
            else:
                job["state"] = "running"
        if job is None:
            time.sleep(30)
            continue
        ok = run(job["seed"], job["subj"], 1) or run(job["seed"], job["subj"], 2)
        job["state"] = "done" if ok else "failed"


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    assert hashlib.sha256(PARAMS.read_bytes()).hexdigest().startswith("e6a7faf1")
    subprocess.run(["sha256sum", "-c", "--quiet", "SHA256SUMS"], cwd=SEAL, check=True)
    queue = [{"seed": s, "subj": x, "state": "todo"} for x in "abcdfe" for s in SEEDS]
    log(event="begin", jobs=len(queue))
    threads = [threading.Thread(target=worker, args=(queue,)) for _ in range(SLOTS)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    log(event="finished", done=sum(j["state"] == "done" for j in queue),
        failed=[f"{j['seed']}-{j['subj']}" for j in queue if j["state"] != "done"])


if __name__ == "__main__":
    main()
