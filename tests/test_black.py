"""Tests for volsurf.core.black: pricing, parity, implied vol, every Greek.

First- and second-order Greeks are checked against central finite differences
of ``price`` itself; third-order Greeks (speed, zomma, color, ultima) against
central differences of the already-verified analytic second-order Greek
(pure third differences of price are too noisy in double precision).
"""

from __future__ import annotations

import math

import numpy as np
import pytest
from scipy.special import ndtr

from volsurf.core import black as B

S0 = 100.0
HOUR = 1.0 / (24 * 365)
DAY = 1.0 / 365

# (r, b) cases: b=0 (Black-76 / futures), b=r (no dividends), b=r-q, crypto r=b=0, negative carry
CARRY = [(0.05, 0.0), (0.05, 0.05), (0.05, 0.02), (0.0, 0.0), (0.03, -0.04)]
STRIKES = [80.0, 100.0, 125.0]
TENORS = [6 * HOUR, 3 * DAY, 0.25, 3.0]
VOLS = [0.2, 0.8]


def _close(analytic, fd, scale, rtol=2e-5, atol_rel=1e-9):
    """|a - fd| <= rtol |fd| + atol_rel * scale (scale = typical magnitude of the Greek)."""
    return abs(analytic - fd) <= rtol * abs(fd) + atol_rel * scale


def _cases():
    for r, b in CARRY:
        for K in STRIKES:
            for T in TENORS:
                for sig in VOLS:
                    for cp in ("C", "P"):
                        yield r, b, K, T, sig, cp


CASES = list(_cases())


def _ids(c):
    r, b, K, T, sig, cp = c
    return f"r{r}-b{b}-K{K:g}-T{T:.4g}-s{sig}-{cp}"


@pytest.mark.parametrize("case", CASES, ids=[_ids(c) for c in CASES])
def test_greeks_vs_finite_differences(case):
    r, b, K, T, sig, cp = case
    P = lambda S=S0, K_=K, T_=T, s=sig, r_=r, b_=b: B.price(S, K_, T_, s, r_, b_, cp)
    G = B.greeks(S0, K, T, sig, r, b, cp)
    assert set(G) == set(B.GREEK_KEYS)

    sw = sig * math.sqrt(T)
    hS = 1e-3 * S0 * sw            # relative to the width of the distribution
    hK = 1e-3 * K * sw
    hs = 1e-3 * sig
    hT = 1e-3 * T
    hr = 1e-4
    p0 = P()
    # natural scales of each Greek (for the absolute tolerance on ~0 values)
    sc_price = S0
    sc_delta = 1.0
    sc_gamma = 1.0 / (S0 * sw)
    sc_vega = S0 * math.sqrt(T)

    fd = {}
    fd["price"] = p0
    fd["delta"] = (P(S=S0 + hS) - P(S=S0 - hS)) / (2 * hS)
    fd["gamma"] = (P(S=S0 + hS) - 2 * p0 + P(S=S0 - hS)) / hS ** 2
    fd["vega"] = (P(s=sig + hs) - P(s=sig - hs)) / (2 * hs)
    fd["theta"] = -(P(T_=T + hT) - P(T_=T - hT)) / (2 * hT)
    fd["rho"] = (P(r_=r + hr, b_=b + hr) - P(r_=r - hr, b_=b - hr)) / (2 * hr)
    fd["vanna"] = (P(S=S0 + hS, s=sig + hs) - P(S=S0 + hS, s=sig - hs)
                   - P(S=S0 - hS, s=sig + hs) + P(S=S0 - hS, s=sig - hs)) / (4 * hS * hs)
    fd["volga"] = (P(s=sig + hs) - 2 * p0 + P(s=sig - hs)) / hs ** 2
    fd["charm"] = -(P(S=S0 + hS, T_=T + hT) - P(S=S0 + hS, T_=T - hT)
                    - P(S=S0 - hS, T_=T + hT) + P(S=S0 - hS, T_=T - hT)) / (4 * hS * hT)
    fd["veta"] = -(P(s=sig + hs, T_=T + hT) - P(s=sig + hs, T_=T - hT)
                   - P(s=sig - hs, T_=T + hT) + P(s=sig - hs, T_=T - hT)) / (4 * hs * hT)
    fd["dual_delta"] = (P(K_=K + hK) - P(K_=K - hK)) / (2 * hK)
    fd["dual_gamma"] = (P(K_=K + hK) - 2 * p0 + P(K_=K - hK)) / hK ** 2

    # third order: FD of the verified analytic second-order Greeks
    g = lambda **kw: B.greeks(kw.get("S", S0), K, kw.get("T", T), kw.get("s", sig), r, b, cp)
    fd["speed"] = (g(S=S0 + hS)["gamma"] - g(S=S0 - hS)["gamma"]) / (2 * hS)
    fd["zomma"] = (g(s=sig + hs)["gamma"] - g(s=sig - hs)["gamma"]) / (2 * hs)
    fd["color"] = -(g(T=T + hT)["gamma"] - g(T=T - hT)["gamma"]) / (2 * hT)
    fd["ultima"] = (g(s=sig + hs)["volga"] - g(s=sig - hs)["volga"]) / (2 * hs)

    scales = {
        "price": sc_price, "delta": sc_delta, "gamma": sc_gamma, "vega": sc_vega,
        "theta": sc_vega * sig / T + abs(r) * S0 + S0, "rho": S0 * T,
        "vanna": sc_vega / S0 / sig, "volga": sc_vega / sig,
        "charm": 1.0 / T + 1.0, "veta": sc_vega / T,
        "dual_delta": 1.0, "dual_gamma": 1.0 / (K * sw),
        "speed": sc_gamma / (S0 * sw), "zomma": sc_gamma / sig,
        "color": sc_gamma / T, "ultima": sc_vega / sig ** 2,
    }
    bad = []
    for key, val in fd.items():
        tol_r = 2e-4 if key in ("charm", "veta", "vanna", "volga", "gamma", "dual_gamma") else 2e-5
        if not _close(G[key], val, scales[key], rtol=tol_r, atol_rel=1e-6):
            bad.append(f"{key}: analytic={G[key]:.10g} fd={val:.10g}")
    assert not bad, "; ".join(bad)

    # definitional identities
    d1, d2 = B.d1_d2(S0, K, T, sig, b)
    assert G["d1"] == pytest.approx(d1, rel=1e-12, abs=1e-12)
    assert G["d2"] == pytest.approx(d2, rel=1e-12, abs=1e-12)
    phi = 1.0 if cp == "C" else -1.0
    df = math.exp(-r * T)
    assert G["prob_itm"] == pytest.approx(-phi * G["dual_delta"] / df, rel=1e-10, abs=1e-14)
    if G["price"] > 1e-10:
        assert G["elasticity"] == pytest.approx(G["delta"] * S0 / G["price"], rel=1e-10)


@pytest.mark.parametrize("r,b", CARRY)
def test_put_call_parity(r, b):
    K = np.array([50.0, 80.0, 100.0, 125.0, 300.0])
    for T in (HOUR, DAY, 0.5, 3.0):
        for sig in (0.05, 0.4, 2.5):
            c = B.price(S0, K, T, sig, r, b, "C")
            p = B.price(S0, K, T, sig, r, b, "P")
            rhs = S0 * math.exp((b - r) * T) - K * math.exp(-r * T)
            np.testing.assert_allclose(c - p, rhs, rtol=0, atol=1e-10 * S0)


@pytest.mark.parametrize("sigma,T,df", [(0.2, 7 * DAY, 1.0), (0.6, 0.25, 0.99), (1.0, 2.0, 0.92),
                                        (0.15, HOUR, 1.0)])
def test_atm_forward_straddle_is_twice_one_leg_and_the_expected_absolute_move(sigma, T, df):
    """The identities behind ``straddle`` / ``implied_move_pct`` (review finding: the
    pipeline once priced ONE leg as the straddle). At K = F the call and the put
    are equal, each df F (2N(sd/2) - 1) = df F erf(sd / (2 sqrt 2)); the straddle
    is twice that and equals df E|S_T - F| under the lognormal, ~0.80 F sd."""
    F = 100.0
    sd = sigma * math.sqrt(T)
    c = B.black76(F, F, T, sigma, "C", df)
    p = B.black76(F, F, T, sigma, "P", df)
    assert c == pytest.approx(p, rel=1e-12)
    leg = df * F * (2.0 * ndtr(0.5 * sd) - 1.0)
    assert c == pytest.approx(leg, rel=1e-10)
    assert c + p == pytest.approx(2.0 * df * F * math.erf(sd / (2.0 * math.sqrt(2.0))), rel=1e-10)
    # E|S_T - F| for S_T = F exp(sd Z - sd^2/2), by quadrature over Z
    z = np.linspace(-12.0, 12.0, 200001)
    pdf = np.exp(-0.5 * z * z) / math.sqrt(2.0 * math.pi)
    e_abs = float(np.trapezoid(np.abs(F * np.exp(sd * z - 0.5 * sd * sd) - F) * pdf, z))
    assert c + p == pytest.approx(df * e_abs, rel=1e-6)
    if sd < 0.1:
        assert (c + p) / (df * F * sd) == pytest.approx(math.sqrt(2.0 / math.pi), rel=5e-3)   # ~0.80


def test_theta_gamma_relation_black76():
    """Black-76 with r=0: Theta = -1/2 Gamma S^2 sigma^2 exactly (the trader's identity)."""
    for K in (70.0, 100.0, 140.0):
        g = B.greeks(S0, K, 0.3, 0.6, 0.0, 0.0, "C")
        assert g["theta"] == pytest.approx(-0.5 * g["gamma"] * S0 ** 2 * 0.6 ** 2, rel=1e-12)


def test_greeks_vectorized_and_cp_forms():
    K = np.array([80.0, 100.0, 120.0])
    cps = np.array(["C", "p", "Call"])
    ga = B.greeks(S0, K, 0.5, 0.3, 0.03, 0.01, cps)
    for i, (k_, c_) in enumerate(zip(K, ["C", "P", "C"])):
        gs = B.greeks(S0, k_, 0.5, 0.3, 0.03, 0.01, c_)
        for key in B.GREEK_KEYS:
            assert ga[key][i] == pytest.approx(gs[key], rel=1e-13, abs=1e-15)
    assert B.price(S0, 90, 0.5, 0.3, 0.0, 0.0, +1) == B.price(S0, 90, 0.5, 0.3, 0.0, 0.0, "C")
    assert B.price(S0, 90, 0.5, 0.3, 0.0, 0.0, -1) == B.price(S0, 90, 0.5, 0.3, 0.0, 0.0, "put")
    assert isinstance(B.greeks(S0, 90, 0.5, 0.3, 0.0, 0.0, "C")["vega"], float)
    with pytest.raises(ValueError):
        B.price(S0, 90, 0.5, 0.3, 0.0, 0.0, "X")


def test_degenerate_inputs_do_not_crash():
    assert B.price(S0, 90, 0.0, 0.3, 0.05, 0.05, "C") == pytest.approx(10.0)
    assert B.price(S0, 90, -1.0, 0.3, 0.05, 0.05, "P") == 0.0
    df = math.exp(-0.05)
    assert B.price(S0, 90, 1.0, 0.0, 0.05, 0.05, "C") == pytest.approx(df * (S0 * math.exp(0.05) - 90))
    assert math.isnan(B.price(-1.0, 90, 1.0, 0.3, 0.0, 0.0, "C"))
    g = B.greeks(S0, 90, 0.0, 0.3, 0.0, 0.0, "C")
    assert g["price"] == pytest.approx(10.0) and g["delta"] == 1.0 and g["prob_itm"] == 1.0
    assert math.isnan(g["gamma"]) and math.isnan(g["theta"])
    gp = B.greeks(S0, 90, 1.0, 0.0, 0.0, 0.0, "P")
    assert gp["price"] == 0.0 and gp["delta"] == 0.0


# ----------------------------------------------------------------------------
# implied vol
# ----------------------------------------------------------------------------
IV_SIGMAS = [0.05, 0.1, 0.3, 0.8, 1.5, 3.0]
IV_TENORS = [DAY, 7 * DAY, 0.25, 1.0, 3.0]
IV_KF = [0.3, 0.5, 0.8, 0.95, 1.0, 1.05, 1.25, 2.0, 3.0]


@pytest.mark.parametrize("df", [1.0, 0.97])
@pytest.mark.parametrize("cp", ["C", "P"])
def test_iv_round_trip_design_grid(cp, df):
    """DESIGN.md §4: price -> IV -> price to 1e-8 relative for 0.05<=sigma<=3,
    1d<=T<=3y, 0.3<=K/F<=3. OTM prices are tested down to underflow (1e-300);
    ITM prices only where the time value is representable (> 1e-10 of the
    price) — below that the double holds nothing but intrinsic and the IV is
    undefined (we then require nan or an exact round trip)."""
    F = 100.0
    n_checked = 0
    for sig in IV_SIGMAS:
        for T in IV_TENORS:
            for kf in IV_KF:
                K = kf * F
                pr = B.black76(F, K, T, sig, cp, df)
                otm_cp = "C" if K >= F else "P"
                otm = B.black76(F, K, T, sig, otm_cp, df)
                if otm <= 1e-300:
                    continue              # premium underflows: there is nothing to invert
                iv = B.implied_vol_black76(pr, F, K, T, cp, df)
                is_itm = cp != otm_cp and K != F
                if is_itm and otm < 1e-10 * pr:
                    if math.isfinite(iv):
                        assert B.black76(F, K, T, iv, cp, df) == pytest.approx(pr, rel=1e-8)
                    continue
                assert math.isfinite(iv), (sig, T, kf, cp, df, pr)
                pr2 = B.black76(F, K, T, iv, cp, df)
                assert pr2 == pytest.approx(pr, rel=1e-8), (sig, T, kf, cp, df)
                n_checked += 1
                # where the vega is not negligible the vol itself is recovered too
                if otm > 1e-6 * F:
                    assert iv == pytest.approx(sig, rel=1e-7, abs=1e-9)
    assert n_checked > 150


def test_iv_round_trip_short_and_long_dated_otm():
    """Hours-to-expiry and 3y options, deep OTM wings."""
    F = 50_000.0
    for T in (HOUR, 4 * HOUR, 3.0):
        for sig in (0.3, 0.6, 1.2):
            sd = sig * math.sqrt(T)
            for z in (-6, -3, -1, 0, 1, 3, 6):
                K = F * math.exp(z * sd)
                cp = "C" if K >= F else "P"
                pr = B.black76(F, K, T, sig, cp)
                iv = B.implied_vol_black76(pr, F, K, T, cp)
                assert iv == pytest.approx(sig, rel=1e-6), (T, sig, z)


@pytest.mark.parametrize("r,b", CARRY)
def test_generalized_iv_round_trip(r, b):
    for K in (60.0, 95.0, 100.0, 110.0, 180.0):
        for T in (3 * DAY, 0.5, 2.0):
            for cp in ("C", "P"):
                pr = B.price(S0, K, T, 0.45, r, b, cp)
                fwd = S0 * math.exp(b * T)
                otm = B.price(S0, K, T, 0.45, r, b, "C" if K >= fwd else "P")
                if otm < 1e-10 * pr:
                    continue          # time value below double precision of an ITM price
                iv = B.implied_vol(pr, S0, K, T, r, b, cp)
                assert iv == pytest.approx(0.45, rel=1e-7), (K, T, cp)


def test_iv_nan_outside_no_arbitrage_bounds():
    F, K, T = 100.0, 90.0, 0.5
    nan = math.isnan
    # call below intrinsic / at intrinsic / at or above the upper bound F
    assert nan(B.implied_vol_black76(9.99, F, K, T, "C"))
    assert nan(B.implied_vol_black76(10.0, F, K, T, "C"))
    assert nan(B.implied_vol_black76(100.0, F, K, T, "C"))
    assert nan(B.implied_vol_black76(150.0, F, K, T, "C"))
    # put above its upper bound K*df, or worthless
    assert nan(B.implied_vol_black76(90.0 * 0.99 + 0.01, F, K, T, "P", df=0.99))
    assert nan(B.implied_vol_black76(0.0, F, K, T, "P"))
    assert nan(B.implied_vol_black76(-1.0, F, K, T, "P"))
    # garbage inputs
    assert nan(B.implied_vol_black76(float("nan"), F, K, T, "C"))
    assert nan(B.implied_vol_black76(5.0, F, K, 0.0, "C"))
    assert nan(B.implied_vol_black76(5.0, -F, K, T, "C"))
    assert nan(B.implied_vol_black76(5.0, F, K, T, "C", df=0.0))
    assert nan(B.implied_vol_black76(5.0, F, K, T, "Z"))
    # generalized: discounted bounds with carry
    r, b = 0.05, 0.01
    upper = S0 * math.exp((b - r) * T)
    assert nan(B.implied_vol(upper * 1.0001, S0, 90.0, T, r, b, "C"))
    lower = S0 * math.exp((b - r) * T) - 90.0 * math.exp(-r * T)
    assert nan(B.implied_vol(lower * 0.999, S0, 90.0, T, r, b, "C"))
    assert math.isfinite(B.implied_vol(lower * 1.01, S0, 90.0, T, r, b, "C"))
    # vol outside [lo, hi]
    pr = B.black76(F, 110.0, T, 0.5, "C")
    assert nan(B.implied_vol_black76(pr, F, 110.0, T, "C", hi=0.4))
    assert nan(B.implied_vol_black76(pr, F, 110.0, T, "C", lo=0.6))


def test_implied_vol_vec_robust():
    F, T = 100.0, 0.25
    K = np.array([80.0, 90.0, 100.0, 110.0, 120.0, 100.0])
    cp = np.array(["P", "P", "C", "C", "C", "C"])
    sig = np.array([0.5, 0.45, 0.4, 0.42, 0.47, 0.4])
    prices = np.array([B.black76(F, k, T, s, c, 0.99) for k, s, c in zip(K, sig, cp)])
    prices[-1] = -3.0                      # one garbage row
    iv = B.implied_vol_vec(prices, F, K, T, cp, 0.99)
    assert iv.shape == K.shape
    np.testing.assert_allclose(iv[:-1], sig[:-1], rtol=1e-8)
    assert math.isnan(iv[-1])
    iv2 = B.implied_vol_vec(prices[:2], F, K[:2], T, np.array(["P", "bogus"], dtype=object), 0.99)
    assert math.isfinite(iv2[0]) and math.isnan(iv2[1])


# ----------------------------------------------------------------------------
# delta conventions
# ----------------------------------------------------------------------------
def test_strike_from_delta_round_trip():
    F, T, sig = 100.0, 0.3, 0.6
    for d in (0.05, 0.1, 0.25, 0.5, 0.75, 0.9):
        K = B.strike_from_delta(d, F, T, sig, "C")
        d1, _ = B.d1_d2(F, K, T, sig, 0.0)
        assert float(ndtr(d1)) == pytest.approx(d, abs=1e-12)
        Kp = B.strike_from_delta(-d, F, T, sig, "P")
        d1p, _ = B.d1_d2(F, Kp, T, sig, 0.0)
        assert float(ndtr(d1p)) - 1.0 == pytest.approx(-d, abs=1e-12)
        assert B.strike_from_delta(d, F, T, sig, "P") == pytest.approx(Kp)   # magnitude form
    # 25d put == 75d call
    assert B.strike_from_delta(-0.25, F, T, sig, "P") == pytest.approx(B.strike_from_delta(0.75, F, T, sig, "C"))
    assert math.isnan(B.strike_from_delta(1.2, F, T, sig, "C"))
    assert math.isnan(B.strike_from_delta(0.0, F, T, sig, "C"))
    Ks = B.strike_from_delta(np.array([0.25, 0.5]), F, T, sig, "C")
    assert Ks.shape == (2,) and Ks[0] > Ks[1]


def test_inverse_delta_matches_coin_pnl():
    """inverse_delta = F * d(V_usd/F)/dF: the coin P&L of a coin-margined holder."""
    T, sig = 0.2, 0.7
    for F in (30_000.0, 50_000.0):
        for K in (20_000.0, 45_000.0, 50_000.0, 70_000.0):
            for cp in ("C", "P"):
                h = 1e-4 * F
                vc = lambda f: B.black76(f, K, T, sig, cp) / f
                fd = F * (vc(F + h) - vc(F - h)) / (2 * h)
                inv = B.inverse_delta(F, K, T, sig, cp)
                assert inv == pytest.approx(fd, rel=1e-6, abs=1e-9)
                fwd_delta = B.greeks(F, K, T, sig, 0.0, 0.0, cp)["delta"]
                assert inv == pytest.approx(fwd_delta - B.black76(F, K, T, sig, cp) / F, rel=1e-12, abs=1e-15)
    # deep ITM call: premium-adjusted delta falls back toward K/F (non-monotone)
    assert B.inverse_delta(100.0, 10.0, 0.1, 0.5, "C") == pytest.approx(0.1, abs=1e-6)
