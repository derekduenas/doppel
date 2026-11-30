"""Layer 0-1 Intake Intelligence: Operator-Graph Sybil Clustering & Donor Radar.

Clusters multi-wallet operators (Polygon USDC funding ancestry, EIP-712 signing /
size-ladder fingerprints, and synchronized cross-wallet trade timing) before
inversion, and flags statistically persistent high-volume donors using
rate-winsorized Newey-West t-statistics for the Rust Toxicity Shield.
"""

from __future__ import annotations

import hashlib
import math
from collections import defaultdict
from dataclasses import dataclass
from typing import Iterable, Sequence

import numpy as np

SCHEMA_GRAPH = "doppel.operator-graph/v1"
SCHEMA_DONOR = "doppel.donor-radar/v1"

DEFAULT_WINSOR_K = 3
DEFAULT_MIN_WINDOWS = 50
DEFAULT_MIN_HALF_WINDOWS = 10
DEFAULT_DONOR_T_MAX = -2.5

# Audit M9 (2026-11-30). One weak link must not merge two operators: bots reacting to the same price
# trade within seconds of each other by chance. Strong evidence merges alone; weak evidence needs two
# different kinds on the same pair; synchronized timing must beat a cross-window null (the same two
# wallets' trades paired across DIFFERENT windows, offsets measured from each window's start):
# two bots that both trade at every window's open line up across windows too, and are rejected.
STRONG_KINDS = frozenset(("funding_link", "shared_signer"))
WEAK_KINDS = frozenset(("shared_funder", "fingerprint_match", "sync_timing"))
SYNC_NULL_SHIFTS = 8


@dataclass(frozen=True)
class FundingTransfer:
    src: str
    dst: str
    amount_usd: float
    ts_ns: int
    tx_hash: str = ""


@dataclass(frozen=True)
class OrderFingerprint:
    maker: str
    signer: str
    fee_rate_bps: int | None = None
    signature_type: int | None = None
    size_ladder: tuple[float, ...] = ()


@dataclass(frozen=True)
class TradeStamp:
    wallet: str
    window: str
    ts_ns: int
    side: str = ""


@dataclass(frozen=True)
class WindowMarkout:
    wallet: str
    window: str
    window_start_s: int
    qty: float
    markout_2s_c: float | None
    markout_10s_c: float | None
    markout_60s_c: float | None = None


def _norm(addr: str) -> str:
    return addr.strip().lower()


class _UnionFind:
    def __init__(self, items: Iterable[str]) -> None:
        self.parent: dict[str, str] = {x: x for x in items}

    def find(self, x: str) -> str:
        root = x
        while self.parent[root] != root:
            root = self.parent[root]
        while self.parent[x] != root:
            nxt = self.parent[x]
            self.parent[x] = root
            x = nxt
        return root

    def union(self, a: str, b: str) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra == rb:
            return
        if ra < rb:
            self.parent[rb] = ra
        else:
            self.parent[ra] = rb


def _operator_id(members: Sequence[str]) -> str:
    payload = ",".join(sorted(members)).encode("ascii")
    return "op_" + hashlib.sha256(payload).hexdigest()[:12]


def cluster_operators(
    wallets: Iterable[str],
    *,
    funding_transfers: Sequence[FundingTransfer] = (),
    fingerprints: Sequence[OrderFingerprint] = (),
    trade_stamps: Sequence[TradeStamp] = (),
    exclude_hubs: Iterable[str] = (),
    min_funding_usd: float = 25.0,
    sync_window_ns: int = 2_000_000_000,
    min_sync_windows: int = 3,
    min_sync_jaccard: float = 0.25,
) -> dict:
    """Cluster tracked wallets into unified OperatorEntity groups with provenance."""
    tracked = sorted({_norm(w) for w in wallets if w and w.strip()})
    tracked_set = set(tracked)
    hubs = {_norm(h) for h in exclude_hubs if h and h.strip()}
    uf = _UnionFind(tracked)
    edges: list[dict] = []
    seen_edges: set[tuple[str, str, str]] = set()
    pair_kinds: dict[tuple[str, str], set[str]] = defaultdict(set)

    def _link(a: str, b: str, kind: str, detail: dict) -> None:
        if a == b or a not in tracked_set or b not in tracked_set:
            return
        u, v = (a, b) if a < b else (b, a)
        key = (u, v, kind)
        if key in seen_edges:
            return
        seen_edges.add(key)
        pair_kinds[(u, v)].add(kind)
        edges.append({"a": u, "b": v, "kind": kind, "detail": detail})

    # 1. Polygon USDC funding ancestry: direct transfers + shared non-hub funder.
    funder_to_targets: dict[str, set[str]] = defaultdict(set)
    for tx in funding_transfers:
        if not math.isfinite(tx.amount_usd) or tx.amount_usd < min_funding_usd:
            continue
        src, dst = _norm(tx.src), _norm(tx.dst)
        if src == dst or src in hubs or dst in hubs:
            continue
        if src in tracked_set and dst in tracked_set:
            _link(src, dst, "funding_link", {"amount_usd": round(tx.amount_usd, 2), "ts_ns": tx.ts_ns})
        if dst in tracked_set and src not in hubs:
            funder_to_targets[src].add(dst)

    for funder, targets in sorted(funder_to_targets.items()):
        ordered = sorted(targets)
        if len(ordered) < 2:
            continue
        anchor = ordered[0]
        for peer in ordered[1:]:
            _link(anchor, peer, "shared_funder", {"funder": funder, "funded_count": len(ordered)})

    # 2. EIP-712 signer & distinctive size-ladder fingerprints.
    signer_to_makers: dict[str, set[str]] = defaultdict(set)
    ladder_to_makers: dict[tuple[int | None, int | None, tuple[float, ...]], set[str]] = defaultdict(set)
    for fp in fingerprints:
        maker, signer = _norm(fp.maker), _norm(fp.signer)
        if maker not in tracked_set:
            continue
        if signer and signer not in hubs:
            signer_to_makers[signer].add(maker)
            if signer in tracked_set and signer != maker:
                _link(maker, signer, "shared_signer", {"signer": signer})
        if len(fp.size_ladder) >= 3:
            norm_ladder = tuple(round(float(s), 4) for s in sorted(set(fp.size_ladder)))
            if len(norm_ladder) >= 3:
                ladder_to_makers[(fp.fee_rate_bps, fp.signature_type, norm_ladder)].add(maker)

    for signer, makers in sorted(signer_to_makers.items()):
        ordered = sorted(makers)
        if len(ordered) < 2:
            continue
        anchor = ordered[0]
        for peer in ordered[1:]:
            _link(anchor, peer, "shared_signer", {"signer": signer})

    for sig_key, makers in sorted(ladder_to_makers.items()):
        ordered = sorted(makers)
        if len(ordered) < 2:
            continue
        anchor = ordered[0]
        for peer in ordered[1:]:
            _link(
                anchor,
                peer,
                "fingerprint_match",
                {
                    "fee_rate_bps": sig_key[0],
                    "signature_type": sig_key[1],
                    "size_ladder": list(sig_key[2]),
                },
            )

    # 3. Synchronized cross-wallet trade timing across windows.
    by_window: dict[str, list[tuple[int, str]]] = defaultdict(list)
    wallet_windows: dict[str, set[str]] = defaultdict(set)
    for st in trade_stamps:
        w = _norm(st.wallet)
        if w not in tracked_set:
            continue
        by_window[st.window].append((st.ts_ns, w))
        wallet_windows[w].add(st.window)

    stamps_by: dict[tuple[str, str], list[int]] = defaultdict(list)
    for st in trade_stamps:
        w = _norm(st.wallet)
        if w in tracked_set:
            stamps_by[(w, st.window)].append(st.ts_ns)
    for v in stamps_by.values():
        v.sort()

    def _offsets(w: str, win: str) -> list[int]:
        # Up/down windows start on UTC multiples of their length (5m, or 15m when the window id says so).
        n = 900_000_000_000 if "15m" in win else 300_000_000_000
        return [t % n for t in stamps_by[(w, win)]]

    def _cross_window_null(u: str, v: str) -> int:
        """Most windows in which u's trades line up with v's trades from a DIFFERENT window."""
        wins = sorted(wallet_windows[u] & wallet_windows[v])
        n = len(wins)
        best = 0
        for k in range(1, min(SYNC_NULL_SHIFTS, n - 1) + 1):
            c = 0
            for i, win in enumerate(wins):
                ou, ov = _offsets(u, win), _offsets(v, wins[(i + k) % n])
                if any(abs(a - b) <= sync_window_ns for a in ou for b in ov):
                    c += 1
            best = max(best, c)
        return best

    pair_sync_windows: dict[tuple[str, str], set[str]] = defaultdict(set)
    for win, stamps in by_window.items():
        stamps.sort(key=lambda item: item[0])
        n = len(stamps)
        for i in range(n):
            t_i, w_i = stamps[i]
            for j in range(i + 1, n):
                t_j, w_j = stamps[j]
                if t_j - t_i > sync_window_ns:
                    break
                if w_i == w_j:
                    continue
                pair = (w_i, w_j) if w_i < w_j else (w_j, w_i)
                pair_sync_windows[pair].add(win)

    for (u, v), wins in sorted(pair_sync_windows.items()):
        if len(wins) < min_sync_windows:
            continue
        union_size = len(wallet_windows[u] | wallet_windows[v])
        jaccard = len(wins) / union_size if union_size > 0 else 0.0
        null_max = _cross_window_null(u, v)
        if jaccard >= min_sync_jaccard and len(wins) > null_max:
            _link(
                u,
                v,
                "sync_timing",
                {
                    "sync_windows": len(wins),
                    "jaccard": round(jaccard, 4),
                    "sync_window_ns": sync_window_ns,
                    "null_max_windows": null_max,
                },
            )

    # Merge only on sufficient evidence per pair.
    for (u, v), kinds in sorted(pair_kinds.items()):
        if kinds & STRONG_KINDS or len(kinds & WEAK_KINDS) >= 2:
            uf.union(u, v)

    # Materialize deterministic clusters.
    grouped: dict[str, list[str]] = defaultdict(list)
    for w in tracked:
        grouped[uf.find(w)].append(w)

    clusters: list[dict] = []
    wallet_to_operator: dict[str, str] = {}
    for members in sorted(grouped.values(), key=lambda m: (-len(m), m[0])):
        members_sorted = sorted(members)
        op_id = _operator_id(members_sorted)
        for m in members_sorted:
            wallet_to_operator[m] = op_id
        member_set = set(members_sorted)
        cluster_edges = [e for e in edges if e["a"] in member_set and e["b"] in member_set]
        clusters.append(
            {
                "operator_id": op_id,
                "primary_wallet": members_sorted[0],
                "wallets": members_sorted,
                "size": len(members_sorted),
                "evidence_kinds": sorted({e["kind"] for e in cluster_edges}),
                "edge_count": len(cluster_edges),
            }
        )

    return {
        "schema": SCHEMA_GRAPH,
        "n_wallets": len(tracked),
        "n_clusters": len(clusters),
        "linking_rule": "strong kind alone, or two different weak kinds; sync timing must beat a cross-window null",
        "clusters": clusters,
        "wallet_to_operator": wallet_to_operator,
        "edges": edges,
    }


def rate_winsorized_newey_west_t(
    rows: Sequence[tuple[int, str, float, float]],
    *,
    winsor_k: int = DEFAULT_WINSOR_K,
    tail: str = "lower",
    min_windows: int = 20,
) -> tuple[float | None, float | None, int]:
    """Rate-winsorized qty-weighted mean and Newey-West t-statistic.

    Each row is ``(window_start_s, window_slug, qty, markout_rate_c)``.
    Winsorizes the per-contract rate ``r_w`` (not raw dollar ``c_w = qty * r_w``)
    so a single high-quantity window cannot dominate the tail clip.
    """
    valid = [
        (start_s, slug, float(qty), float(rate))
        for start_s, slug, qty, rate in rows
        if math.isfinite(qty) and qty > 0 and math.isfinite(rate)
    ]
    g = len(valid)
    if g < min_windows:
        return None, None, g

    valid.sort(key=lambda item: (item[0], item[1]))
    qs = np.array([item[2] for item in valid], dtype=float)
    rs = np.array([item[3] for item in valid], dtype=float)

    k = min(winsor_k, max(0, g - 2))
    if k > 0:
        order = np.argsort(rs)
        if tail == "lower":
            cap = rs[order[k]]
            rs = np.maximum(rs, cap)
        elif tail == "upper":
            cap = rs[order[g - 1 - k]]
            rs = np.minimum(rs, cap)
        else:
            raise ValueError(f"unsupported winsorization tail: {tail}")

    total_q = float(qs.sum())
    if total_q <= 0:
        return None, None, g

    cs = qs * rs
    mu = float(cs.sum() / total_q)
    e = cs - mu * qs

    lag = int(math.floor(4.0 * ((g / 100.0) ** (2.0 / 9.0))))
    s0 = float(np.dot(e, e))
    cov_sum = s0
    for ell in range(1, min(lag, g - 1) + 1):
        weight = 1.0 - ell / (lag + 1.0)
        cov_sum += 2.0 * weight * float(np.dot(e[ell:], e[:-ell]))

    var = (g / (g - 1.0)) * cov_sum / (total_q * total_q)
    if not math.isfinite(var) or var <= 0.0:
        return mu, None, g
    return mu, mu / math.sqrt(var), g


def build_donor_radar(
    markouts: Sequence[WindowMarkout],
    *,
    operator_graph: dict | None = None,
    min_windows: int = DEFAULT_MIN_WINDOWS,
    min_half_windows: int = DEFAULT_MIN_HALF_WINDOWS,
    t_threshold: float = DEFAULT_DONOR_T_MAX,
    winsor_k: int = DEFAULT_WINSOR_K,
) -> dict:
    """Identify statistically persistent high-volume donors for the Toxicity Shield."""
    wallet_to_op: dict[str, str] = (
        dict(operator_graph.get("wallet_to_operator", {})) if operator_graph is not None else {}
    )
    op_to_wallets: dict[str, list[str]] = {}
    if operator_graph is not None:
        for cluster in operator_graph.get("clusters", ()):
            op_to_wallets[cluster["operator_id"]] = list(cluster["wallets"])

    # Aggregate window markouts per entity (operator_id if clustered, else wallet address).
    entity_windows: dict[str, dict[str, dict]] = defaultdict(dict)
    for row in markouts:
        w = _norm(row.wallet)
        entity = wallet_to_op.get(w, w)
        if not math.isfinite(row.qty) or row.qty <= 0:
            continue
        slot = entity_windows[entity].get(row.window)
        if slot is None:
            slot = {
                "start_s": row.window_start_s,
                "qty": 0.0,
                "c2": 0.0,
                "q2": 0.0,
                "c10": 0.0,
                "q10": 0.0,
                "c60": 0.0,
                "q60": 0.0,
            }
            entity_windows[entity][row.window] = slot
        slot["start_s"] = min(slot["start_s"], row.window_start_s)
        slot["qty"] += row.qty
        if row.markout_2s_c is not None and math.isfinite(row.markout_2s_c):
            slot["c2"] += row.qty * row.markout_2s_c
            slot["q2"] += row.qty
        if row.markout_10s_c is not None and math.isfinite(row.markout_10s_c):
            slot["c10"] += row.qty * row.markout_10s_c
            slot["q10"] += row.qty
        if row.markout_60s_c is not None and math.isfinite(row.markout_60s_c):
            slot["c60"] += row.qty * row.markout_60s_c
            slot["q60"] += row.qty

    donors: list[dict] = []
    donor_addresses: set[str] = set()
    donor_operator_ids: list[str] = []

    for entity, win_map in sorted(entity_windows.items()):
        if len(win_map) < min_windows:
            continue
        starts = [v["start_s"] for v in win_map.values()]
        midpoint = 0.5 * (min(starts) + max(starts))

        rows_2s = [
            (v["start_s"], slug, v["q2"], v["c2"] / v["q2"])
            for slug, v in win_map.items()
            if v["q2"] > 0
        ]
        rows_10s = [
            (v["start_s"], slug, v["q10"], v["c10"] / v["q10"])
            for slug, v in win_map.items()
            if v["q10"] > 0
        ]
        rows_60s = [
            (v["start_s"], slug, v["q60"], v["c60"] / v["q60"])
            for slug, v in win_map.items()
            if v["q60"] > 0
        ]

        mu2, t2, n2 = rate_winsorized_newey_west_t(rows_2s, winsor_k=winsor_k, tail="lower")
        mu10, t10, n10 = rate_winsorized_newey_west_t(rows_10s, winsor_k=winsor_k, tail="lower")
        mu60, t60, _ = rate_winsorized_newey_west_t(rows_60s, winsor_k=winsor_k, tail="lower")

        if t2 is None or t10 is None or t2 > t_threshold or t10 > t_threshold:
            continue

        # Require negative rate-winsorized mean in both chronological halves.
        first_2s = [r for r in rows_2s if r[0] <= midpoint]
        second_2s = [r for r in rows_2s if r[0] > midpoint]
        first_10s = [r for r in rows_10s if r[0] <= midpoint]
        second_10s = [r for r in rows_10s if r[0] > midpoint]

        m2_a, _, n2_a = rate_winsorized_newey_west_t(
            first_2s, winsor_k=winsor_k, tail="lower", min_windows=min_half_windows
        )
        m2_b, _, n2_b = rate_winsorized_newey_west_t(
            second_2s, winsor_k=winsor_k, tail="lower", min_windows=min_half_windows
        )
        m10_a, _, n10_a = rate_winsorized_newey_west_t(
            first_10s, winsor_k=winsor_k, tail="lower", min_windows=min_half_windows
        )
        m10_b, _, n10_b = rate_winsorized_newey_west_t(
            second_10s, winsor_k=winsor_k, tail="lower", min_windows=min_half_windows
        )
        if any(x is None or x >= 0.0 for x in (m2_a, m2_b, m10_a, m10_b)):
            continue
        if min(n2_a, n2_b, n10_a, n10_b) < min_half_windows:
            continue

        members = op_to_wallets.get(entity, [entity])
        donor_addresses.update(members)
        if entity in op_to_wallets:
            donor_operator_ids.append(entity)
        donors.append(
            {
                "entity_id": entity,
                "wallets": sorted(members),
                "n_windows": len(win_map),
                "total_qty": round(sum(v["qty"] for v in win_map.values()), 4),
                "n_marked_2s": n2,
                "n_marked_10s": n10,
                "mu_2s_c": round(mu2, 4) if mu2 is not None else None,
                "t_2s": round(t2, 4),
                "mu_10s_c": round(mu10, 4) if mu10 is not None else None,
                "t_10s": round(t10, 4),
                "mu_60s_c": round(mu60, 4) if mu60 is not None else None,
                "t_60s": round(t60, 4) if t60 is not None else None,
            }
        )

    donors.sort(key=lambda d: (max(d["t_2s"], d["t_10s"]), d["t_10s"], d["entity_id"]))
    return {
        "schema": SCHEMA_DONOR,
        "params": {
            "min_windows": min_windows,
            "min_half_windows": min_half_windows,
            "t_threshold": t_threshold,
            "winsor_k": winsor_k,
        },
        "n_entities_scanned": len(entity_windows),
        "n_donors": len(donors),
        "donors": donors,
        "donor_addresses": sorted(donor_addresses),
        "donor_operator_ids": sorted(donor_operator_ids),
    }
