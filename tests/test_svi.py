"""Tests for volsurf.core.svi: calibration, arbitrage checks, density."""

from __future__ import annotations

import math

import numpy as np
import pytest

from volsurf.core import black as B
from volsurf.core import svi as S
from volsurf.core.svi import SVIParams

# Equity-like: steep negative skew. Crypto-like: near-symmetric smile, mild call skew.
EQUITY = (0.5, SVIParams(a=0.02, b=0.15, rho=-0.7, m=0.05, sigma=0.15))
CRYPTO = (30 / 365, SVIParams(a=0.012, b=0.06, rho=0.1, m=0.02, sigma=0.12))
SHORT = (3 / 365, SVIParams(a=0.0005, b=0.02, rho=-0.2, m=0.0, sigma=0.03))
LONG = (2.0, SVIParams(a=0.08, b=0.25, rho=-0.4, m=0.1, sigma=0.4))
# Axel Vogt's example (Gatheral & Jacquier 2014): satisfies every raw constraint
# but has butterfly arbitrage (g < 0 near k ~ 0.7–1).
VOGT = SVIParams(a=-0.0410, b=0.1331, rho=0.3060, m=0.3586, sigma=0.4153)


def _constraints_ok(p: SVIParams) -> bool:
    return (p.b >= 0 and abs(p.rho) < 1 and p.sigma > 0
            and p.a + p.b * p.sigma * math.sqrt(1 - p.rho ** 2) >= -1e-10
            and p.b * (1 + abs(p.rho)) <= 2 + 1e-10)


def _quote_grid(T, p, n=35, lo=-3.0, hi=2.5):
    sd = math.sqrt(float(S.svi_w(0.0, p)))
    return np.linspace(lo * sd, hi * sd, n)


def test_svi_w_and_derivatives():
    T, p = EQUITY
    k = np.linspace(-1, 1, 41)
    w, w1, w2 = S.svi_w_derivs(k, p)
    np.testing.assert_allclose(w, S.svi_w(k, p))
    h = 1e-5
    np.testing.assert_allclose(w1, (S.svi_w(k + h, p) - S.svi_w(k - h, p)) / (2 * h), rtol=1e-7, atol=1e-10)
    np.testing.assert_allclose(w2, (S.svi_w(k + h, p) - 2 * w + S.svi_w(k - h, p)) / h ** 2, rtol=1e-4, atol=1e-6)
    np.testing.assert_allclose(S.svi_iv(k, T, p), np.sqrt(w / T))
    # dict / sequence params accepted
    assert S.svi_w(0.1, p.to_dict()) == pytest.approx(S.svi_w(0.1, p))
    assert S.svi_w(0.1, [p.a, p.b, p.rho, p.m, p.sigma]) == pytest.approx(S.svi_w(0.1, p))


@pytest.mark.parametrize("case", [EQUITY, CRYPTO, SHORT, LONG], ids=["equity", "crypto", "short", "long"])
def test_fit_recovers_params_noise_free(case):
    T, p = case
    k = _quote_grid(T, p)
    iv = S.svi_iv(k, T, p)
    q, info = S.fit_svi(k, iv, T)
    assert info["success"] and info["n"] == k.size
    assert info["rmse_volpts"] < 1e-3
    assert _constraints_ok(q)
    for name in ("a", "b", "rho", "m", "sigma"):
        assert getattr(q, name) == pytest.approx(getattr(p, name), rel=2e-3, abs=2e-4), name


@pytest.mark.parametrize("case", [EQUITY, CRYPTO, SHORT, LONG], ids=["equity", "crypto", "short", "long"])
def test_fit_noisy_smile_small_vol_error(case):
    T, p = case
    rng = np.random.default_rng(42)
    k = _quote_grid(T, p, n=40)
    iv_true = S.svi_iv(k, T, p)
    noise = 0.003                                   # 0.3 vol points
    errs, rmses = [], []
    for _ in range(5):
        iv = iv_true + noise * rng.standard_normal(k.size)
        q, info = S.fit_svi(k, iv, T)
        assert info["success"] and _constraints_ok(q)
        errs.append(100 * np.max(np.abs(S.svi_iv(k, T, q) - iv_true)))
        rmses.append(info["rmse_volpts"])
    assert np.median(errs) < 0.35                   # fitted smile within ~1 noise sd everywhere
    assert max(errs) < 0.6
    assert 0.15 < np.mean(rmses) < 0.4              # residual ~ the injected noise


def test_fit_with_bid_ask_weights_ignores_wide_quotes():
    T, p = EQUITY
    rng = np.random.default_rng(1)
    k = _quote_grid(T, p, n=30)
    iv_true = S.svi_iv(k, T, p)
    spread = np.full(k.size, 0.004)
    wide = rng.choice(k.size, 6, replace=False)
    spread[wide] = 0.08
    iv = iv_true + 0.25 * spread * rng.standard_normal(k.size)
    iv[wide] += 0.03                                # wide quotes are also biased
    q, info = S.fit_svi(k, iv, T, weights=1.0 / np.maximum(spread, 0.005))
    assert info["success"]
    tight = np.setdiff1d(np.arange(k.size), wide)
    assert 100 * np.max(np.abs(S.svi_iv(k[tight], T, q) - iv_true[tight])) < 0.5


def test_fit_one_sided_puts_only():
    T, p = EQUITY
    k = np.linspace(-0.8, -0.02, 15)                # only the downside wing is quoted
    iv = S.svi_iv(k, T, p) + 0.002 * np.random.default_rng(3).standard_normal(k.size)
    q, info = S.fit_svi(k, iv, T)
    assert info["success"] and _constraints_ok(q)
    assert info["rmse_volpts"] < 0.5


@pytest.mark.parametrize("k,iv,T,w", [
    ([0.0, 0.1, 0.2, 0.3], [0.5, 0.5, 0.5, 0.5], 0.1, None),              # < 5 points
    ([], [], 0.1, None),                                                  # nothing
    ([np.nan] * 6, [0.5] * 6, 0.1, None),                                 # all non-finite
    ([0.0] * 6, [0.4, 0.41, 0.39, 0.4, 0.42, 0.38], 0.1, None),           # one strike, many quotes
    ([-0.2, -0.1, 0.0, 0.1, 0.2], [0.5] * 5, 0.1, None),                  # exactly 5, flat
    ([-0.2, -0.1, 0.0, 0.1, 0.2], [0.5, 5.0, 0.01, 3.0, 0.5], 0.1, None), # garbage
    ([-0.2, -0.1, 0.0, 0.1, 0.2, 0.3], [0.5, 0.45, 0.4, 0.42, 0.47, 0.5], 0.0, None),  # T = 0
    ([-0.2, -0.1, 0.0, 0.1, 0.2, 0.3], [0.5, 0.45, -1, 0.42, 0.47, 0.5], 0.2, [1, 0, 1, 1, 1, np.nan]),
    ([-30.0, -0.1, 0.0, 0.1, 40.0, 0.3], [0.5, 0.45, 0.4, 0.42, 0.47, 0.5], 0.2, None),  # absurd k
])
def test_fit_never_raises(k, iv, T, w):
    for band in (None, (0.40, 0.42), (0.9, 1.0)):            # also with an ATM band, even an absurd one
        q, info = S.fit_svi(k, iv, T, weights=w, atm_band=band)
        assert set(info) >= {"rmse_volpts", "n", "success", "method", "atm_band", "atm_pinned", "atm_band_ok"}
        assert isinstance(q, SVIParams)
        if info["n"] >= 5 and T > 0:
            assert q.is_finite() and _constraints_ok(q)
        if info["n"] < 5:
            assert info["success"] is False
    q, info = S.fit_svi(object(), [1], 0.1, atm_band=(0.1, 0.2))  # malformed input
    assert info["success"] is False and info["atm_band"] is None


def test_g_function_matches_density_formula_and_flags_vogt():
    k = np.linspace(-1.5, 1.5, 3001)
    g = S.g_function(k, VOGT)
    assert np.min(g) < 0
    res = S.butterfly_check(VOGT, (-1.5, 1.5))
    assert res["ok"] is False and res["min_g"] < 0 and 0.3 < res["k_at_min"] < 1.5
    for _, p in (EQUITY, CRYPTO, SHORT, LONG):
        ok = S.butterfly_check(p, (-1.5, 1.5))
        assert ok["ok"] and ok["min_g"] > 0
    # flat smile: g == 1
    np.testing.assert_allclose(S.g_function(k, SVIParams(0.04, 0.0, 0.0, 0.0, 0.1)), 1.0)
    # explicit k array accepted
    assert S.butterfly_check(VOGT, k)["ok"] is False
    # negative total variance flagged
    bad = SVIParams(a=-0.05, b=0.1, rho=0.0, m=0.0, sigma=0.1)
    assert S.butterfly_check(bad, (-0.5, 0.5))["ok"] is False


def test_calendar_check_flags_crossing_slices():
    k = np.linspace(-1.0, 1.0, 201)
    p1 = SVIParams(a=0.01, b=0.20, rho=-0.3, m=0.0, sigma=0.1)        # steep wings
    p2 = SVIParams(a=0.03, b=0.05, rho=-0.3, m=0.0, sigma=0.1)        # higher ATM, flatter wings
    p3 = SVIParams(a=0.06, b=0.25, rho=-0.3, m=0.0, sigma=0.1)        # dominates both
    # input deliberately unsorted: indices must refer to the input list
    res = S.calendar_check([(0.5, p3), (0.1, p1), (0.25, p2)], k)
    assert [(r["i1"], r["i2"]) for r in res] == [(1, 2), (2, 0)]
    assert res[0]["ok"] is False and res[0]["min_diff"] < 0 and res[0]["n_violations"] > 0
    assert abs(res[0]["k_at_min"]) > 0.3                              # crossing is in the wings
    assert res[1]["ok"] is True and res[1]["min_diff"] >= 0
    # properly nested slices -> all ok; invalid slices are skipped, not fatal
    good = [(0.1, p1), (0.5, p3), (0.7, SVIParams(math.nan, 0, 0, 0, 0.1))]
    assert all(r["ok"] for r in S.calendar_check(good, k))


def _bl_fd_density(p, T, F, df, K):
    """Breeden–Litzenberger by central differences of Black-76 prices on the SVI smile.
    OTM options are differenced (puts below F): by parity d2C/dK2 == d2P/dK2, and
    deep-ITM calls would lose the curvature to cancellation."""
    cp = "C" if K >= F else "P"

    def C(x):
        return B.black76(F, x, T, float(S.svi_iv(math.log(x / F), T, p)), cp, df)
    h = 1e-3 * K * math.sqrt(float(S.svi_w(math.log(K / F), p)))
    return (C(K + h) - 2 * C(K) + C(K - h)) / (h * h * df)


@pytest.mark.parametrize("case,F", [(EQUITY, 750.0), (CRYPTO, 50_000.0), (SHORT, 30.0), (LONG, 400.0),
                                    ((4 / (24 * 365), SVIParams(0.00002, 0.004, 0.0, 0.0, 0.01)), 100.0)],
                         ids=["equity", "crypto", "short", "long", "hours"])
def test_density_integrates_to_one_mean_is_forward(case, F):
    T, p = case
    df = 0.98
    d = S.density_from_svi(p, T, F, df=df, n=121)
    K, pdf, cdf = d["K"], d["pdf"], d["cdf"]
    assert K.shape == pdf.shape == cdf.shape == (121,)
    assert np.all(np.diff(K) > 0)
    mass = np.trapezoid(pdf, K)
    assert mass == pytest.approx(1.0, abs=0.02)
    assert d["mass"] == pytest.approx(mass)
    assert np.trapezoid(K * pdf, K) == pytest.approx(F, rel=0.01)       # forward martingale
    assert np.all(np.diff(cdf) >= 0) and cdf[0] >= 0 and cdf[-1] <= 1
    assert cdf[0] < 0.01 and cdf[-1] > 0.99
    assert not d["clipped"] and d["neg_mass"] == 0.0
    # analytic pdf == numerical Breeden–Litzenberger on Black-76 prices
    for i in (20, 45, 60, 75, 100):
        assert pdf[i] == pytest.approx(_bl_fd_density(p, T, F, df, K[i]), rel=2e-4)
    # analytic cdf == running integral of the analytic pdf (consistency; fine grid so
    # the trapezoid rule, not the cdf, is not the limiting factor)
    f = S.density_from_svi(p, T, F, df=df, n=2001)
    Kf, pf = f["K"], f["pdf"]
    run = np.concatenate(([0.0], np.cumsum(0.5 * (pf[1:] + pf[:-1]) * np.diff(Kf)))) + f["cdf"][0]
    np.testing.assert_allclose(run, f["cdf"], atol=1e-3)


def test_density_with_butterfly_arbitrage_is_clipped_and_reported():
    d = S.density_from_svi(VOGT, 1.0, 100.0, k_range=(-1.5, 1.5), n=301)
    assert d["clipped"] is True and d["neg_mass"] > 0
    assert np.all(d["pdf"] >= 0)
    assert np.all(np.diff(d["cdf"]) >= 0) and 0 <= d["cdf"][0] and d["cdf"][-1] <= 1


def test_density_degrades_on_bad_input():
    d = S.density_from_svi(SVIParams(math.nan, 0, 0, 0, 0.1), 0.5, 100.0)
    assert np.all(np.isnan(d["pdf"]))
    d = S.density_from_svi(EQUITY[1], 0.0, 100.0)
    assert np.all(np.isnan(d["K"]))


def test_robust_pass_drops_gross_outliers_and_reports_input_indices():
    T, p = CRYPTO
    rng = np.random.default_rng(9)
    k = _quote_grid(T, p, n=40)
    iv_true = S.svi_iv(k, T, p)
    iv = iv_true + 0.002 * rng.standard_normal(k.size)
    iv[[7, 25]] *= np.array([2.2, 0.45])            # two stale / fat-fingered quotes
    k_in = np.concatenate(([np.nan], k))            # a junk row first: indices refer to the input
    iv_in = np.concatenate(([0.5], iv))
    q, info = S.fit_svi(k_in, iv_in, T)
    assert info["success"] and "robust" in info["method"]
    assert info["outliers"] == [8, 26]
    assert info["n"] == k.size - 2
    assert 100 * np.max(np.abs(S.svi_iv(k, T, q) - iv_true)) < 0.4
    # robust=False keeps every point (and fits worse)
    q2, info2 = S.fit_svi(k_in, iv_in, T, robust=False)
    assert info2["outliers"] == [] and info2["n"] == k.size
    assert 100 * np.max(np.abs(S.svi_iv(k, T, q2) - iv_true)) > 1.0


def test_robust_pass_leaves_clean_smiles_alone():
    for T, p in (EQUITY, CRYPTO, SHORT, LONG):
        k = _quote_grid(T, p, n=30)
        iv = S.svi_iv(k, T, p) + 0.003 * np.random.default_rng(0).standard_normal(k.size)
        _, info = S.fit_svi(k, iv, T)
        assert info["outliers"] == [] and info["n"] == k.size


# =============================================================================
# ATM band (fit_svi(..., atm_band=...)) and the model-free ATM (market_atm)
# =============================================================================

def _spy_like_smile(n=57, T=35 / 365):
    """A smile raw SVI cannot fit: IV LINEAR in k across the money (slope -0.85),
    turning up sharply past k = 0.09 — the shape of the 2026-12-11 SPY/QQQ
    chains, where the unconstrained fit sat ~0.5 vol pt under the quoted ATM bid."""
    k = np.linspace(-0.26, 0.16, n)
    iv = np.where(k < 0.09, 0.20 - 0.85 * k, 0.20 - 0.85 * 0.09 + 0.75 * (k - 0.09))
    spr = np.full(n, 0.0016)                         # 0.16 vol-pt bid/ask, like SPY
    return T, k, iv, iv - spr / 2, iv + spr / 2


def test_market_atm_reads_the_quotes_not_a_model():
    T, k, iv, bid, ask = _spy_like_smile()
    m = S.market_atm(k, iv, bid, ask)
    assert m["bracketed"] and m["method"] == "quadratic" and m["n"] >= 4
    assert m["iv"] == pytest.approx(0.20, abs=2e-4)           # the true value at k = 0
    assert m["half_spread"] == pytest.approx(0.0008, rel=1e-9)
    assert m["band"] == pytest.approx((m["iv"] - 0.0008, m["iv"] + 0.0008))
    assert m["se"] < 2e-4                                       # smooth dense quotes pin it tightly
    # an exact quadratic smile is recovered exactly, also from unevenly spaced quotes
    kq = np.array([-0.05, -0.031, -0.012, 0.004, 0.019, 0.04, 0.07])
    ivq = 0.3 - 0.4 * kq + 2.0 * kq ** 2
    assert S.market_atm(kq, ivq, ivq - 0.01, ivq + 0.01)["iv"] == pytest.approx(0.3, abs=1e-12)


def test_market_atm_fallbacks():
    # two quotes either side -> linear interpolation; None bid/ask entries are tolerated
    m = S.market_atm([-0.02, 0.03], [0.25, 0.20], [None, 0.19], [0.26, None])
    assert m["method"] == "linear" and m["iv"] == pytest.approx(0.25 + (0.20 - 0.25) * 0.4)
    assert m["band"] is None and math.isnan(m["half_spread"])      # no complete bid/ask
    m = S.market_atm([-0.02, 0.03], [0.25, 0.20], [0.24, 0.18], [0.26, 0.22])
    assert m["half_spread"] == pytest.approx(0.5 * (0.02 + 0.4 * (0.04 - 0.02)))
    # quotes on one side only: nearest quote, flagged, no band
    m = S.market_atm([0.01, 0.02, 0.05], [0.2, 0.19, 0.18], [0.19] * 3, [0.21] * 3)
    assert not m["bracketed"] and m["method"] == "nearest" and m["iv"] == 0.2 and m["band"] is None
    # garbage in -> nan out, never raises
    for args in (([], []), ([0.1], [np.nan]), ([0.1, 0.2], [0.2]), (None, None)):
        assert math.isnan(S.market_atm(*args)["iv"])


def test_atm_band_pins_the_fit_inside_the_atm_quote():
    T, k, iv, bid, ask = _spy_like_smile()
    w = 1.0 / np.maximum(ask - bid, 0.005)
    p0, i0 = S.fit_svi(k, iv, T, weights=w)
    atm0 = float(S.svi_iv(0.0, T, p0))
    band = S.market_atm(k, iv, bid, ask)["band"]
    assert atm0 < band[0] - 0.002                               # unconstrained: below the ATM bid
    assert i0["atm_band"] is None and i0["atm_band_ok"] is None and not i0["atm_pinned"]
    p1, i1 = S.fit_svi(k, iv, T, weights=w, atm_band=band)
    atm1 = float(S.svi_iv(0.0, T, p1))
    assert i1["success"] and _constraints_ok(p1)
    assert band[0] - 1e-7 <= atm1 <= band[1] + 1e-7
    assert i1["atm_pinned"] and i1["atm_band_ok"] and i1["method"].endswith("+atm")
    assert i1["atm_band"] == pytest.approx(list(band))
    assert S.atm_band_violation(p1, T, band) <= 1e-7 and S.atm_band_violation(p0, T, band) > 0.002
    # the price of pinning: a somewhat worse overall fit, not a broken one
    assert i0["rmse_volpts"] < i1["rmse_volpts"] < i0["rmse_volpts"] + 0.5


@pytest.mark.parametrize("case", [EQUITY, CRYPTO, LONG], ids=["equity", "crypto", "long"])
def test_atm_band_is_inactive_when_the_fit_already_agrees(case):
    T, p = case
    k = _quote_grid(T, p)
    iv = S.svi_iv(k, T, p)
    atm = float(S.svi_iv(0.0, T, p))
    q0, i0 = S.fit_svi(k, iv, T)
    q1, i1 = S.fit_svi(k, iv, T, atm_band=(atm - 0.002, atm + 0.002))
    assert not i1["atm_pinned"] and i1["atm_band_ok"]
    # same answer (the band only reshapes the outer search where it binds, far from the optimum)
    np.testing.assert_allclose(S.svi_iv(k, T, q1), S.svi_iv(k, T, q0), atol=1e-6)
    assert i1["rmse_volpts"] < 1e-3


def test_atm_band_bad_values_are_ignored():
    T, p = EQUITY
    k = _quote_grid(T, p)
    iv = S.svi_iv(k, T, p)
    for bad in ((0.3, 0.2), (-0.1, -0.05), (np.nan, 0.2), (0.2,), "x"):
        q, info = S.fit_svi(k, iv, T, atm_band=bad)
        assert info["success"] and info["atm_band"] is None and "atm_band ignored" in info["message"]


def test_pinned_inner_solve_is_the_exact_constrained_optimum():
    """For fixed (m, s) the band-constrained linear LS has its optimum on the
    violated edge; check _inner against a brute-force SLSQP on (a, u, v)."""
    from scipy.optimize import minimize
    T, k, iv, bid, ask = _spy_like_smile(n=40)
    w_obs = iv * iv * T
    om = 1.0 / (2.0 * iv * T) ** 2
    for m, s in ((0.3, 0.15), (0.05, 0.08), (-0.1, 0.3)):
        y0 = -m / s
        R0 = math.sqrt(y0 * y0 + 1)
        f_free, a, u, v = S._inner(m, s, k, w_obs, om)
        w0 = a + 0.5 * u * (R0 - y0) + 0.5 * v * (R0 + y0)
        wp = w0 * 1.08                                           # force the pin above the free optimum
        f_pin, a2, u2, v2 = S._inner(m, s, k, w_obs, om, (wp, wp * 1.01))
        assert a2 + 0.5 * u2 * (R0 - y0) + 0.5 * v2 * (R0 + y0) == pytest.approx(wp, rel=1e-10)
        y = (k - m) / s
        R = np.sqrt(y * y + 1)
        X = np.column_stack((np.ones_like(y), 0.5 * (R - y), 0.5 * (R + y)))
        obj = lambda b: float(np.sum(om * (X @ b - w_obs) ** 2))
        cons = [{"type": "eq", "fun": lambda b: b[0] + 0.5 * b[1] * (R0 - y0) + 0.5 * b[2] * (R0 + y0) - wp}]
        best = min((minimize(obj, x0, method="SLSQP", bounds=[(None, None), (0, 2 * s), (0, 2 * s)],
                             constraints=cons, options={"ftol": 1e-16, "maxiter": 500})
                    for x0 in ([a, u, v], [wp, 0.5 * s, 0.5 * s], [wp, s, 0.1 * s])), key=lambda r: r.fun)
        if a2 + math.sqrt(u2 * v2) > 0:                         # min-variance lift not involved
            assert f_pin <= best.fun * (1 + 1e-6) + 1e-18
        assert f_pin >= f_free * (1 - 1e-9)


def test_atm_band_survives_the_robust_pass():
    T, k, iv, bid, ask = _spy_like_smile()
    iv = iv.copy()
    iv[10] += 0.08                                               # a fat-fingered quote
    w = 1.0 / np.maximum(ask - bid, 0.005)
    band = S.market_atm(k, iv, bid, ask)["band"]
    p, info = S.fit_svi(k, iv, T, weights=w, atm_band=band)
    assert 10 in info["outliers"] and info["atm_band_ok"]
