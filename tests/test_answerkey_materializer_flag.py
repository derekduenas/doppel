from pathlib import Path

import pytest

from doppel.lab import answerkey


class _Stop(Exception):
    pass


def test_materializer_flag_reaches_the_subject_run(tmp_path, monkeypatch):
    seen = {}

    def fake_run_strategy(*args, **kwargs):
        seen.update(kwargs)
        raise _Stop

    monkeypatch.setattr(answerkey, "preflight_inputs",
                        lambda *a: {"holdout": {"book_pairs": answerkey.MIN_FIDELITY_STARTS}})
    monkeypatch.setattr(answerkey, "run_strategy", fake_run_strategy)
    binary = tmp_path / "doppel-tape"
    with pytest.raises(_Stop):
        answerkey.main(["--data", str(tmp_path), "--tokens", str(tmp_path / "t.jsonl"), "--from", "1795672800",
                        "--to", "1795680000", "--strategies", "a", "--materializer", str(binary),
                        "--out", str(tmp_path / "out")])
    assert seen["materializer"] == binary
