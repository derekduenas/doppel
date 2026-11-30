"""End-to-end Layer 0-1 + Layer 4-5 Cohort -> Operator-Graph -> Donor Radar -> Meta-Oracle CLI.

Run against an absorbed cohort bundle to emit canonical, SHA-256-indexed artifacts:
    python -m doppel.lab.meta_oracle_cli \\
        --input cohort_bundle.json \\
        --out out_dir \\
        --genome-id <64-hex> \\
        --fit-end-ns <unix_ns> \\
        [--offset-s 120]

Writes atomically:
- ``operator_graph.json`` (``doppel.operator-graph/v1``)
- ``donor_radar.json``    (``doppel.donor-radar/v1``)
- ``meta_oracle.json``    (``doppel.meta-oracle/v1``)
- ``probability.json``    (``doppel.shadow-probability/v2``, when Meta-Oracle status == READY)
- ``manifest.json``       (SHA-256 digest manifest of every emitted file)
"""

from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
from typing import Any, Mapping

import orjson

from .meta_oracle import (
    OperatorModel,
    build_meta_oracle,
    export_shadow_probability_v2,
    prune_losing_regimes,
)
from .operator_graph import (
    FundingTransfer,
    OrderFingerprint,
    TradeStamp,
    WindowMarkout,
    build_donor_radar,
    cluster_operators,
)

SCHEMA_MANIFEST = "doppel.meta-oracle-bundle/v1"


def _atomic_write(path: Path, data: bytes) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(data)
    tmp.replace(path)
    return hashlib.sha256(data).hexdigest()


def _canonical_json(obj: Mapping[str, Any]) -> bytes:
    return orjson.dumps(dict(obj), option=orjson.OPT_SORT_KEYS) + b"\n"


def run_meta_oracle_pipeline(
    bundle: Mapping[str, Any],
    out_dir: Path,
    *,
    genome_id: str,
    fit_end_ns: int,
    offset_s: int | None = None,
    min_donor_windows: int = 50,
    donor_t_threshold: float = -2.5,
    max_corr: float = 0.30,
) -> dict[str, Any]:
    """Execute Operator-Graph -> Donor Radar -> Mistake Pruning -> Meta-Oracle -> Probability v2."""
    wallets = [str(w) for w in bundle.get("wallets", ())]
    exclude_hubs = [str(h) for h in bundle.get("exclude_hubs", ())]

    transfers = [
        FundingTransfer(
            src=str(t["src"]),
            dst=str(t["dst"]),
            amount_usd=float(t["amount_usd"]),
            ts_ns=int(t["ts_ns"]),
            tx_hash=str(t.get("tx_hash", "")),
        )
        for t in bundle.get("funding_transfers", ())
    ]
    fingerprints = [
        OrderFingerprint(
            maker=str(f["maker"]),
            signer=str(f["signer"]),
            fee_rate_bps=int(f["fee_rate_bps"]) if f.get("fee_rate_bps") is not None else None,
            signature_type=int(f["signature_type"]) if f.get("signature_type") is not None else None,
            size_ladder=tuple(float(s) for s in f.get("size_ladder", ())),
        )
        for f in bundle.get("fingerprints", ())
    ]
    stamps = [
        TradeStamp(
            wallet=str(s["wallet"]),
            window=str(s["window"]),
            ts_ns=int(s["ts_ns"]),
            side=str(s.get("side", "")),
        )
        for s in bundle.get("trade_stamps", ())
    ]
    markouts = [
        WindowMarkout(
            wallet=str(m["wallet"]),
            window=str(m["window"]),
            window_start_s=int(m["window_start_s"]),
            qty=float(m["qty"]),
            markout_2s_c=float(m["markout_2s_c"]) if m.get("markout_2s_c") is not None else None,
            markout_10s_c=float(m["markout_10s_c"]) if m.get("markout_10s_c") is not None else None,
            markout_60s_c=float(m["markout_60s_c"]) if m.get("markout_60s_c") is not None else None,
        )
        for m in bundle.get("window_markouts", ())
    ]

    graph = cluster_operators(
        wallets,
        funding_transfers=transfers,
        fingerprints=fingerprints,
        trade_stamps=stamps,
        exclude_hubs=exclude_hubs,
    )
    radar = build_donor_radar(
        markouts,
        operator_graph=graph,
        min_windows=min_donor_windows,
        t_threshold=donor_t_threshold,
    )
    pruning = prune_losing_regimes(bundle.get("wallet_only_trades", ()))

    # Provenance (audit H8): every timestamped input row must precede the claimed fit cutoff, and the fit
    # hash is the hash of the training input itself, not of anything this function writes.
    if not isinstance(fit_end_ns, int) or fit_end_ns <= 0:
        raise ValueError("fit_end_ns must be a positive integer")
    for m in bundle.get("operator_models", ()):
        ts = m.get("oos_ts_ns")
        if not isinstance(ts, list) or len(ts) != len(m.get("oos_probs", ())) or not all(isinstance(x, int) for x in ts):
            raise ValueError(f"operator {m.get('operator_id')}: oos_ts_ns must give an integer receive time per row")
        if ts and max(ts) >= fit_end_ns:
            raise ValueError(f"operator {m.get('operator_id')}: out-of-sample rows at or after fit_end_ns")
    late = [s.ts_ns for s in stamps if s.ts_ns >= fit_end_ns] + [t.ts_ns for t in transfers if t.ts_ns >= fit_end_ns]
    late += [m.window_start_s * 1_000_000_000 for m in markouts if m.window_start_s * 1_000_000_000 >= fit_end_ns]
    if late:
        raise ValueError(f"{len(late)} input rows are at or after fit_end_ns")
    fit_input_sha = hashlib.sha256(_canonical_json(bundle)).hexdigest()

    models = [
        OperatorModel(
            operator_id=str(m["operator_id"]),
            intercept=float(m["intercept"]),
            weights={str(k): float(v) for k, v in dict(m["weights"]).items()},
            oos_probs=[float(p) for p in m["oos_probs"]],
            oos_outcomes=[int(y) for y in m["oos_outcomes"]],
            baseline_probs=[float(p) for p in m["baseline_probs"]],
            oos_ts_ns=[int(x) for x in m["oos_ts_ns"]],
        )
        for m in bundle.get("operator_models", ())
    ]
    meta = build_meta_oracle(models, max_corr=max_corr)
    meta["mistake_pruning"] = pruning

    files: dict[str, str] = {}
    files["operator_graph.json"] = _atomic_write(out_dir / "operator_graph.json", _canonical_json(graph))
    files["donor_radar.json"] = _atomic_write(out_dir / "donor_radar.json", _canonical_json(radar))
    meta_sha = _atomic_write(out_dir / "meta_oracle.json", _canonical_json(meta))
    files["meta_oracle.json"] = meta_sha

    prob_sha: str | None = None
    if meta.get("status") == "READY":
        prob_bytes, prob_sha = export_shadow_probability_v2(
            meta,
            genome_id=genome_id,
            fit_end_ns=fit_end_ns,
            fit_sha256=fit_input_sha,
            offset_s=offset_s,
        )
        written_sha = _atomic_write(out_dir / "probability.json", prob_bytes)
        if written_sha != prob_sha:
            raise RuntimeError(f"probability.json digest mismatch: written={written_sha} expected={prob_sha}")
        files["probability.json"] = prob_sha

    manifest: dict[str, Any] = {
        "schema": SCHEMA_MANIFEST,
        "genome_id": genome_id,
        "fit_end_ns": fit_end_ns,
        "n_clusters": graph["n_clusters"],
        "n_donors": radar["n_donors"],
        "meta_oracle_status": meta["status"],
        "probability_sha256": prob_sha,
        "fit_input_sha256": fit_input_sha,
        "files": files,
    }
    _atomic_write(out_dir / "manifest.json", _canonical_json(manifest))
    return manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="DOPPEL v4 Cohort -> Meta-Oracle v2 Pipeline CLI")
    parser.add_argument("--input", type=Path, required=True, help="Input cohort bundle JSON")
    parser.add_argument("--out", type=Path, required=True, help="Output directory for canonical artifacts")
    parser.add_argument("--genome-id", required=True, help="Target genome canonical ID")
    parser.add_argument("--fit-end-ns", type=int, required=True, help="Strict prereplay training cutoff (ns)")
    parser.add_argument("--offset-s", type=int, default=None, help="Optional fixed Watchdog offset_s")
    parser.add_argument("--min-donor-windows", type=int, default=50)
    parser.add_argument("--donor-t-threshold", type=float, default=-2.5)
    parser.add_argument("--max-corr", type=float, default=0.30)
    args = parser.parse_args(argv)

    bundle = orjson.loads(args.input.read_bytes())
    if not isinstance(bundle, dict):
        raise ValueError("input cohort bundle must be a JSON object")
    manifest = run_meta_oracle_pipeline(
        bundle,
        args.out,
        genome_id=args.genome_id,
        fit_end_ns=args.fit_end_ns,
        offset_s=args.offset_s,
        min_donor_windows=args.min_donor_windows,
        donor_t_threshold=args.donor_t_threshold,
        max_corr=args.max_corr,
    )
    print(orjson.dumps(manifest, option=orjson.OPT_SORT_KEYS).decode("utf-8"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
