"""Tests for volsurf.core.forward.implied_forward (put-call parity forward & df)."""

from __future__ import annotations

import math

import numpy as np
import pytest

from volsurf.core import black as B
from volsurf.core.forward import implied_forward


def _chain(F, T, r, *, step=2.5, lo=0.5, hi=1.5, seed=0, noise=0.25, american_premium=0.0):
    """Synthetic listed chain: skewed smile, spread ~ 3% of premium (min 2c), mids
    jittered inside +-noise*spread; optional early-exercise premium on deep ITM puts."""
    rng = np.random.default_rng(seed)
    df = math.exp(-r * T)
    K = np.arange(lo * F, hi * F + 1e-9, step)
    sig = np.clip(0.30 - 0.15 * np.log(K / F), 0.12, 1.0)
    C = np.array([B.black76(F, k, T, s, "C", df) for k, s in zip(K, sig)])
    P = np.array([B.black76(F, k, T, s, "P", df) for k, s in zip(K, sig)])
    sc = np.maximum(0.02, 0.03 * C)
    sp = np.maximum(0.02, 0.03 * P)
    C = C + noise * sc * rng.uniform(-1, 1, K.size)
    P = P + noise * sp * rng.uniform(-1, 1, K.size)
    if american_premium:
        deep = K > 1.2 * F
        P[deep] += american_premium * (K[deep] / F - 1.2)
    return K, C, P, sc, sp, df


@pytest.mark.parametrize("seed", range(5))
def test_recovers_forward_and_df(seed):
    F, T, r = 100.0, 0.5, 0.045
    K, C, P, sc, sp, df = _chain(F, T, r, seed=seed, american_premium=2.0)
    res = implied_forward(K, C, P, T, spot=99.0, call_spreads=sc, put_spreads=sp)
    assert res["method"] == "pcp"
    assert res["F"] == pytest.approx(F, rel=5e-4)
    # sloppy quotes (mids jittered by 25% of a 3%-of-premium spread): the slope's
    # statistical precision is ~2e-3, so allow ~3 sd
    assert res["df"] == pytest.approx(df, abs=6e-3)
    assert 3 <= res["n_pairs"] <= 12


@pytest.mark.parametrize("seed", range(5))
def test_recovers_forward_and_df_tight_quotes(seed):
    F, T, r = 100.0, 0.5, 0.045
    K, C, P, sc, sp, df = _chain(F, T, r, seed=seed, noise=0.03, american_premium=2.0)
    res = implied_forward(K, C, P, T, spot=99.0, call_spreads=sc, put_spreads=sp)
    assert res["method"] == "pcp"
    assert res["F"] == pytest.approx(F, rel=1e-4)
    assert res["df"] == pytest.approx(df, abs=1e-3)
    assert res["r_implied"] == pytest.approx(r, abs=0.002)


def test_equity_scale_and_no_spreads():
    F, T, r = 757.0, 0.25, 0.04
    K, C, P, sc, sp, df = _chain(F, T, r, step=10.0, seed=7)
    res = implied_forward(K, C, P, T, spot=750.0)            # no spreads -> equal weights
    assert res["method"] == "pcp"
    assert res["F"] == pytest.approx(F, rel=5e-4)
    assert res["df"] == pytest.approx(df, abs=6e-3)


def test_outliers_are_trimmed():
    F, T, r = 100.0, 0.5, 0.045
    K, C, P, sc, sp, df = _chain(F, T, r, seed=3)
    near = np.argsort(np.abs(K - F))[:6]
    C[near[2]] += 1.5                     # a stale / fat-fingered call mid near the money
    res = implied_forward(K, C, P, T, spot=F, call_spreads=sc, put_spreads=sp)
    assert res["n_trimmed"] >= 1
    assert res["F"] == pytest.approx(F, rel=5e-4)
    assert res["df"] == pytest.approx(df, abs=6e-3)


def test_short_dated_falls_back_or_fits_but_forward_is_right():
    F, T, r = 100.0, 3 / 365, 0.045
    K, C, P, sc, sp, df = _chain(F, T, r, step=1.0, lo=0.85, hi=1.15, seed=11)
    res = implied_forward(K, C, P, T, spot=F, call_spreads=sc, put_spreads=sp)
    assert res["method"] in ("pcp", "pcp_fixed_rate")
    assert res["F"] == pytest.approx(F, rel=5e-4)
    lo, hi = math.exp(-0.15 * T), math.exp(0.03 * T)
    assert lo <= res["df"] <= hi


def test_implausible_df_uses_rate_fallback():
    F, T = 100.0, 0.5
    K, C, P, sc, sp, _ = _chain(F, T, 0.45, seed=2, noise=0.0)    # df = 0.80: absurd for USD
    res = implied_forward(K, C, P, T, spot=F, call_spreads=sc, put_spreads=sp, rate_fallback=0.04)
    assert res["method"] == "pcp_fixed_rate"
    assert res["df"] == pytest.approx(math.exp(-0.04 * T))
    assert res["r_implied"] == pytest.approx(0.04)
    assert math.isfinite(res["F"]) and abs(res["F"] / F - 1) < 0.01


def test_fewer_than_three_pairs():
    F, T, r = 100.0, 0.5, 0.04
    df = math.exp(-r * T)
    K = np.array([95.0, 105.0, 130.0])
    C = np.array([B.black76(F, k, T, 0.3, "C", df) for k in K])
    P = np.array([B.black76(F, k, T, 0.3, "P", df) for k in K])
    P[2] = np.nan                                         # only 2 two-sided pairs
    res = implied_forward(K, C, P, T, spot=F, rate_fallback=0.04)
    assert res["method"] == "pcp_fixed_rate" and res["n_pairs"] == 2
    assert res["F"] == pytest.approx(F, rel=1e-9)


def test_no_pairs_and_garbage_never_raise():
    T = 0.5
    res = implied_forward([100.0, 110.0], [5.0, np.nan], [np.nan, 0.0], T, spot=100.0)
    assert res["method"] == "spot_carry"
    assert res["F"] == pytest.approx(100.0 * math.exp(0.04 * T))
    res = implied_forward([], [], [], T, spot=None)
    assert res["method"] == "failed" and math.isnan(res["F"])
    res = implied_forward([100.0, 110.0], [5.0], [4.0, 3.0], T, spot=100.0)   # length mismatch
    assert res["method"] == "spot_carry"
    res = implied_forward([100.0, 110.0, 120.0], [5.0, 2.0, 1.0], [4.0, 9.0, 18.0], 0.0, spot=100.0)
    assert res["method"] == "failed"
    # duplicate strikes (e.g. two roots on the same expiry) are collapsed
    F, r = 100.0, 0.04
    K, C, P, sc, sp, df = _chain(F, T, r, seed=5)
    K2 = np.concatenate([K, K]); C2 = np.concatenate([C, C + 0.3]); P2 = np.concatenate([P, P])
    sc2 = np.concatenate([sc, sc * 5]); sp2 = np.concatenate([sp, sp * 5])
    res = implied_forward(K2, C2, P2, T, spot=F, call_spreads=sc2, put_spreads=sp2)
    assert res["F"] == pytest.approx(F, rel=5e-4)


def test_fixed_rate_skips_regression_and_resists_american_bias():
    """American puts: an early-exercise premium that grows with K (ITM puts) steepens
    C - P and biases the regression df up (implied rate too low). ``fixed_rate`` pins
    df = exp(-r T) and solves F only, from the strikes nearest the C = P crossing."""
    F, T, r = 100.0, 1.0, 0.04
    K, C, P, sc, sp, df = _chain(F, T, r, step=1.0, lo=0.8, hi=1.2, noise=0.0)
    itm = K > F
    P = P.copy()
    P[itm] += 0.04 * (K[itm] - F)          # premium rising with moneyness
    biased = implied_forward(K, C, P, T, spot=96.0, call_spreads=sc, put_spreads=sp)
    assert biased["df"] > df + 0.01        # the regression is fooled
    fixed = implied_forward(K, C, P, T, spot=96.0, call_spreads=sc, put_spreads=sp, fixed_rate=r)
    assert fixed["method"] == "pcp_fixed_rate"
    assert fixed["df"] == pytest.approx(df, rel=1e-12)
    assert fixed["r_implied"] == pytest.approx(r, rel=1e-12)
    assert fixed["F"] == pytest.approx(F, rel=2e-3)
