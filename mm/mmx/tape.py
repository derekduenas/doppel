"""Read recorded .dtape.zst segments: zstd-compressed newline-delimited JSON records.

Each record: seq, stream, tw (receive time, ns UTC), tm, crc, raw (venue payload as a
JSON string; empty for control records), optional meta (control info).
Segments are hourly files <stream>/<YYYYMMDD>/<HH>.dtape.zst.
"""

from __future__ import annotations

import io
import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import zstandard

NS = 1_000_000_000


def hour_files(stream_dir: Path, t0_ns: int, t1_ns: int) -> list[Path]:
    """Segment files whose hour overlaps [t0, t1)."""
    out: list[Path] = []
    h = datetime.fromtimestamp(t0_ns // NS, UTC).replace(
        minute=0, second=0, microsecond=0
    )
    end = datetime.fromtimestamp((t1_ns - 1) // NS, UTC)
    while h <= end:
        p = stream_dir / h.strftime("%Y%m%d") / h.strftime("%H.dtape.zst")
        if p.exists():
            out.append(p)
        h += timedelta(hours=1)
    return out


def iter_file(path: Path) -> Iterator[dict]:
    with path.open("rb") as fh:
        reader = zstandard.ZstdDecompressor().stream_reader(fh, read_across_frames=True)
        for line in io.TextIOWrapper(reader, encoding="utf-8"):
            if line.strip():
                yield json.loads(line)


def iter_records(stream_dir: Path, t0_ns: int, t1_ns: int) -> Iterator[dict]:
    """Records with t0 <= tw < t1, in file order (which is receive order)."""
    for p in hour_files(stream_dir, t0_ns, t1_ns):
        for rec in iter_file(p):
            if t0_ns <= rec["tw"] < t1_ns:
                yield rec
