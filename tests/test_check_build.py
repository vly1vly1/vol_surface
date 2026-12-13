"""scripts/check_build.py: the CI gate that decides whether a data build is deployed."""

from __future__ import annotations

import importlib.util
import json
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("check_build", ROOT / "scripts" / "check_build.py")
check_build = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check_build)


def _write(d: pathlib.Path, statuses: dict[str, str], version: str = "0.1.0", files: bool = True):
    rows = [{"id": k, "status": v, "message": None if v != "error" else "boom"} for k, v in statuses.items()]
    (d / "manifest.json").write_text(json.dumps({"generated_at": "2026-12-13T14:00:00Z",
                                                 "build": {"version": version}, "assets": rows}))
    if files:
        for k, v in statuses.items():
            if v in ("ok", "stale"):
                (d / f"{k}.json").write_text(json.dumps({"id": k, "status": v, "expiries": [{"expiry": "2027-01-15"}]}))
    (d / "history.json").write_text("{}")


def test_partial_failure_is_publishable(tmp_path):
    _write(tmp_path, {"BTC": "ok", "MU": "stale", "CL": "error"})
    ok, lines = check_build.check(tmp_path)
    assert ok, lines
    assert check_build.main([str(tmp_path)]) == 0


def test_zero_ok_assets_is_not_publishable(tmp_path):
    _write(tmp_path, {"BTC": "stale", "MU": "error"})
    ok, lines = check_build.check(tmp_path)
    assert not ok and any("no asset is 'ok'" in x for x in lines)
    assert check_build.main([str(tmp_path)]) == 1


def test_mock_data_is_never_published(tmp_path):
    _write(tmp_path, {"BTC": "ok"}, version="0.1.0-mock")
    assert not check_build.check(tmp_path)[0]


def test_missing_asset_file_or_manifest_fails(tmp_path):
    _write(tmp_path, {"BTC": "ok"}, files=False)
    assert not check_build.check(tmp_path)[0]
    empty = tmp_path / "empty"
    empty.mkdir()
    assert not check_build.check(empty)[0]


def test_history_must_be_an_object_of_lists(tmp_path):
    _write(tmp_path, {"BTC": "ok"})
    (tmp_path / "history.json").write_text("[1, 2]")
    ok, lines = check_build.check(tmp_path)
    assert not ok and any("history.json" in x for x in lines)
    (tmp_path / "history.json").write_text('{"BTC": {"t": 1}}')
    assert not check_build.check(tmp_path)[0]
    (tmp_path / "history.json").write_text('{"BTC": [{"t": "2026-12-13T14:00:00Z"}]}')
    assert check_build.check(tmp_path)[0]


def test_privacy_gate_blocks_paths_and_keys_in_generated_data(tmp_path, capsys):
    _write(tmp_path, {"BTC": "ok", "MU": "error"})
    assert check_build.check(tmp_path)[0]
    home = "/" + "home" + "/someone/project/docs/data/MU.json"          # built so this file stays clean
    rows = [{"id": "BTC", "status": "ok", "message": None},
            {"id": "MU", "status": "error", "message": f"OSError: [Errno 2] No such file: '{home}'"}]
    (tmp_path / "manifest.json").write_text(json.dumps({"build": {"version": "0.1.0"}, "assets": rows}))
    ok, lines = check_build.check(tmp_path)
    assert not ok and any(x.startswith("FAIL privacy") for x in lines)
    assert any("manifest.json:1" in x for x in lines)
    assert check_build.main([str(tmp_path)]) == 1
    assert "someone" not in capsys.readouterr().out                  # location only, never the match
    _write(tmp_path, {"BTC": "ok"})
    (tmp_path / "BTC.json").write_text(json.dumps({"id": "BTC", "expiries": [{}],
                                                   "note": "0x" + "ab" * 20}))
    assert not check_build.check(tmp_path)[0]


def test_privacy_patterns_match_the_repo_guard():
    """check_build's gate and tests/test_no_secrets.py must look for the same things."""
    import sys
    sys.path.insert(0, str(ROOT / "tests"))
    import test_no_secrets as guard
    assert [p.pattern for p in check_build.PRIVACY_PATTERNS] == \
        [p.pattern for p in guard.KEY_PATTERNS + guard.PERSONAL_PATTERNS]


def test_committed_fixtures_carry_no_keys_or_personal_data():
    """tests/test_no_secrets.py skips tests/fixtures/ (large third-party payloads); the
    KEY + PERSONAL patterns are still applied to them here."""
    assert check_build.privacy_hits([ROOT / "tests" / "fixtures"]) == []


def test_real_build_output_passes_the_privacy_gate(tmp_path):
    """The redactor in build.py and the gate agree: a build whose live fetch failed with a
    local path in the exception text still produces publishable JSON."""
    from volsurf import build
    home = "/" + "home" + "/someone/x.json"
    msg = build.redact(f"FileNotFoundError: [Errno 2] No such file or directory: '{home}'")
    (tmp_path / "m.json").write_text(json.dumps({"message": msg}))
    assert check_build.privacy_hits([tmp_path]) == []
