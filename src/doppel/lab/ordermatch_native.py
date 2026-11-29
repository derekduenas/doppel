"""Optional native selection kernels. Python still owns event identities and output ordering."""

from __future__ import annotations

import ctypes as c
from functools import lru_cache
import os
from pathlib import Path
import sys

from .intlbook import LevelEvent, PackedReplay, px
from .tradeallocation import Allocation


class _Level(c.Structure):
    _fields_ = [("venue", c.c_int64), ("receipt", c.c_int64), ("delta", c.c_double)]


class _Bounds(c.Structure):
    _fields_ = [("lo", c.c_int64), ("hi", c.c_int64), ("cutoff_venue", c.c_int64),
                ("cutoff_receipt", c.c_int64), ("size", c.c_double), ("tol", c.c_double),
                ("has_fill", c.c_uint8)]


class _Execution(c.Structure):
    _fields_ = [("venue", c.c_int64), ("receipt", c.c_int64), ("size", c.c_double), ("matches", c.c_uint8)]


class _SignedFill(c.Structure):
    _fields_ = [("block", c.c_int64), ("window", c.c_int64), ("size", c.c_double), ("tol", c.c_double),
                ("check_size", c.c_uint8)]


class _Pair(c.Structure):
    _fields_ = [("distance", c.c_uint64), ("order_rank", c.c_size_t), ("key_rank", c.c_size_t), ("event_index", c.c_size_t),
                ("physical_rank", c.c_size_t), ("source_index", c.c_size_t)]


class _AttrSize(c.Structure):
    _fields_ = [("wallet", c.c_size_t), ("quantity", c.c_double), ("tolerance", c.c_double)]


class _AttrActive(c.Structure):
    _fields_ = [("wallet", c.c_size_t), ("token", c.c_uint32)]


class _AttrKnown(c.Structure):
    _fields_ = [("wallet", c.c_size_t), ("price", c.c_double), ("venue", c.c_int64), ("count", c.c_uint64),
                ("token", c.c_uint32), ("own", c.c_uint8)]


class _AttrSpan(c.Structure):
    _fields_ = [("start", c.c_int64), ("end", c.c_int64), ("token", c.c_uint32)]


class _AttrConfig(c.Structure):
    _fields_ = [("wallets", c.c_size_t), ("sizes", c.POINTER(_AttrSize)), ("size_count", c.c_size_t),
                ("active", c.POINTER(_AttrActive)), ("active_count", c.c_size_t),
                ("known", c.POINTER(_AttrKnown)), ("known_count", c.c_size_t),
                ("spans", c.POINTER(_AttrSpan)), ("span_count", c.c_size_t),
                ("abs_tol", c.c_double), ("rel_tol", c.c_double)]


class _AttrCounts(c.Structure):
    _fields_ = [("own", c.c_uint64), ("other_known", c.c_uint64), ("candidates", c.c_uint64),
                ("control", c.c_uint64)]


class _AttrCandidate(c.Structure):
    _fields_ = [("offset", c.c_size_t), ("level_index", c.c_size_t), ("end", c.c_size_t), ("wallet", c.c_size_t),
                ("size_index", c.c_size_t), ("reason", c.c_uint8)]


_ATTR_COUNT_FIELDS = ("own", "other_known", "candidates", "control")


@lru_cache(maxsize=1)
def _library(directory: str):
    name = "libordermatch_native.dylib" if sys.platform == "darwin" else "libordermatch_native.so"
    dll = c.CDLL(str(Path(directory).resolve() / name))
    dll.om_placement_candidates.argtypes = [c.POINTER(_Level), c.c_size_t, c.POINTER(_Bounds),
                                              c.POINTER(c.c_size_t), c.POINTER(c.c_size_t)]
    dll.om_placement_candidates.restype = c.c_size_t
    dll.om_bind_execution.argtypes = [c.POINTER(_Execution), c.c_size_t, c.POINTER(_SignedFill)]
    dll.om_bind_execution.restype = c.c_size_t
    dll.om_claim_placements.argtypes = [c.POINTER(_Pair), c.c_size_t, c.c_size_t, c.c_size_t,
                                         c.POINTER(c.c_size_t)]
    dll.om_claim_placements.restype = c.c_size_t
    dll.om_attribute_new.argtypes = [c.POINTER(_AttrConfig)]
    dll.om_attribute_new.restype = c.c_void_p
    dll.om_attribute_feed.argtypes = [c.c_void_p, c.c_void_p, c.c_size_t, c.c_size_t]
    dll.om_attribute_feed.restype = c.c_size_t
    dll.om_attribute_finish.argtypes = [c.c_void_p]
    dll.om_attribute_finish.restype = c.c_size_t
    dll.om_attribute_candidates.argtypes = [c.c_void_p]
    dll.om_attribute_candidates.restype = c.POINTER(_AttrCandidate)
    dll.om_attribute_counts.argtypes = [c.c_void_p, c.c_size_t]
    dll.om_attribute_counts.restype = c.POINTER(_AttrCounts)
    dll.om_attribute_free.argtypes = [c.c_void_p]
    dll.om_attribute_free.restype = None
    return dll


def matcher():
    directory = os.environ.get("DOPPEL_RUST_BOOKMATCH_DIR")
    return _library(directory) if directory else None


def _i64(*values: int) -> bool:
    return all(-(1 << 63) <= value < (1 << 63) for value in values)


class PlacementWindow:
    """Pack a pinned window once for all orders and both search clocks at its boundary."""

    def __init__(self, events) -> None:
        self.rows = (_Level * len(events))()
        self.output = (c.c_size_t * len(events))()
        self.usable = True
        for row, event in zip(self.rows, events, strict=True):
            if not _i64(event.venue_ms, event.tw_ns):
                self.usable = False
                break
            row.venue, row.receipt, row.delta = event.venue_ms, event.tw_ns, event.delta

    def scan(self, native, start, lo, hi, cutoff_ms, cutoff_tw, size, tol):
        values = (lo, hi, cutoff_ms if cutoff_ms is not None else 0, cutoff_tw if cutoff_tw is not None else 0)
        if not self.usable or not _i64(*values):
            return None
        bounds = _Bounds(*values, size, tol, cutoff_ms is not None)
        rejected = c.c_size_t()
        levels = c.cast(c.byref(self.rows, start * c.sizeof(_Level)), c.POINTER(_Level))
        count = native.om_placement_candidates(levels, len(self.rows) - start, c.byref(bounds),
                                                 self.output, c.byref(rejected))
        return [start + self.output[i] for i in range(count)], rejected.value


def fill_print(native, reports, order, block_ts, shares, allocation, mates, window):
    if block_ts is None or not reports:
        return None
    block_ms = block_ts * 1000
    if not _i64(block_ms) or any(not _i64(q.tw_ns, q.venue_ms) for q in reports):
        return NotImplemented
    rows = (_Execution * len(reports))()
    allocated = isinstance(allocation, Allocation)
    for row, q in zip(rows, reports, strict=True):
        if allocated:
            matches = (abs(q.venue_ms - block_ms) <= window
                       and allocation.match(q, mates.get(q.asset)) == "allocated")
        else:
            mirror = mates.get(order.token) == q.asset
            matches = (allocation in (None, "incomplete_call") and (q.asset == order.token or mirror)
                       and q.price == (px(1 - order.price) if mirror else order.price)
                       and q.side == (order.side if mirror else ("SELL" if order.side == "BUY" else "BUY")))
        row.venue, row.receipt, row.size, row.matches = q.venue_ms, q.tw_ns, q.size, matches
    fill = _SignedFill(block_ms, window, shares, 2e-6, not allocated)
    i = native.om_bind_execution(rows, len(reports), c.byref(fill))
    return reports[i] if i < len(reports) else None


def greedy(native, pairs):
    if not pairs:
        return []
    order_ranks = {oid: i for i, oid in enumerate(sorted({pair[1] for pair in pairs}))}
    key_ranks = {key: i for i, key in enumerate(sorted({pair[2] for pair in pairs}))}
    physical_ranks = {key: i for i, key in enumerate(sorted({pair[4] for pair in pairs}))}
    entries = (_Pair * len(pairs))()
    for i, (distance, oid, key, index, physical) in enumerate(pairs):
        if distance >= 1 << 64:
            return None
        entries[i] = _Pair(distance, order_ranks[oid], key_ranks[key], index, physical_ranks[physical], i)
    chosen = (c.c_size_t * len(pairs))()
    n = native.om_claim_placements(entries, len(pairs), len(order_ranks), len(physical_ranks), chosen)
    return [pairs[chosen[i]] for i in range(n)]


def packed_depth(packed: PackedReplay, index: int) -> LevelEvent:
    obj = packed.unpack(packed.RECORD.unpack_from(packed.blob, index * packed.RECORD.size))
    if not isinstance(obj, LevelEvent):
        raise ValueError("native attribution did not identify a depth record")
    return obj


def attribute(native, packed: PackedReplay, wallets, spans, p, consume) -> None:
    """Feed packed records in bounded blocks and hand each ordered result to Python."""
    ids = packed.label_ids

    def filled_array(structure, rows):
        rows = list(rows)
        return (structure * len(rows))(*rows)

    sizes = filled_array(_AttrSize, (_AttrSize(wi, qty, p.tol(qty)) for wi, state in enumerate(wallets)
                                     for qty in state[1]))
    active = filled_array(_AttrActive, (_AttrActive(wi, ids[token]) for wi, state in enumerate(wallets)
                                         for token in state[2] if token in ids))
    known = filled_array(_AttrKnown, (_AttrKnown(wi, price, ms, n, ids[token], own)
                                       for wi, state in enumerate(wallets) for own, placements in state[3].items()
                                       for (token, price, ms), n in placements.items() if token in ids))
    clock_spans = filled_array(_AttrSpan, (_AttrSpan(a, b, ids[token]) for token, intervals in spans.items()
                                           if token in ids for a, b in intervals))
    config = _AttrConfig(len(wallets), sizes, len(sizes), active, len(active), known, len(known),
                         clock_spans, len(clock_spans), p.size_tol, p.size_tol_rel)
    bytes_per_record = packed.RECORD.size
    if packed.row_bytes % bytes_per_record:
        raise ValueError("incomplete native CLOB event record")
    pointer = c.cast(c.c_char_p(packed.blob), c.c_void_p).value
    assert pointer is not None
    state = native.om_attribute_new(c.byref(config))

    def drain(count):
        output = native.om_attribute_candidates(state)
        for i in range(count):
            row = output[i]
            consume(row.offset, row.level_index, row.end, row.wallet, row.size_index, row.reason)

    try:
        records = packed.row_bytes // bytes_per_record
        block = 65_536
        for offset in range(0, records, block):
            count = native.om_attribute_feed(state, pointer + offset * bytes_per_record,
                                             min(block, records - offset), offset)
            drain(count)
        drain(native.om_attribute_finish(state))
        for wi, (_, sizes, _, _, per, _) in enumerate(wallets):
            counts = native.om_attribute_counts(state, wi)
            for i, size in enumerate(sizes):
                for label in _ATTR_COUNT_FIELDS:
                    per[size][label] = getattr(counts[i], label)
    finally:
        native.om_attribute_free(state)
