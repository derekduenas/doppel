import orjson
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
    binary.touch(mode=0o700)
    monkeypatch.setenv("DOPPEL_ENGINE", "rust")
    monkeypatch.setattr(answerkey, "_require_native", lambda **kw: None)
    with pytest.raises(_Stop):
        answerkey.main(["--data", str(tmp_path), "--tokens", str(tmp_path / "t.jsonl"), "--from", "1795672800",
                        "--to", "1795680000", "--strategies", "a", "--materializer", str(binary),
                        "--out", str(tmp_path / "out")])
    assert seen["materializer"] == binary
    receipt = orjson.loads((tmp_path / "out" / "input-preflight.json").read_bytes())["tool_backend"]
    assert receipt == seen["backend"].receipt()
    assert (receipt["requested"], receipt["ordermatch"], receipt["ordermatch_tape"], receipt["rulefit"]) == (
        "rust", "python", "book-cache", "rust")


def test_cached_matcher_override_reaches_both_matcher_commands(tmp_path, monkeypatch):
    monkeypatch.setenv("DOPPEL_ENGINE", "rust")
    monkeypatch.setattr(answerkey, "_require_native", lambda **kw: None)
    commands = []

    def run_tool(mod, args, log):
        log.parent.mkdir(parents=True, exist_ok=True)
        commands.append((mod, args))
        return (2 if mod == "rulefit" else 0), 150.0

    monkeypatch.setattr(answerkey, "run_tool", run_tool)
    track = tmp_path / "public" / "tape" / "clob_btc_5m"
    track.mkdir(parents=True)
    with pytest.raises(ValueError, match="rulefit exited 2"):
        answerkey.run_tools(track.parent.parent, tmp_path / "tools", "wallet", 1, 2, 3,
                            book_cache=tmp_path / "cache")
    matches = [args for mod, args in commands if mod == "ordermatch"]
    assert len(matches) == 2
    assert all(args[args.index("--engine") + 1] == "python" and "--book-cache" in args for args in matches)
    rulefit = commands[-1][1]
    assert rulefit[rulefit.index("--engine") + 1] == "rust"
    assert "--book-cache" not in rulefit


def test_missing_native_binary_refused_before_data_preflight(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("DOPPEL_ENGINE", "rust")
    monkeypatch.setenv("DOPPEL_RUST_BOOKMATCH_DIR", str(tmp_path / "missing-bin-directory"))
    monkeypatch.setattr(answerkey, "preflight_inputs", lambda *a: pytest.fail("preflight read before engine resolution"))
    with pytest.raises(SystemExit) as stopped:
        answerkey.main(["--data", str(tmp_path), "--tokens", str(tmp_path / "t.jsonl"), "--from", "1795672800",
                        "--to", "1795680000", "--strategies", "a", "--out", str(tmp_path / "out")])
    assert stopped.value.code == 2
    assert "incompatible native exam tools" in capsys.readouterr().err
    assert not (tmp_path / "out").exists()
