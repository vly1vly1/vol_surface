"""scripts/mock_data.py: synthetic data for offline UI work must follow the real JSON
contract and conventions (straddle = call + put, front-move rule, new optional keys)."""
from __future__ import annotations

import json
import math
import pathlib
import subprocess
import sys

import pytest
from scipy.stats import norm

ROOT = pathlib.Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def mock_dir(tmp_path_factory):
    d = tmp_path_factory.mktemp("mock")
    res = subprocess.run([sys.executable, str(ROOT / "scripts" / "mock_data.py"), "--out", str(d)],
                         capture_output=True, timeout=300, cwd=ROOT)
    assert res.returncode == 0, res.stderr.decode()[-2000:]
    return d


def test_mock_straddle_prices_call_plus_put(mock_dir):
    a = json.loads((mock_dir / "MU.json").read_text())
    for e in a["expiries"]:
        F, T, s, df = e["forward"], e["T"], e["atm_iv"], e["df"]
        one_leg = df * F * (2 * norm.cdf(s * math.sqrt(T) / 2) - 1)
        assert e["straddle"] == pytest.approx(2 * one_leg, rel=2e-4), e["expiry"]
        assert e["implied_move_pct"] == pytest.approx(e["straddle"] / (df * F), rel=2e-4)
        sd = s * math.sqrt(T)
        assert e["sd_move_pct"] == pytest.approx(sd, abs=2e-5)
        if sd < 0.3:            # the 1.25x rule (sqrt(pi/2)) holds for moves that are not huge
            assert 1.24 < e["sd_move_pct"] / e["implied_move_pct"] < 1.27


def test_mock_manifest_and_history_carry_the_board_keys(mock_dir):
    m = json.loads((mock_dir / "manifest.json").read_text())
    assert "mock" in m["build"]["version"]
    for r in m["assets"]:
        if r["status"] == "error":
            continue
        assert 0 < r["move7_pct"] < 0.5
        assert r["funding_baseline_ann"] in (0.1095, 0.05475)
    h = json.loads((mock_dir / "history.json").read_text())
    assert all("move7" in pt for pt in h["BTC"])
