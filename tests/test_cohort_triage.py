import importlib.util
import json
from pathlib import Path

spec = importlib.util.spec_from_file_location("cohort_triage", Path(__file__).parents[1] / "ops" / "cohort_triage.py")
tri = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tri)


def _s(t10, t60, rank=500, taker=0.25):
    return {"rank": rank, "usd": 1.0, "n_windows": 60, "taker_share": taker,
            "markout": {"10s": {"sniper": {"t": t10, "mean_w_c": 0.5}}, "60s": {"sniper": {"t": t60, "mean_w_c": 0.4}}}}


def test_rank_rule_floor_ties_and_exclusions():
    v1 = {"candidates": ["0xa", "0xb", "0xc", "0xn"]}
    v2 = {"sniper": ["0xb", "0xd", "0xe"], "donor": ["0xz"]}
    stats = {"wallets": {"0xa": _s(2.0, None), "0xb": _s(2.0, 1.5), "0xc": _s(1.0, 9.0), "0xd": _s(3.0, 0.1),
                         "0xe": _s(None, 4.0), "0xz": _s(9.0, 9.0)}}
    rows = tri.rank(v1, v2, stats, {"0xb": "reconciled"})
    assert [r["wallet"] for r in rows] == ["0xd", "0xb", "0xa"]  # floor is strict, undefined t60 last, donor out
    assert rows[1]["slices"] == "v1+v2-sniper" and rows[1]["absorption"] == "reconciled"
    assert rows[0]["absorption"] == "not absorbed" and rows[0]["maker_share"] == 0.75


def test_main_writes_outputs(tmp_path):
    for n, d in {"v1": {"candidates": ["0xa"]}, "v2": {"sniper": []},
                 "st": {"wallets": {"0xa": _s(1.5, 1.0)}}}.items():
        (tmp_path / f"{n}.json").write_text(json.dumps(d))
    (tmp_path / "done.jsonl").write_text(json.dumps({"wallet": "0xa", "row": {"status": "flagged"}}) + "\n"
                                         + json.dumps({"wallet": "0xa", "row": {"status": "reconciled"}}) + "\n")
    out = tmp_path / "tri"
    assert tri.main([str(tmp_path / "v1.json"), str(tmp_path / "v2.json"), str(tmp_path / "st.json"),
                     str(tmp_path / "done.jsonl"), str(out)]) == 0
    doc = json.loads(out.with_suffix(".json").read_text())
    assert doc["triage_set"][0]["absorption"] == "reconciled" and "| 1 |" in out.with_suffix(".md").read_text()
