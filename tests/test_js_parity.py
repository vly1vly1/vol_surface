"""Cross-check docs/assets/greeks.js (the browser twin) against volsurf.core.black.

The dashboard and the guide compute every Greek in the browser with greeks.js,
while the pipeline uses black.py. The two must agree, because a reader compares
the JSON numbers with the numbers the page computes. This test runs `node` on a
small inline script that loads greeks.js and evaluates a grid of cases, then
compares the results with Python:

* price and every key of GREEK_KEYS, on b = 0 (Black-76 / crypto), b = r (no
  dividends) and b = r - q (yield), calls and puts, 2 days to 2.5 years, deep
  ITM to far OTM, low to very high vol, to 1e-6 relative;
* implied vol (generalized and Black-76 with a discount factor);
* strike_from_delta (forward delta, including the put-magnitude form) and
  inverse_delta.

DESIGN.md §4 units are the reference. Skipped when node is not installed.
"""

from __future__ import annotations

import itertools
import json
import math
import pathlib
import shutil
import subprocess

import numpy as np
import pytest

from volsurf.core import black as B

ROOT = pathlib.Path(__file__).resolve().parents[1]
GREEKS_JS = ROOT / "docs" / "assets" / "greeks.js"
NODE = shutil.which("node")

pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")

RTOL = 1e-6

# Evaluated by node: argv[1] = path of greeks.js; stdin = JSON list of jobs.
NODE_SCRIPT = r"""
const G = require(process.argv[1]);
let buf = '';
process.stdin.setEncoding('utf8');
process.stdin.on('data', (c) => { buf += c; });
process.stdin.on('end', () => {
  const jobs = JSON.parse(buf);
  const clean = (x) => (typeof x === 'number' && Number.isFinite(x) ? x : null);
  const out = jobs.map((j) => {
    switch (j.fn) {
      case 'greeks': {
        const g = G.greeks(...j.args);
        const o = {};
        for (const k of G.GREEK_KEYS) o[k] = clean(g[k]);
        o.price_fn = clean(G.price(...j.args));
        return o;
      }
      case 'implied_vol': return clean(G.impliedVol(...j.args));
      case 'implied_vol_black76': return clean(G.impliedVolBlack76(...j.args));
      case 'strike_from_delta': return clean(G.strikeFromDelta(...j.args));
      case 'inverse_delta': return clean(G.inverseDelta(...j.args));
      case 'norm_cdf': return clean(G.normCdf(...j.args));
      case 'keys': return G.GREEK_KEYS;
      default: return null;
    }
  });
  process.stdout.write(JSON.stringify(out));
});
"""


def run_node(jobs: list[dict]) -> list:
    """Evaluate jobs in node with greeks.js; returns one result per job."""
    proc = subprocess.run(
        [NODE, "-e", NODE_SCRIPT, str(GREEKS_JS)],
        input=json.dumps(jobs), capture_output=True, text=True, timeout=120, check=False,
    )
    assert proc.returncode == 0, f"node failed: {proc.stderr[-2000:]}"
    return json.loads(proc.stdout)


def _close(js, py, rtol=RTOL, atol=0.0) -> bool:
    if py is None or (isinstance(py, float) and not math.isfinite(py)):
        return js is None
    if js is None:
        return False
    return abs(js - py) <= atol + rtol * max(abs(js), abs(py))


# --------------------------------------------------------------------- grid
S0 = 100.0
STRIKES = (55.0, 80.0, 95.0, 100.0, 104.0, 120.0, 170.0)
TENORS = (2.0 / 365, 0.05, 0.25, 1.0, 2.5)
VOLS = (0.12, 0.55, 1.4)
# (r, b): Black-76 undiscounted (crypto), Black-76 discounted, b = r, b = r - q, negative carry
CARRIES = ((0.0, 0.0), (0.05, 0.0), (0.045, 0.045), (0.045, 0.015), (0.03, -0.02))
CPS = ("C", "P")


def _grid():
    return list(itertools.product(STRIKES, TENORS, VOLS, CARRIES, CPS))


# Natural size of each Greek for an option on S0 (used only as an absolute floor
# far below anything visible: a Greek that is 1e-13 of its natural size is zero
# for every practical purpose, and its relative error there is pure round-off).
def _natural_scale(key: str, S: float, T: float, sigma: float) -> float:
    sq = math.sqrt(T)
    per_s = {"price": S, "vega": S * sq, "theta": S * sigma / sq, "rho": S * T,
             "volga": S * sq / sigma, "ultima": S * sq / sigma ** 2, "veta": S * sq / T,
             "delta": 1.0, "dual_delta": 1.0, "prob_itm": 1.0, "vanna": 1.0 / sigma,
             "charm": 1.0 / T, "gamma": 1.0 / (S * sigma * sq), "dual_gamma": 1.0 / (S * sigma * sq),
             "zomma": 1.0 / (S * sigma ** 2 * sq), "color": 1.0 / (S * sigma * sq * T),
             "speed": 1.0 / (S * S * sigma ** 2 * T), "elasticity": 1.0, "d1": 1.0, "d2": 1.0}
    return per_s[key]


def test_greek_keys_identical():
    (keys,) = run_node([{"fn": "keys", "args": []}])
    assert tuple(keys) == B.GREEK_KEYS


def test_price_and_every_greek_match_python():
    grid = _grid()
    jobs = [{"fn": "greeks", "args": [S0, K, T, s, r, b, cp]} for (K, T, s, (r, b), cp) in grid]
    res = run_node(jobs)
    assert len(res) == len(grid)
    failures = []
    n_checked = 0
    for (K, T, s, (r, b), cp), js in zip(grid, res):
        py = B.greeks(S0, K, T, s, r, b, cp)
        py_price_fn = B.price(S0, K, T, s, r, b, cp)
        for key in B.GREEK_KEYS:
            atol = 1e-13 * _natural_scale(key, S0, T, s)
            n_checked += 1
            if not _close(js[key], py[key], atol=atol):
                failures.append((key, K, T, s, r, b, cp, js[key], py[key]))
        n_checked += 1
        if not _close(js["price_fn"], py_price_fn, atol=1e-13 * S0):
            failures.append(("price()", K, T, s, r, b, cp, js["price_fn"], py_price_fn))
    assert n_checked == len(grid) * (len(B.GREEK_KEYS) + 1)
    assert not failures, f"{len(failures)} mismatches, first: {failures[:8]}"


def test_greeks_match_in_dashboard_units():
    """Spot-check the scaled 'trader units' the UI shows (vega/pt, theta/day, ...)
    against black.py for a realistic equity case and a crypto case."""
    cases = [(771.29, 770.0, 33 / 365, 0.79, 0.04, 0.035, "C"),
             (47993.5, 48000.0, 28 / 365, 0.606, 0.0, 0.0, "P")]
    res = run_node([{"fn": "greeks", "args": list(c)} for c in cases])
    for c, js in zip(cases, res):
        py = B.greeks(*c)
        assert _close(js["vega"] / 100, py["vega"] / 100)      # USD per vol point
        assert _close(js["theta"] / 365, py["theta"] / 365)    # USD per calendar day
        assert _close(js["rho"] / 100, py["rho"] / 100)        # USD per 1% rate
        assert _close(js["charm"] / 365, py["charm"] / 365)    # delta per day
        # theta-gamma identity for b = r = 0: theta = -1/2 gamma S^2 sigma^2
        if c[4] == 0 and c[5] == 0:
            assert _close(js["theta"], -0.5 * js["gamma"] * c[0] ** 2 * c[3] ** 2, rtol=1e-9)


def test_implied_vol_matches_python():
    """Both solvers recover the same vol wherever the vol is identifiable in double
    precision (time value >= 1e-9 of the forward; below that a deep-ITM price is
    numerically pure intrinsic and any answer is round-off)."""
    jobs, want, n_skipped = [], [], 0
    for K, T, s, (r, b), cp in itertools.product((70.0, 95.0, 100.0, 110.0, 150.0), (7 / 365, 0.25, 1.5),
                                                  (0.2, 0.8), CARRIES, CPS):
        df = math.exp(-r * T)
        F = S0 * math.exp(b * T)
        phi = 1.0 if cp == "C" else -1.0
        p = B.price(S0, K, T, s, r, b, cp)
        if p / df - max(phi * (F - K), 0.0) < 1e-9 * F:
            n_skipped += 1
            continue
        jobs.append({"fn": "implied_vol", "args": [p, S0, K, T, r, b, cp]})
        want.append(s)
        p76 = B.black76(F, K, T, s, cp, df)
        jobs.append({"fn": "implied_vol_black76", "args": [p76, F, K, T, cp, df]})
        want.append(s)
        assert _close(B.implied_vol(p, S0, K, T, r, b, cp), s, rtol=1e-6)
        assert _close(B.implied_vol_black76(p76, F, K, T, cp, df), s, rtol=1e-6)
    assert len(jobs) > 200 and n_skipped < len(jobs) / 4
    res = run_node(jobs)
    py = [B.implied_vol(*j["args"]) if j["fn"] == "implied_vol" else B.implied_vol_black76(*j["args"]) for j in jobs]
    bad = [(j, r_, w) for j, r_, w in zip(jobs, res, want) if not _close(r_, w, rtol=1e-6)]
    assert not bad, f"{len(bad)} JS IVs miss the true vol, first: {bad[:5]}"
    bad = [(j, r_, p_) for j, r_, p_ in zip(jobs, res, py) if not _close(r_, p_, rtol=1e-8)]
    assert not bad, f"{len(bad)} JS vs Python IV mismatches, first: {bad[:5]}"


def test_implied_vol_rejects_outside_bounds_like_python():
    jobs = [
        {"fn": "implied_vol", "args": [0.0, 100, 100, 0.5, 0, 0, "C"]},     # zero price
        {"fn": "implied_vol", "args": [5.0, 100, 90, 0.5, 0, 0, "C"]},      # below intrinsic
        {"fn": "implied_vol", "args": [101.0, 100, 90, 0.5, 0, 0, "C"]},    # above the upper bound
        {"fn": "implied_vol_black76", "args": [5.0, 100, 100, 0.5, "P", 0.0]},  # df <= 0
    ]
    assert run_node(jobs) == [None, None, None, None]
    assert math.isnan(B.implied_vol(0.0, 100, 100, 0.5, 0, 0, "C"))
    assert math.isnan(B.implied_vol(5.0, 100, 90, 0.5, 0, 0, "C"))
    assert math.isnan(B.implied_vol(101.0, 100, 90, 0.5, 0, 0, "C"))
    assert math.isnan(B.implied_vol_black76(5.0, 100, 100, 0.5, "P", 0.0))


def test_strike_from_delta_and_inverse_delta_match_python():
    jobs, want = [], []
    for d, T, s, df in itertools.product((0.05, 0.10, 0.25, 0.5, 0.75, 0.9), (3 / 365, 0.25, 1.0),
                                         (0.3, 0.9), (1.0, 0.97)):
        F = 123.4
        for args in ((d, F, T, s, "C", df), (-d, F, T, s, "P", df), (d, F, T, s, "P", df)):
            jobs.append({"fn": "strike_from_delta", "args": list(args)})
            want.append(B.strike_from_delta(*args))
    for K, T, s, cp in itertools.product((60.0, 100.0, 123.4, 160.0), (3 / 365, 0.5), (0.3, 0.9), CPS):
        jobs.append({"fn": "inverse_delta", "args": [123.4, K, T, s, cp]})
        want.append(B.inverse_delta(123.4, K, T, s, cp))
    res = run_node(jobs)
    bad = [(j, r_, w) for j, r_, w in zip(jobs, res, want) if not _close(r_, w, rtol=1e-9, atol=1e-14)]
    assert not bad, f"{len(bad)} mismatches, first: {bad[:5]}"


def test_normal_cdf_matches_scipy_in_the_tails():
    xs = [-37.0, -20.0, -8.5, -5.0, -1.0, -1e-3, 0.0, 0.7, 3.0, 8.0]
    res = run_node([{"fn": "norm_cdf", "args": [x]} for x in xs])
    from scipy.special import ndtr
    for x, js in zip(xs, res):
        # full relative precision far into the lower tail (deep-OTM premiums depend on it)
        assert _close(js, float(ndtr(x)), rtol=2e-12, atol=1e-300), (x, js, float(ndtr(x)))


def test_grid_is_not_degenerate():
    """Guard: the comparison grid must actually exercise every Greek (non-zero values)."""
    grid = _grid()
    vals = {k: [] for k in B.GREEK_KEYS}
    for K, T, s, (r, b), cp in grid:
        g = B.greeks(S0, K, T, s, r, b, cp)
        for k in B.GREEK_KEYS:
            vals[k].append(g[k])
    for k, v in vals.items():
        arr = np.asarray(v, dtype=float)
        assert np.isfinite(arr).mean() > 0.9, k
        assert np.nanmax(np.abs(arr)) > 0, k
