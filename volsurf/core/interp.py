"""Across-expiry interpolation and delta <-> log-moneyness on a fitted smile.

Interpolation is LINEAR IN TOTAL VARIANCE w = sigma^2 T at fixed log-moneyness
k = ln(K/F): if each input slice is free of calendar arbitrage (w increasing
in T at every k), the interpolant is too. Extrapolation keeps implied vol flat
(w proportional to T) before the first and after the last expiry.

Deltas are FORWARD (undiscounted, not premium-adjusted) Black deltas:
call N(d1), put N(d1) - 1, with d1 = -k/sqrt(w) + sqrt(w)/2.
"""

from __future__ import annotations

import math

import numpy as np
from scipy.optimize import brentq
from scipy.special import ndtr, ndtri

from .black import cp_sign
from .svi import _as_float_array, _local_quote_estimate, as_svi_params, market_atm, svi_w

__all__ = ["total_variance_interp", "constant_maturity", "constant_maturity_delta",
           "delta_to_k", "k_to_delta", "market_vol_at_delta", "market_pillars", "pillar_tolerance",
           "constant_maturity_vol"]

_K_MAX = 25.0   # widest |k| searched when solving for a delta


def total_variance_interp(T_target, Ts, w_at_k) -> float:
    """Total variance at ``T_target`` (years) by linear interpolation in T.

    ``Ts`` (years) and ``w_at_k`` (total variances at one fixed k) are
    matched arrays in any order; non-finite pairs, T <= 0 and w < 0 are dropped.
    Outside [min T, max T] the nearest slice's implied vol is held flat
    (w = w_edge * T_target / T_edge). Returns nan if nothing usable.
    """
    try:
        Tt = float(T_target)
        Ts = np.asarray(Ts, dtype=float).ravel()
        ws = np.asarray(w_at_k, dtype=float).ravel()
    except (TypeError, ValueError):
        return math.nan
    if not (math.isfinite(Tt) and Tt >= 0) or Ts.size != ws.size:
        return math.nan
    ok = np.isfinite(Ts) & np.isfinite(ws) & (Ts > 0) & (ws >= 0)
    Ts, ws = Ts[ok], ws[ok]
    if Ts.size == 0:
        return math.nan
    order = np.argsort(Ts, kind="stable")
    Ts, ws = Ts[order], ws[order]
    # duplicate expiries: average them
    if np.any(np.diff(Ts) == 0):
        uT, inv = np.unique(Ts, return_inverse=True)
        ws = np.bincount(inv, weights=ws) / np.bincount(inv)
        Ts = uT
    if Tt <= Ts[0]:
        return float(ws[0] * Tt / Ts[0])
    if Tt >= Ts[-1]:
        return float(ws[-1] * Tt / Ts[-1])
    return float(np.interp(Tt, Ts, ws))


def constant_maturity_vol(T_target, Ts, vols) -> float:
    """Implied vol at ``T_target`` from per-expiry vols at one fixed pillar (ATM, or
    a fixed delta): linear in total variance ``vol^2 T``, flat-vol extrapolation
    (:func:`total_variance_interp`). For headline pillars that are not a single
    SVI evaluation (e.g. :func:`market_pillars` ``headline`` values)."""
    try:
        Ts = np.asarray(Ts, dtype=float).ravel()
        v = np.asarray(vols, dtype=float).ravel()
        Tt = float(T_target)
    except (TypeError, ValueError):
        return math.nan
    if Ts.size != v.size or not (math.isfinite(Tt) and Tt > 0):
        return math.nan
    w = total_variance_interp(Tt, Ts, np.where(v > 0, v * v * Ts, np.nan))
    return float(math.sqrt(w / Tt)) if math.isfinite(w) and w >= 0 else math.nan


def _slices(slices):
    """Normalize slices to a list of (T, SVIParams); accepts (T, params) pairs or
    dicts with "T" and "svi"/"params"; silently drops malformed / non-finite ones."""
    out = []
    for item in slices or []:
        try:
            if isinstance(item, dict):
                T = float(item["T"])
                p = as_svi_params(item.get("svi", item.get("params")))
            else:
                T, p = float(item[0]), as_svi_params(item[1])
        except Exception:
            continue
        if math.isfinite(T) and T > 0 and p.is_finite():
            out.append((T, p))
    return out


def constant_maturity(T_target, slices, k=0.0) -> float:
    """Implied vol (decimal) at maturity ``T_target`` (years) and log-moneyness ``k``.

    ``slices``: list of (T, SVIParams) (or dicts, see ``_slices``). Each slice's
    total variance at k is interpolated linearly in T (flat-vol extrapolation),
    then converted back to vol. E.g. 30-day ATM vol:
    ``constant_maturity(30/365, slices, 0.0)``.
    """
    sl = _slices(slices)
    try:
        Tt = float(T_target)
    except (TypeError, ValueError):
        return math.nan
    if not sl or not (math.isfinite(Tt) and Tt > 0):
        return math.nan
    Ts = [T for T, _ in sl]
    ws = [float(svi_w(float(k), p)) for _, p in sl]
    w = total_variance_interp(Tt, Ts, ws)
    return float(math.sqrt(w / Tt)) if math.isfinite(w) and w >= 0 else math.nan


def k_to_delta(k, T, slice_params, cp="C"):
    """Forward Black delta at log-moneyness ``k`` on the slice: N(d1) for calls,
    N(d1)-1 for puts, d1 = -k/sqrt(w(k)) + sqrt(w(k))/2. Vectorized over k;
    ``cp`` is a scalar 'C'/'P' or +1/-1. ``T`` is accepted for API symmetry."""
    p = as_svi_params(slice_params)
    kk = np.asarray(k, dtype=float)
    w = np.asarray(svi_w(kk, p), dtype=float)
    with np.errstate(all="ignore"):
        sw = np.sqrt(np.where(w > 0, w, np.nan))
        d1 = -kk / sw + 0.5 * sw
        dc = ndtr(d1)
    out = dc if cp_sign(cp) > 0 else dc - 1.0
    return float(out) if np.ndim(out) == 0 else out


def _call_delta_target(delta, cp) -> float:
    d = float(delta)
    if d < 0:                       # a put delta, whatever cp says
        return 1.0 + d
    if cp_sign(cp) < 0:
        return 1.0 - d              # put delta given as a magnitude
    return d


def delta_to_k(delta, T, slice_params, cp="C") -> float:
    """Log-moneyness k = ln(K/F) at which the fitted smile has the given forward delta.

    Solves N(d1(k)) = delta_call with d1(k) = -k/sqrt(w(k)) + sqrt(w(k))/2 and
    w(k) the SVI total variance (the strike's own vol enters d1, so this is
    the smile-consistent "fixed point", not a flat-vol inversion).
    Put deltas: negative values (e.g. -0.25) are converted with
    delta_call = 1 + delta; with cp='P' a positive value is read as the
    magnitude (0.25 -> -0.25). So 25-delta put == 75-delta call.

    Root finding: brentq on k, bracketed by expanding outward from the
    flat-ATM-vol guess k0 = -sqrt(w0) N^{-1}(delta_call) + w0/2 until the sign
    changes (|k| <= 25). Returns nan if delta_call is not in (0, 1), the slice
    is invalid, or no bracket is found. ``T`` is accepted for API symmetry
    (SVI works in total variance, which already embeds T).
    """
    try:
        p = as_svi_params(slice_params)
        dc = _call_delta_target(delta, cp)
    except Exception:
        return math.nan
    if not (p.is_finite() and 0.0 < dc < 1.0):
        return math.nan

    def f(kk: float) -> float:
        w = float(svi_w(kk, p))
        if not (w > 0):
            return math.nan
        sw = math.sqrt(w)
        return float(ndtr(-kk / sw + 0.5 * sw)) - dc

    w0 = float(svi_w(0.0, p))
    if not (w0 > 0):
        return math.nan
    k0 = -math.sqrt(w0) * float(ndtri(dc)) + 0.5 * w0
    k0 = min(max(k0, -_K_MAX), _K_MAX)
    f0 = f(k0)
    if not math.isfinite(f0):
        return math.nan
    if f0 == 0.0:
        return float(k0)
    # f is (for any sane smile) decreasing in k: f0 > 0 -> root to the right.
    direction = 1.0 if f0 > 0 else -1.0
    step = max(0.05, 0.5 * math.sqrt(w0))
    a, fa = k0, f0
    for _ in range(80):
        b = min(max(a + direction * step, -_K_MAX), _K_MAX)
        fb = f(b)
        if not math.isfinite(fb):
            break
        if fa * fb <= 0:
            lo, hi = (a, b) if a < b else (b, a)
            try:
                return float(brentq(f, lo, hi, xtol=1e-13, rtol=1e-13, maxiter=200))
            except (ValueError, RuntimeError):
                return math.nan
        if b in (-_K_MAX, _K_MAX):
            break
        a, fa = b, fb
        step *= 1.6
    return math.nan


def constant_maturity_delta(T_target, slices, delta, cp="C") -> float:
    """Implied vol at maturity ``T_target`` for a fixed forward delta.

    For each slice: k_i = delta_to_k(delta, T_i, p_i), w_i = w_i(k_i); then
    linear interpolation of w in T (flat-vol extrapolation) and back to vol.
    Useful for constant-maturity 25-delta risk reversals / butterflies.
    """
    sl = _slices(slices)
    try:
        Tt = float(T_target)
    except (TypeError, ValueError):
        return math.nan
    if not sl or not (math.isfinite(Tt) and Tt > 0):
        return math.nan
    Ts, ws = [], []
    for T, p in sl:
        kk = delta_to_k(delta, T, p, cp)
        if math.isfinite(kk):
            Ts.append(T)
            ws.append(float(svi_w(kk, p)))
    if not Ts:
        return math.nan
    w = total_variance_interp(Tt, Ts, ws)
    return float(math.sqrt(w / Tt)) if math.isfinite(w) and w >= 0 else math.nan


# ----------------------------------------------------------------------------
# model-free smile pillars (read off the quotes, no smile model)
# ----------------------------------------------------------------------------
def market_vol_at_delta(k, iv, T, delta, cp="C", bid_iv=None, ask_iv=None, *, n_near: int = 6) -> dict:
    """Model-free implied vol at a forward delta, read off the quotes.

    Each quote's forward CALL delta is computed with its own vol,
    N(d1), d1 = -k/(iv sqrt T) + iv sqrt(T)/2 (put deltas are call delta - 1,
    so the 25-delta put is the 0.75 call-delta point; conventions as
    :func:`delta_to_k`). The vol at the target is a local estimate in delta
    space from the ``n_near`` nearest quotes (weighted quadratic guarded by the
    linear interpolation between the two quotes bracketing the target; see
    ``core.svi._local_quote_estimate``). This is how a desk reads the 25-delta
    pillars off a screen; SVI is not involved, so its shape limits do not leak
    into risk reversals and butterflies.

    Returns {"iv", "half_spread", "n", "method", "bracketed", "k" (log-moneyness
    at the target, linear between the bracketing quotes; nan if not
    bracketed)}. Not bracketed (the target lies beyond the last quote) ->
    method "nearest" and ``bracketed`` False: callers should then prefer a
    fitted smile.
    """
    nan_out = {"iv": math.nan, "half_spread": math.nan, "n": 0, "method": "none", "bracketed": False,
               "k": math.nan}
    try:
        dc = _call_delta_target(delta, cp)
        T = float(T)
        k = np.asarray(k, dtype=float).ravel()
        iv = np.asarray(iv, dtype=float).ravel()
        if iv.shape != k.shape:
            raise ValueError("shape mismatch")
        bid, ask = _as_float_array(bid_iv, k.shape), _as_float_array(ask_iv, k.shape)
    except Exception:  # noqa: BLE001
        return nan_out
    if not (0.0 < dc < 1.0 and math.isfinite(T) and T > 0):
        return nan_out
    with np.errstate(all="ignore"):
        sd = iv * math.sqrt(T)
        dcall = ndtr(-k / sd + 0.5 * sd)
    spr = np.where(np.isfinite(bid) & np.isfinite(ask) & (ask >= bid), ask - bid, np.nan)
    out = _local_quote_estimate(dcall, iv, spr, dc, n_near)
    out["k"] = math.nan
    if out["bracketed"]:
        ok = np.isfinite(dcall) & np.isfinite(k) & np.isfinite(iv) & (iv > 0)
        x, kk = dcall[ok] - dc, k[ok]
        lo, hi = x <= 0, x >= 0
        iL = int(np.flatnonzero(lo)[np.argmax(x[lo])])
        iR = int(np.flatnonzero(hi)[np.argmin(x[hi])])
        t = 0.0 if x[iR] == x[iL] else (0.0 - x[iL]) / (x[iR] - x[iL])
        out["k"] = float(kk[iL] + t * (kk[iR] - kk[iL]))
    return out


PILLAR_SE_MULT = 2.0      # a fitted pillar further than this many standard errors from the quotes ...
PILLAR_TOL_FLOOR = 2e-4   # ... (but never closer than 0.02 vol pt) is pulled back to them


def pillar_tolerance(mkt: dict) -> float:
    """How far a fitted-smile pillar may sit from the model-free one before the
    quotes overrule it: min(half-spread, max(2 standard errors, 0.02 vol pt)).
    On a smooth, tight, dense chain this is a few hundredths of a vol point; on
    a thin, noisy one it is the half-spread (the fit is the better smoother
    there). nan if the pillar is not bracketed by quotes."""
    if not mkt.get("bracketed"):
        return math.nan
    hs, se = mkt.get("half_spread", math.nan), mkt.get("se", math.nan)
    stat = max(PILLAR_SE_MULT * se, PILLAR_TOL_FLOOR) if math.isfinite(se) else math.nan
    cands = [x for x in (hs, stat) if math.isfinite(x)]
    return min(cands) if cands else math.nan


def _reconcile(fitted: float, mkt: dict) -> tuple[float, str]:
    """Clamp a fitted pillar into model-free value +- pillar_tolerance; (value, source)."""
    tol = pillar_tolerance(mkt)
    if not (math.isfinite(tol) and math.isfinite(mkt.get("iv", math.nan))):
        return fitted, "fit"
    if not math.isfinite(fitted):
        return float(mkt["iv"]), "market"
    lo, hi = mkt["iv"] - tol, mkt["iv"] + tol
    if fitted < lo:
        return float(lo), "market"
    if fitted > hi:
        return float(hi), "market"
    return float(fitted), "fit"


def market_pillars(k, iv, T, bid_iv=None, ask_iv=None, *, deltas=(0.25, 0.10), svi=None) -> dict:
    """Model-free smile pillars of one expiry: ATM (:func:`core.svi.market_atm`)
    and, for each delta d in ``deltas``, the d-call and d-put vols
    (:func:`market_vol_at_delta`), risk reversal and butterfly:
    ``rr = iv_c - iv_p``, ``bf = (iv_c + iv_p)/2 - atm_iv``.

    Returns {"atm_iv", "atm_half_spread", "atm_band", "atm": <market_atm dict>,
    and per d (as an integer percent, e.g. 25): "iv25c", "iv25p", "rr25",
    "bf25", "c25"/"p25": <market_vol_at_delta dicts>}. A pillar that is not
    bracketed by quotes is nan (as are the rr/bf that need it).

    ``svi`` (fitted SVIParams of the slice, optional) adds ``"headline"``: the
    pillars a desk would publish — each fitted pillar (SVI at k = 0 and at the
    smile-consistent d-deltas) clamped into model-free value +-
    :func:`pillar_tolerance`, then rr/bf from those — plus ``"source"`` per
    pillar ("fit" | "market"). Raw SVI is a 5-parameter curve: on tight, dense
    chains (SPY, QQQ, NVDA, BTC) it sits ~0.5 vol pt under the quoted ATM and
    its 25-delta butterfly is about twice the market's; there the quotes win.
    On thin, noisy chains the fit stays (it is the better smoother), and where
    no quote brackets a pillar the fit is used as is.
    """
    atm = market_atm(k, iv, bid_iv, ask_iv)
    a = atm["iv"] if atm["bracketed"] else math.nan
    out = {"atm_iv": a, "atm_half_spread": atm["half_spread"] if atm["bracketed"] else math.nan,
           "atm_band": atm["band"], "atm": atm}
    for d in deltas:
        tag = int(round(100 * float(d)))
        c = market_vol_at_delta(k, iv, T, float(d), "C", bid_iv, ask_iv)
        p = market_vol_at_delta(k, iv, T, -float(d), "P", bid_iv, ask_iv)
        vc = c["iv"] if c["bracketed"] else math.nan
        vp = p["iv"] if p["bracketed"] else math.nan
        out[f"iv{tag}c"], out[f"iv{tag}p"] = vc, vp
        out[f"rr{tag}"] = vc - vp
        out[f"bf{tag}"] = 0.5 * (vc + vp) - a
        out[f"c{tag}"], out[f"p{tag}"] = c, p
    if svi is not None:
        try:
            ps = as_svi_params(svi)
            T = float(T)
            fit_atm = float(np.sqrt(max(float(svi_w(0.0, ps)), 0.0) / T)) if T > 0 else math.nan
        except Exception:  # noqa: BLE001
            ps, fit_atm = None, math.nan
        head, src = {}, {}
        head["atm_iv"], src["atm_iv"] = _reconcile(fit_atm, atm)
        for d in deltas:
            tag = int(round(100 * float(d)))
            for side, dd in (("c", float(d)), ("p", -float(d))):
                kk = delta_to_k(dd, T, ps, "C" if dd > 0 else "P") if ps is not None else math.nan
                fv = float(np.sqrt(max(float(svi_w(kk, ps)), 0.0) / T)) if math.isfinite(kk) else math.nan
                key = f"iv{tag}{side}"
                head[key], src[key] = _reconcile(fv, out[f"{side}{tag}"])
            head[f"rr{tag}"] = head[f"iv{tag}c"] - head[f"iv{tag}p"]
            head[f"bf{tag}"] = 0.5 * (head[f"iv{tag}c"] + head[f"iv{tag}p"]) - head["atm_iv"]
        out["headline"], out["source"] = head, src
    return out
