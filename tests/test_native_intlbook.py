"""Exercise the opt-in native stream against the default Python implementation."""
import os
from pathlib import Path

import orjson
import pytest

from doppel.lab.intlbook import IntlBook, replay
from doppel.tape.segment import SegmentWriter
from test_ordermatch import MS, T0, book, pc, trade


def test_native_book_stream_parity(tmp_path, monkeypatch):
    directory = os.environ.get("DOPPEL_RUST_BOOKMATCH_DIR")
    if directory is None:
        pytest.skip("native book/matcher artifacts were not requested")
    stream = "clob_btc_5m"
    root = tmp_path / "tape"
    writer = SegmentWriter(root, stream)
    messages = [
        book(1, "A", bids=[(.5, 75), (.12225, 13)]),
        book(2, "B", asks=[(.5, 75)]),
        pc(3, ("A", .5, 88, "BUY"), ("B", .5, 88, "SELL")),
        trade(4, "A", .5, 13, "tx", side="SELL"),
        book(5, "A", bids=[(.501, 33)]),
        trade(6, "A", .5, 0, "malformed"),
        pc(4, ("A", .5, 44, "BUY")),
        pc(8, ("A", .5, 44, "BUY")),
        book(9, "A", bids=[(.5, 44)]),
    ]
    for take, (_, msg) in enumerate(messages):
        tw = (MS + take) * 1_000_000
        writer.append(orjson.dumps(msg).decode(), tw=tw)
    writer.append("", tw=(MS + 10) * 1_000_000, meta={"ctl": "disconnect"})
    writer.close()

    def read():
        b = IntlBook(strict_clocks=True)
        records = list(replay(root, stream, T0, T0 + 1, b, strict=True))
        return records, b.dropped, list(b.clock_counts.items()), b.spans, b.mates()

    monkeypatch.delenv("DOPPEL_RUST_BOOKMATCH_DIR")
    expected = read()
    monkeypatch.setenv("DOPPEL_RUST_BOOKMATCH_DIR", str(Path(directory)))
    assert read() == expected


@pytest.mark.parametrize("end_offset", [9, 3600])
def test_packed_workflow_matches_all_matcher_files(tmp_path, monkeypatch, end_offset):
    from doppel.lab.ordermatch import main
    from test_ordermatch import CASES, FRAMES, orow

    directory = os.environ.get("DOPPEL_RUST_BOOKMATCH_DIR")
    if directory is None:
        pytest.skip("native book/matcher artifacts were not requested")
    tape = tmp_path / "tape"
    writer = SegmentWriter(tape, "clob_btc_5m")
    for ms, msg in FRAMES:
        writer.append(orjson.dumps(msg).decode(), tw=(MS + ms) * 1_000_000)
    writer.close()
    decoded = tmp_path / "orders.jsonl"
    decoded.write_bytes(b"".join(orjson.dumps(row | {"verified": True}) + b"\n"
                                for o in CASES for row in orow(o)))
    args = ["--data", str(tape), "--orders", str(decoded), "--from", str(T0), "--to", str(T0 + end_offset),
            "--slice-s", "2", "--min-orders", "1"]
    files = ("ordermatch.json", "orders.jsonl", "quotes.jsonl")
    outputs = []
    for engine in ("python", "rust"):
        monkeypatch.setenv("DOPPEL_RUST_BOOKMATCH_DIR", directory)
        monkeypatch.setenv("DOPPEL_ENGINE", engine)
        out = tmp_path / engine
        assert main([*args, "--engine", engine, "--out", str(out)]) == 0
        outputs.append(tuple((out / name).read_bytes() for name in files))
    assert outputs[0] == outputs[1]
    assert outputs[0][1]
