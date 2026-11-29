"""Optional native selection kernels. Python still owns event identities and output ordering."""

from __future__ import annotations

import ctypes as c
from functools import lru_cache
import os
from pathlib import Path
import sys

from .intlbook import px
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
