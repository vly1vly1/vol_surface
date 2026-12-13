"""Generalized Black-Scholes-Merton with cost of carry ``b`` (Haug's formulation).

One engine covers every case we price::

    b = r        stock without dividends
    b = r - q    stock / ETF with continuous dividend yield q
    b = 0        Black-76 on a forward or future (S := F); crypto also r = 0

Value of a European option (phi = +1 call, -1 put)::

    V = phi * ( S e^{(b-r)T} N(phi d1) - K e^{-rT} N(phi d2) )
    d1 = ( ln(S/K) + (b + sigma^2/2) T ) / (sigma sqrt T),   d2 = d1 - sigma sqrt T

Units and conventions used throughout this module
-------------------------------------------------
* S, K, F, prices: currency units (USD) per 1 unit of underlying.
* T: years (ACT/365 calendar time). sigma: decimal per sqrt(year) (0.55 = 55 %).
* r, b: continuously-compounded decimal rates per year.
* ``cp``: ``'C'``/``'P'`` (case-insensitive, ``'call'``/``'put'`` accepted) or
  ``+1``/``-1``; arrays of either are accepted by the vectorized functions.
* Degenerate inputs never raise inside vectorized code: ``T <= 0`` gives the
  intrinsic value, ``sigma <= 0`` the discounted forward intrinsic value, and
  non-positive ``S``/``K`` give ``nan``.

Normal CDF tails use :func:`scipy.special.ndtr` (vectorized code) and
``0.5*erfc(-x/sqrt 2)`` (scalar solver code); both are erfc-based and keep full
relative accuracy far into the lower tail, where ``1 - N(-x)`` would cancel.
"""

from __future__ import annotations

import math

import numpy as np
from scipy.optimize import brentq
from scipy.special import ndtr, ndtri

__all__ = [
    "d1_d2", "price", "black76", "implied_vol", "implied_vol_black76",
    "implied_vol_vec", "greeks", "strike_from_delta", "inverse_delta",
    "cp_sign", "GREEK_KEYS",
]

_SQRT2 = math.sqrt(2.0)
_INV_SQRT_2PI = 1.0 / math.sqrt(2.0 * math.pi)
_TINY = 1e-300

#: Every key returned by :func:`greeks` (the JSON / JS-twin contract, DESIGN.md §4).
GREEK_KEYS = (
    "price", "delta", "gamma", "vega", "theta", "rho", "vanna", "volga", "charm",
    "veta", "speed", "zomma", "color", "ultima", "dual_delta", "dual_gamma",
    "elasticity", "d1", "d2", "prob_itm",
)


# ----------------------------------------------------------------------------
# helpers
# ----------------------------------------------------------------------------
def _cp_scalar(cp) -> float:
    if isinstance(cp, (bytes, np.bytes_)):
        cp = cp.decode()
    if isinstance(cp, (str, np.str_)):
        c = str(cp).strip().upper()
        if c in ("C", "CALL"):
            return 1.0
        if c in ("P", "PUT"):
            return -1.0
        raise ValueError(f"cp must be 'C'/'P' or +1/-1, got {cp!r}")
    x = float(cp)
    if x > 0:
        return 1.0
    if x < 0:
        return -1.0
    raise ValueError(f"cp must be 'C'/'P' or +1/-1, got {cp!r}")


def cp_sign(cp):
    """Map ``cp`` ('C'/'P'/'call'/'put'/+1/-1, scalar or array) to phi = +1.0 / -1.0."""
    if isinstance(cp, (str, bytes, np.str_, np.bytes_)) or np.ndim(cp) == 0:
        return _cp_scalar(cp if not isinstance(cp, np.ndarray) else cp.item())
    arr = np.asarray(cp)
    if arr.dtype.kind in "USO":
        return np.vectorize(_cp_scalar, otypes=[float])(arr)
    arr = arr.astype(float)
    if np.any(arr == 0) or np.any(~np.isfinite(arr)):
        raise ValueError("numeric cp must be +1 or -1")
    return np.where(arr > 0, 1.0, -1.0)


def _out(x):
    """Return a python float for 0-d results, else the ndarray."""
    x = np.asarray(x, dtype=float)
    return float(x) if x.ndim == 0 else x


def _ncdf(x: float) -> float:
    return 0.5 * math.erfc(-x / _SQRT2)


# ----------------------------------------------------------------------------
# pricing
# ----------------------------------------------------------------------------
def d1_d2(S, K, T, sigma, b) -> tuple:
    """d1, d2 of the generalized BSM model (vectorized).

    d1 = (ln(S/K) + (b + sigma^2/2) T) / (sigma sqrt T), d2 = d1 - sigma sqrt T.
    Returns ``nan`` where T <= 0 or sigma <= 0 (undefined).
    """
    S, K, T, sigma, b = (np.asarray(v, dtype=float) for v in (S, K, T, sigma, b))
    with np.errstate(all="ignore"):
        ok = (T > 0) & (sigma > 0) & (S > 0) & (K > 0)
        vol = np.where(ok, sigma * np.sqrt(np.where(T > 0, T, 1.0)), np.nan)
        d1 = (np.log(S / K) + (b + 0.5 * sigma * sigma) * T) / vol
        d2 = d1 - vol
    return _out(d1), _out(d2)


def price(S, K, T, sigma, r, b, cp):
    """Generalized BSM value (USD), vectorized over every argument.

    V = phi (S e^{(b-r)T} N(phi d1) - K e^{-rT} N(phi d2)).
    T <= 0 -> intrinsic max(phi(S-K), 0); sigma <= 0 -> e^{-rT} max(phi(F-K), 0)
    with F = S e^{bT}; S <= 0 or K <= 0 -> nan.
    """
    phi = cp_sign(cp)
    S, K, T, sigma, r, b, phi = np.broadcast_arrays(
        *(np.asarray(v, dtype=float) for v in (S, K, T, sigma, r, b, phi)))
    with np.errstate(all="ignore"):
        Tp = np.where(T > 0, T, 1.0)
        sp = np.where(sigma > 0, sigma, 1.0)
        vol = sp * np.sqrt(Tp)
        d1 = (np.log(S / K) + (b + 0.5 * sp * sp) * Tp) / vol
        d2 = d1 - vol
        carry = np.exp((b - r) * T)
        df = np.exp(-r * T)
        val = phi * (S * carry * ndtr(phi * d1) - K * df * ndtr(phi * d2))
        val = np.maximum(val, 0.0)
        fwd = S * np.exp(b * T)
        v_sig0 = df * np.maximum(phi * (fwd - K), 0.0)
        v_T0 = np.maximum(phi * (S - K), 0.0)
        val = np.where(T <= 0, v_T0, np.where(sigma <= 0, v_sig0, val))
        val = np.where((S > 0) & (K > 0), val, np.nan)
    return _out(val)


def black76(F, K, T, sigma, cp, df=1.0):
    """Black-76 value on a forward: df * phi (F N(phi d1) - K N(phi d2)), vectorized (USD)."""
    return _out(np.asarray(df, dtype=float) * np.asarray(price(F, K, T, sigma, 0.0, 0.0, cp)))


# ----------------------------------------------------------------------------
# implied volatility
# ----------------------------------------------------------------------------
def _black_undisc(F: float, K: float, sqrtw: float, phi: float) -> float:
    d1 = (math.log(F / K) + 0.5 * sqrtw * sqrtw) / sqrtw
    d2 = d1 - sqrtw
    return phi * (F * _ncdf(phi * d1) - K * _ncdf(phi * d2))


def _iv_undiscounted(u: float, F: float, K: float, T: float, phi: float,
                     lo: float, hi: float, tol: float) -> float:
    """Implied vol from an UNDISCOUNTED Black-76 price ``u`` (= price / df).

    Steps: (1) reject u outside the no-arbitrage band
    max(phi(F-K),0) < u < (F for calls, K for puts); (2) convert an in-the-money
    price to the equivalent out-of-the-money one by parity
    (u_otm = u - phi(F-K), opposite cp) — removes intrinsic value and its
    cancellation error; (3) Brent on g(s) = ln black(s) - ln u_otm over [lo, hi]
    (log space keeps the root well-scaled from 1e-12 premiums to near the upper
    bound); (4) at most two guarded Newton steps on g to polish to machine
    precision (g'(s) = vega/price; a step is kept only if it stays in the bracket
    and reduces |g|).
    """
    if not all(math.isfinite(x) for x in (u, F, K, T, lo, hi)):
        return math.nan
    if F <= 0 or K <= 0 or T <= 0 or u <= 0 or not (0 < lo < hi):
        return math.nan
    intrinsic = max(phi * (F - K), 0.0)
    upper = F if phi > 0 else K
    if u <= intrinsic or u >= upper:
        return math.nan
    if phi * (F - K) > 0:            # in the money -> parity to the OTM twin
        u_otm = u - phi * (F - K)
        phi_otm = -phi
    else:
        u_otm, phi_otm = u, phi
    if not (u_otm > 0):
        return math.nan
    upper_otm = F if phi_otm > 0 else K
    if u_otm >= upper_otm:
        return math.nan
    sqrtT = math.sqrt(T)
    log_target = math.log(u_otm)

    def g(s: float) -> float:
        return math.log(max(_black_undisc(F, K, s * sqrtT, phi_otm), _TINY)) - log_target

    g_lo, g_hi = g(lo), g(hi)
    if g_lo == 0.0:
        return lo
    if g_hi == 0.0:
        return hi
    if g_lo > 0 or g_hi < 0 or not (math.isfinite(g_lo) and math.isfinite(g_hi)):
        return math.nan              # vol below lo or above hi
    try:
        s = brentq(g, lo, hi, xtol=tol, rtol=4.5 * np.finfo(float).eps, maxiter=200)
    except (ValueError, RuntimeError):
        return math.nan
    # Newton polish in log space (Brent remains the safety net: guarded).
    gs = g(s)
    for _ in range(2):
        if gs == 0.0:
            break
        sqrtw = s * sqrtT
        model = _black_undisc(F, K, sqrtw, phi_otm)
        d1 = (math.log(F / K) + 0.5 * sqrtw * sqrtw) / sqrtw
        vega = F * _INV_SQRT_2PI * math.exp(-0.5 * d1 * d1) * sqrtT
        if not (model > _TINY and vega > 0):
            break
        s_new = s - gs * model / vega
        if not (lo <= s_new <= hi):
            break
        g_new = g(s_new)
        if abs(g_new) >= abs(gs):
            break
        s, gs = s_new, g_new
    return float(s)


def implied_vol(price, S, K, T, r, b, cp, *, lo=1e-4, hi=10.0, tol=1e-10):
    """Implied vol of a generalized-BSM price (decimal), ``nan`` if no solution.

    No-arbitrage band (discounted): call max(S e^{(b-r)T} - K e^{-rT}, 0) < V < S e^{(b-r)T},
    put max(K e^{-rT} - S e^{(b-r)T}, 0) < V < K e^{-rT}. Prices on or outside the
    band, non-finite inputs, T <= 0, or a vol outside [lo, hi] give ``nan``.
    Brent (scipy.optimize.brentq, xtol=tol) on the log of the OTM-equivalent
    undiscounted price, then a guarded Newton polish. Array inputs are
    broadcast and solved element by element.
    """
    if any(np.ndim(v) > 0 for v in (price, S, K, T, r, b)) or (
            not isinstance(cp, str) and np.ndim(cp) > 0):
        phi = cp_sign(cp)
        arrs = np.broadcast_arrays(*(np.asarray(v, dtype=float) for v in (price, S, K, T, r, b, phi)))
        out = np.full(arrs[0].shape, np.nan)
        for idx in np.ndindex(out.shape):
            p_, S_, K_, T_, r_, b_, f_ = (a[idx] for a in arrs)
            out[idx] = implied_vol(p_, S_, K_, T_, r_, b_, f_, lo=lo, hi=hi, tol=tol)
        return out
    try:
        phi = _cp_scalar(cp)
        p_, S_, K_, T_, r_, b_ = (float(v) for v in (price, S, K, T, r, b))
    except (TypeError, ValueError):
        return math.nan
    if not all(math.isfinite(x) for x in (p_, S_, K_, T_, r_, b_)) or T_ <= 0:
        return math.nan
    df = math.exp(-r_ * T_)
    F = S_ * math.exp(b_ * T_)
    return _iv_undiscounted(p_ / df, F, K_, T_, phi, lo, hi, tol)


def implied_vol_black76(price, F, K, T, cp, df=1.0, *, lo=1e-4, hi=10.0, tol=1e-10) -> float:
    """Implied vol of a Black-76 price ``price = df * black(F, K, T, sigma)``; ``nan`` if none."""
    try:
        phi = _cp_scalar(cp)
        p_, F_, K_, T_, df_ = (float(v) for v in (price, F, K, T, df))
    except (TypeError, ValueError):
        return math.nan
    if not (math.isfinite(df_) and df_ > 0 and math.isfinite(p_)):
        return math.nan
    return _iv_undiscounted(p_ / df_, F_, K_, T_, phi, lo, hi, tol)


def implied_vol_vec(prices, F, K, T, cp, df=1.0):
    """Element-wise :func:`implied_vol_black76` over broadcast inputs (robust loop; never raises).

    ``cp`` may be a scalar or an array of 'C'/'P' (or +1/-1). Bad rows -> nan.
    """
    try:
        phi = cp_sign(cp)
    except ValueError:
        phi_list = []
        for c in np.ravel(np.asarray(cp, dtype=object)):
            try:
                phi_list.append(_cp_scalar(c))
            except (ValueError, TypeError):
                phi_list.append(np.nan)
        phi = np.asarray(phi_list, dtype=float).reshape(np.shape(cp))
    arrs = np.broadcast_arrays(*(np.asarray(v, dtype=float) for v in (prices, F, K, T, df, phi)))
    out = np.full(arrs[0].shape, np.nan)
    for idx in np.ndindex(out.shape):
        p_, F_, K_, T_, df_, f_ = (a[idx] for a in arrs)
        if not np.isfinite(f_):
            continue
        try:
            out[idx] = implied_vol_black76(p_, F_, K_, T_, f_, df_)
        except Exception:            # robust > fast: one bad row never kills a chain
            out[idx] = np.nan
    return out


# ----------------------------------------------------------------------------
# Greeks
# ----------------------------------------------------------------------------
def greeks(S, K, T, sigma, r, b, cp) -> dict:
    r"""All Greeks of the generalized BSM model, in desk units (vectorized).

    Notation: phi = +1 call / -1 put, n = standard normal pdf, N = cdf,
    e_b = e^{(b-r)T} (carry factor), DF = e^{-rT}, v = sigma sqrt T.
    "t" is calendar time (time passing), so d/dt = -d/dT.

    ==============  =================================================================  ==========================
    key             formula                                                            unit returned
    ==============  =================================================================  ==========================
    price           phi (S e_b N(phi d1) - K DF N(phi d2))                             USD
    delta           dV/dS = phi e_b N(phi d1)                                          per $1 of S
    gamma           d2V/dS2 = e_b n(d1) / (S v)                                        per $1 per $1
    vega            dV/dsigma = S e_b n(d1) sqrt T                                     USD per 1.00 vol (/100 per vol-pt)
    theta           dV/dt = -S e_b n(d1) sigma/(2 sqrt T)                              USD per year (/365 per day)
                            - phi (b-r) S e_b N(phi d1) - phi r K DF N(phi d2)
    rho             dV/dr with b = r - q moving with r: phi T K DF N(phi d2)           USD per 1.00 rate
    vanna           d2V/dS dsigma = -e_b n(d1) d2 / sigma                              per $1 per 1.00 vol
    volga (vomma)   d2V/dsigma2 = vega d1 d2 / sigma                                   USD per vol^2
    charm           dDelta/dt = -e_b [ n(d1) (b/v - d2/(2T)) + phi (b-r) N(phi d1) ]   per year
    veta            dVega/dt = S e_b n(d1) sqrt T [ r - b + b d1/v - (1 + d1 d2)/(2T) ] USD per vol per year
    speed           dGamma/dS = -Gamma/S (1 + d1/v)                                    per $1^3
    zomma           dGamma/dsigma = Gamma (d1 d2 - 1)/sigma                            per $1^2 per vol
    color           dGamma/dt = Gamma [ r - b + b d1/v + (1 - d1 d2)/(2T) ]            per $1^2 per year
    ultima          dVolga/dsigma = -vega/sigma^2 [ d1 d2 (1 - d1 d2) + d1^2 + d2^2 ]  USD per vol^3
    dual_delta      dV/dK = -phi DF N(phi d2)                                          per $1 of K
    dual_gamma      d2V/dK2 = DF n(d2) / (K v)                                         per $1 per $1 (÷DF = RN density)
    elasticity      lambda = Delta S / V (leverage)                                    dimensionless (nan if V≈0)
    d1, d2          as above                                                           dimensionless
    prob_itm        N(phi d2): risk-neutral P(finish ITM) under the b-forward          probability
    ==============  =================================================================  ==========================

    Notes
    -----
    * Theta/charm/veta/color are calendar-time derivatives per YEAR (divide by 365
      for "per day").
    * Rho is the full rate sensitivity for b = r - q (q fixed): the carry b moves
      one-for-one with r. For Black-76 options on a *fixed* futures price the
      rate sensitivity would instead be -T V.
    * Degenerate inputs (T <= 0 or sigma <= 0): ``price`` is the (discounted)
      intrinsic value; ``delta``, ``dual_delta`` and ``prob_itm`` are the step
      functions; every other key is ``nan``.

    Returns a dict of python floats (scalar inputs) or ndarrays (array inputs).
    """
    phi = cp_sign(cp)
    S, K, T, sigma, r, b, phi = np.broadcast_arrays(
        *(np.asarray(v, dtype=float) for v in (S, K, T, sigma, r, b, phi)))
    with np.errstate(all="ignore"):
        ok = (T > 0) & (sigma > 0) & (S > 0) & (K > 0)
        Tp = np.where(T > 0, T, 1.0)
        sp = np.where(sigma > 0, sigma, 1.0)
        sqT = np.sqrt(Tp)
        v = sp * sqT
        d1 = (np.log(S / K) + (b + 0.5 * sp * sp) * Tp) / v
        d2 = d1 - v
        eb = np.exp((b - r) * Tp)
        df = np.exp(-r * Tp)
        nd1 = np.exp(-0.5 * d1 * d1) * _INV_SQRT_2PI
        nd2 = np.exp(-0.5 * d2 * d2) * _INV_SQRT_2PI
        Nd1 = ndtr(phi * d1)
        Nd2 = ndtr(phi * d2)

        val = np.maximum(phi * (S * eb * Nd1 - K * df * Nd2), 0.0)
        delta = phi * eb * Nd1
        gamma = eb * nd1 / (S * v)
        vega = S * eb * nd1 * sqT
        theta = (-S * eb * nd1 * sp / (2.0 * sqT)
                 - phi * (b - r) * S * eb * Nd1
                 - phi * r * K * df * Nd2)
        rho = phi * Tp * K * df * Nd2
        vanna = -eb * nd1 * d2 / sp
        volga = vega * d1 * d2 / sp
        charm = -eb * (nd1 * (b / v - d2 / (2.0 * Tp)) + phi * (b - r) * Nd1)
        veta = vega * (r - b + b * d1 / v - (1.0 + d1 * d2) / (2.0 * Tp))
        speed = -gamma / S * (1.0 + d1 / v)
        zomma = gamma * (d1 * d2 - 1.0) / sp
        color = gamma * (r - b + b * d1 / v + (1.0 - d1 * d2) / (2.0 * Tp))
        ultima = -vega / (sp * sp) * (d1 * d2 * (1.0 - d1 * d2) + d1 * d1 + d2 * d2)
        dual_delta = -phi * df * Nd2
        dual_gamma = df * nd2 / (K * v)
        elasticity = np.where(val > 1e-12 * np.maximum(S, K), delta * S / val, np.nan)
        prob_itm = Nd2

        # Degenerate (expiry / zero vol): step functions where meaningful, nan elsewhere.
        Tz = np.where(T > 0, T, 0.0)
        eb0 = np.exp((b - r) * Tz)
        df0 = np.exp(-r * Tz)
        fwd0 = S * np.exp(b * Tz)
        itm0 = (phi * (fwd0 - K) > 0).astype(float)
        p0 = np.where(T <= 0, np.maximum(phi * (S - K), 0.0), df0 * np.maximum(phi * (fwd0 - K), 0.0))
        valid_sk = (S > 0) & (K > 0)
        out = {
            "price": np.where(ok, val, np.where(valid_sk, p0, np.nan)),
            "delta": np.where(ok, delta, np.where(valid_sk, phi * eb0 * itm0, np.nan)),
            "gamma": gamma, "vega": vega, "theta": theta, "rho": rho,
            "vanna": vanna, "volga": volga, "charm": charm, "veta": veta,
            "speed": speed, "zomma": zomma, "color": color, "ultima": ultima,
            "dual_delta": np.where(ok, dual_delta, np.where(valid_sk, -phi * df0 * itm0, np.nan)),
            "dual_gamma": dual_gamma, "elasticity": elasticity, "d1": d1, "d2": d2,
            "prob_itm": np.where(ok, prob_itm, np.where(valid_sk, itm0, np.nan)),
        }
        keep_when_degenerate = {"price", "delta", "dual_delta", "prob_itm"}
        for key in GREEK_KEYS:
            if key not in keep_when_degenerate:
                out[key] = np.where(ok, out[key], np.nan)
    return {key: _out(out[key]) for key in GREEK_KEYS}


# ----------------------------------------------------------------------------
# delta conventions
# ----------------------------------------------------------------------------
def strike_from_delta(delta, F, T, sigma, cp, df=1.0):
    """Strike with a given FORWARD (undiscounted) Black delta, vectorized.

    Forward delta: call N(d1) in (0, 1); put N(d1) - 1 in (-1, 0). For puts a
    positive input is read as its magnitude (0.25 with cp='P' == -0.25).
    Inverting d1 = (ln(F/K) + sigma^2 T/2)/(sigma sqrt T):

        K = F exp(-d1 sigma sqrt T + sigma^2 T / 2),  d1 = N^{-1}(delta_call)

    where delta_call = delta (calls) or 1 - |delta| (puts). ``df`` does not enter
    an undiscounted delta; it is accepted for signature symmetry only.
    Out-of-range deltas or degenerate inputs -> nan.
    """
    phi = cp_sign(cp)
    delta, F, T, sigma, phi = np.broadcast_arrays(
        *(np.asarray(v, dtype=float) for v in (delta, F, T, sigma, phi)))
    with np.errstate(all="ignore"):
        dc = np.where(phi > 0, delta, 1.0 - np.abs(delta))
        valid = (dc > 0) & (dc < 1) & (F > 0) & (T > 0) & (sigma > 0)
        v = sigma * np.sqrt(np.where(T > 0, T, 1.0))
        d1 = ndtri(np.where(valid, dc, 0.5))
        K = F * np.exp(-d1 * v + 0.5 * v * v)
        K = np.where(valid, K, np.nan)
    return _out(K)


def inverse_delta(F, K, T, sigma, cp):
    """Premium-adjusted forward delta of a coin-margined (inverse, Deribit-style) option.

        delta_inv = delta_fwd - V_usd / F,   delta_fwd = N(d1) (call) or N(d1) - 1 (put)

    with V_usd the undiscounted Black-76 USD value (r = 0 as on Deribit).

    Derivation: an inverse option is worth V_c = V_usd / F coins. The holder
    keeps score in coin, so their P&L is dV_c = d(V_usd/F) =
    (N(d1) - V_usd/F) dF / F (to first order, using dV_usd/dF = delta_fwd). A
    USD-linear position of x coins earns x dF USD = x dF/F coins, so the
    option behaves like x = delta_fwd - V_usd/F coins: the premium itself is held
    in coin and carries delta V_c. This is the delta Deribit quotes as
    "premium-adjusted". For calls it is NOT monotone in K: deep ITM it falls
    back toward K/F, because most of the value is coin you already hold.
    """
    phi = cp_sign(cp)
    F_, K_, T_, s_ = (np.asarray(v, dtype=float) for v in (F, K, T, sigma))
    d1, _ = d1_d2(F_, K_, T_, s_, 0.0)
    with np.errstate(all="ignore"):
        delta_fwd = np.where(np.asarray(phi) > 0, ndtr(d1), ndtr(d1) - 1.0)
        v_usd = np.asarray(price(F_, K_, T_, s_, 0.0, 0.0, phi))
        out = delta_fwd - v_usd / F_
    return _out(out)
