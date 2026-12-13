"""Tests for volsurf.core.interp: total-variance interpolation, delta <-> k."""

from __future__ import annotations

import math

import numpy as np
import pytest

from volsurf.core import black as B
from volsurf.core import interp as I
from volsurf.core.svi import SVIParams, svi_w

DAY = 1 / 365


def _flat(vol, T):
    return SVIParams(a=vol * vol * T, b=0.0, rho=0.0, m=0.0, sigma=0.1)


def _skew_slices():
    # nested (calendar-arbitrage-free) equity-like slices: w grows with T at every k
    out = []
    for T in (7 * DAY, 21 * DAY, 49 * DAY, 91 * DAY, 182 * DAY, 365 * DAY):
        out.append((T, SVIParams(a=0.04 * T, b=0.12 * math.sqrt(T), rho=-0.6, m=0.02, sigma=0.15)))
    return out


def test_total_variance_interp_nodes_linear_and_extrapolation():
    Ts = [0.5, 0.1, 0.25]                  # unsorted on purpose
    ws = [0.05, 0.012, 0.03]
    for T, w in zip(Ts, ws):
        assert I.total_variance_interp(T, Ts, ws) == pytest.approx(w)
    assert I.total_variance_interp(0.175, Ts, ws) == pytest.approx(0.5 * (0.012 + 0.03))
    # flat-vol extrapolation on both sides
    assert I.total_variance_interp(0.05, Ts, ws) == pytest.approx(0.012 * 0.05 / 0.1)
    assert I.total_variance_interp(1.0, Ts, ws) == pytest.approx(0.05 * 1.0 / 0.5)
    assert I.total_variance_interp(0.0, Ts, ws) == 0.0
    # junk is dropped, nothing usable -> nan
    assert I.total_variance_interp(0.3, [0.1, np.nan, 0.5], [0.01, 0.2, 0.05]) == pytest.approx(
        np.interp(0.3, [0.1, 0.5], [0.01, 0.05]))
    assert math.isnan(I.total_variance_interp(0.3, [], []))
    assert math.isnan(I.total_variance_interp(0.3, [np.nan], [0.1]))
    assert math.isnan(I.total_variance_interp(-0.1, Ts, ws))


@pytest.mark.parametrize("k", [-0.5, -0.2, 0.0, 0.15, 0.4])
def test_interpolated_total_variance_is_monotone_in_T(k):
    sl = _skew_slices()
    Ts = [T for T, _ in sl]
    ws = [float(svi_w(k, p)) for _, p in sl]
    assert np.all(np.diff(ws) > 0)         # inputs are calendar-arb free at this k
    grid = np.linspace(0.5 * DAY, 1.5, 600)
    w_int = np.array([I.total_variance_interp(t, Ts, ws) for t in grid])
    assert np.all(np.diff(w_int) >= -1e-15)


def test_constant_maturity():
    # flat 50% vol everywhere -> 50% at every maturity and moneyness
    sl = [(T, _flat(0.5, T)) for T in (7 * DAY, 30 * DAY, 90 * DAY)]
    for T in (1 * DAY, 20 * DAY, 30 * DAY, 200 * DAY):
        assert I.constant_maturity(T, sl, k=0.0) == pytest.approx(0.5)
        assert I.constant_maturity(T, sl, k=-0.3) == pytest.approx(0.5)
    # two slices: 30d vol from linear total variance between 7d @ 80% and 60d @ 50%
    sl = [(60 * DAY, _flat(0.5, 60 * DAY)), (7 * DAY, _flat(0.8, 7 * DAY))]
    w7, w60 = 0.8 ** 2 * 7 * DAY, 0.5 ** 2 * 60 * DAY
    T30 = 30 * DAY
    w30 = w7 + (w60 - w7) * (T30 - 7 * DAY) / (53 * DAY)
    assert I.constant_maturity(T30, sl) == pytest.approx(math.sqrt(w30 / T30))
    # dict slices (JSON-like) and junk are tolerated
    js = [{"T": 7 * DAY, "svi": _flat(0.8, 7 * DAY).to_dict()}, {"T": 60 * DAY, "svi": _flat(0.5, 60 * DAY)},
          {"T": "bad"}, (0.3, SVIParams(math.nan, 0, 0, 0, 0.1))]
    assert I.constant_maturity(T30, js) == pytest.approx(math.sqrt(w30 / T30))
    assert math.isnan(I.constant_maturity(T30, []))
    assert math.isnan(I.constant_maturity(0.0, sl))


@pytest.mark.parametrize("T", [2 / (24 * 365), 3 * DAY, 30 * DAY, 1.0, 3.0])
@pytest.mark.parametrize("vol", [0.15, 0.6, 1.5])
def test_delta_to_k_round_trips_strike_from_delta_flat_smile(T, vol):
    F = 100.0
    p = _flat(vol, T)
    for d in (0.05, 0.10, 0.25, 0.5, 0.75, 0.9, 0.95):
        K = B.strike_from_delta(d, F, T, vol, "C")
        assert I.delta_to_k(d, T, p, "C") == pytest.approx(math.log(K / F), abs=1e-9)
        Kp = B.strike_from_delta(-d, F, T, vol, "P")
        assert I.delta_to_k(-d, T, p, "P") == pytest.approx(math.log(Kp / F), abs=1e-9)
        assert I.delta_to_k(d, T, p, "P") == pytest.approx(math.log(Kp / F), abs=1e-9)


def test_delta_to_k_on_skewed_smile():
    for T, p in _skew_slices():
        ks = []
        for d in (0.05, 0.1, 0.25, 0.5, 0.75, 0.9, 0.95):
            k = I.delta_to_k(d, T, p, "C")
            assert math.isfinite(k)
            assert I.k_to_delta(k, T, p, "C") == pytest.approx(d, abs=1e-10)
            ks.append(k)
        assert np.all(np.diff(ks) < 0)              # higher call delta = lower strike
        k25p = I.delta_to_k(-0.25, T, p, "P")
        assert k25p == pytest.approx(I.delta_to_k(0.75, T, p, "C"), abs=1e-10)
        assert k25p == pytest.approx(I.delta_to_k(0.25, T, p, "P"), abs=1e-10)
        assert k25p == pytest.approx(I.delta_to_k(-0.25, T, p, "C"), abs=1e-10)
        assert I.k_to_delta(k25p, T, p, "P") == pytest.approx(-0.25, abs=1e-10)


def test_delta_to_k_invalid_inputs():
    T, p = _skew_slices()[2]
    assert math.isnan(I.delta_to_k(1.0, T, p))
    assert math.isnan(I.delta_to_k(0.0, T, p))
    assert math.isnan(I.delta_to_k(-1.2, T, p))
    assert math.isnan(I.delta_to_k(0.25, T, SVIParams(math.nan, 0.1, 0.0, 0.0, 0.1)))
    assert math.isnan(I.delta_to_k(0.25, T, SVIParams(-1.0, 0.0, 0.0, 0.0, 0.1)))   # w < 0


def test_constant_maturity_delta():
    sl = [(T, _flat(0.4, T)) for T in (7 * DAY, 30 * DAY, 90 * DAY)]
    assert I.constant_maturity_delta(45 * DAY, sl, 0.25, "C") == pytest.approx(0.4)
    sk = _skew_slices()
    T30 = 30 * DAY
    rr = I.constant_maturity_delta(T30, sk, 0.25, "C") - I.constant_maturity_delta(T30, sk, -0.25, "P")
    assert rr < 0                                    # negative skew: puts over calls
    assert math.isnan(I.constant_maturity_delta(T30, [], 0.25))


def test_numeric_cp_is_accepted():
    T, p = _skew_slices()[3]
    assert I.delta_to_k(0.25, T, p, -1) == pytest.approx(I.delta_to_k(-0.25, T, p, "P"))
    assert I.delta_to_k(0.25, T, p, +1) == pytest.approx(I.delta_to_k(0.25, T, p, "C"))
    assert I.k_to_delta(0.0, T, p, -1) == pytest.approx(I.k_to_delta(0.0, T, p, "P"))
    assert I.k_to_delta(0.0, T, p, 1) == pytest.approx(I.k_to_delta(0.0, T, p, "C"))


# =============================================================================
# model-free pillars read off the quotes (market_vol_at_delta, market_pillars)
# =============================================================================

def _quotes_from(p, T, n=81, lo=-0.5, hi=0.4, half_spread=0.001):
    k = np.linspace(lo, hi, n)
    iv = np.sqrt(svi_w(k, p) / T)
    return k, iv, iv - half_spread, iv + half_spread


def test_market_vol_at_delta_flat_smile_matches_strike_from_delta():
    T, vol = 30 * DAY, 0.6
    k = np.linspace(-0.6, 0.6, 61)
    iv = np.full_like(k, vol)
    for d, cp in ((0.25, "C"), (-0.25, "P"), (0.10, "C"), (0.25, "P")):
        r = I.market_vol_at_delta(k, iv, T, d, cp, iv - 0.01, iv + 0.01)
        assert r["bracketed"] and r["iv"] == pytest.approx(vol, abs=1e-12)
        assert r["half_spread"] == pytest.approx(0.01)
        K = B.strike_from_delta(d, 100.0, T, vol, cp)
        assert r["k"] == pytest.approx(math.log(K / 100.0), abs=2e-3)


def test_market_pillars_agree_with_the_smile_they_were_quoted_from():
    T = 49 * DAY
    p = _skew_slices()[2][1]
    k, iv, bid, ask = _quotes_from(p, T)
    m = I.market_pillars(k, iv, T, bid, ask)
    atm = math.sqrt(svi_w(0.0, p) / T)
    assert m["atm_iv"] == pytest.approx(atm, abs=2e-5)
    for d in (25, 10):
        vc = math.sqrt(svi_w(I.delta_to_k(d / 100, T, p, "C"), p) / T)
        vp = math.sqrt(svi_w(I.delta_to_k(-d / 100, T, p, "P"), p) / T)
        assert m[f"iv{d}c"] == pytest.approx(vc, abs=5e-5)
        assert m[f"iv{d}p"] == pytest.approx(vp, abs=5e-5)
        assert m[f"rr{d}"] == pytest.approx(vc - vp, abs=1e-4)
        assert m[f"bf{d}"] == pytest.approx(0.5 * (vc + vp) - atm, abs=1e-4)
    # with the true smile as "fit", every headline pillar is the fit itself
    h = I.market_pillars(k, iv, T, bid, ask, svi=p)
    assert set(h["source"].values()) == {"fit"}
    assert h["headline"]["atm_iv"] == pytest.approx(atm, abs=1e-12)


def test_unbracketed_pillars_are_nan_and_left_to_the_fit():
    T = 30 * DAY
    p = _skew_slices()[1][1]
    k, iv, bid, ask = _quotes_from(p, T, n=21, lo=-0.04, hi=0.04)    # quotes only near the money
    m = I.market_pillars(k, iv, T, bid, ask, svi=p)
    assert math.isfinite(m["atm_iv"])
    assert not m["c10"]["bracketed"] and math.isnan(m["iv10c"]) and math.isnan(m["bf10"])
    assert m["source"]["iv10c"] == "fit"
    assert m["headline"]["iv10c"] == pytest.approx(math.sqrt(svi_w(I.delta_to_k(0.1, T, p), p) / T))
    assert math.isnan(I.market_vol_at_delta(k, iv, T, 1.2)["iv"])     # not a delta
    assert math.isnan(I.market_vol_at_delta([], [], T, 0.25)["iv"])


def test_headline_pillars_trust_tight_quotes_over_a_biased_fit():
    """A fit sitting 0.5 vol pt under tight, smooth quotes at the money (raw SVI
    on SPY) is overruled; under wide, noisy quotes the fit stays (better smoother)."""
    T = 35 * DAY
    true = SVIParams(a=0.002, b=0.02, rho=-0.7, m=0.02, sigma=0.06)
    k, iv, bid, ask = _quotes_from(true, T, n=81, lo=-0.25, hi=0.15, half_spread=0.0008)
    atm_true = math.sqrt(svi_w(0.0, true) / T)
    w0 = (atm_true - 0.005) ** 2 * T                       # same smile, ATM 0.5 vol pt lower
    biased = SVIParams(true.a + (w0 - svi_w(0.0, true)), true.b, true.rho, true.m, true.sigma)
    h = I.market_pillars(k, iv, T, bid, ask, svi=biased)
    assert h["source"]["atm_iv"] == "market"
    assert abs(h["headline"]["atm_iv"] - atm_true) <= I.pillar_tolerance(h["atm"]) + 1e-9
    assert I.pillar_tolerance(h["atm"]) < 0.0008            # well inside the half-spread here
    # noisy, wide market: the fit is kept wherever it lies within the band
    rng = np.random.default_rng(7)
    noisy = iv + 0.01 * rng.standard_normal(iv.size)
    h2 = I.market_pillars(k, noisy, T, noisy - 0.04, noisy + 0.04, svi=true)
    assert h2["source"]["atm_iv"] == "fit"
    assert h2["headline"]["atm_iv"] == pytest.approx(atm_true, abs=1e-12)


def test_pillar_tolerance_rules():
    assert math.isnan(I.pillar_tolerance({"bracketed": False, "half_spread": 0.01, "se": 0.001}))
    assert I.pillar_tolerance({"bracketed": True, "half_spread": 0.01, "se": 0.001}) == pytest.approx(0.002)
    assert I.pillar_tolerance({"bracketed": True, "half_spread": 0.001, "se": 0.004}) == pytest.approx(0.001)
    assert I.pillar_tolerance({"bracketed": True, "half_spread": 0.01, "se": 1e-6}) == I.PILLAR_TOL_FLOOR
    assert I.pillar_tolerance({"bracketed": True, "half_spread": 0.01, "se": math.nan}) == 0.01
    assert math.isnan(I.pillar_tolerance({"bracketed": True, "half_spread": math.nan, "se": math.nan}))


def test_constant_maturity_vol_is_total_variance_interpolation():
    Ts, vols = [10 * DAY, 40 * DAY], [0.5, 0.4]
    w = 0.25 * 10 * DAY + (0.16 * 40 * DAY - 0.25 * 10 * DAY) * (20 / 30)
    assert I.constant_maturity_vol(30 * DAY, Ts, vols) == pytest.approx(math.sqrt(w / (30 * DAY)))
    assert I.constant_maturity_vol(5 * DAY, Ts, vols) == pytest.approx(0.5)      # flat extrapolation
    assert I.constant_maturity_vol(90 * DAY, Ts, vols) == pytest.approx(0.4)
    assert math.isnan(I.constant_maturity_vol(30 * DAY, [], []))
    assert I.constant_maturity_vol(30 * DAY, Ts, [0.5, math.nan]) == pytest.approx(0.5)
