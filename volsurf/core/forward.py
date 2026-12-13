"""Implied forward and discount factor from put-call parity (listed equity/ETF chains).

European put-call parity at one expiry::

    C(K) - P(K) = df * (F - K)        (all prices in USD, df = e^{-rT})

so (C - P) is linear in K with slope -df and intercept df*F. A weighted
least-squares line through the near-the-money pairs gives both, model-free:
no dividend forecast and no rate curve needed — the market's own forward
(spot carry net of expected dividends / borrow) and its funding rate.

US listed options are American. Early exercise breaks parity mostly for deep
in-the-money options; we only use the strikes nearest the money (where C ~ P),
so the bias is small, and a single robust trimming pass removes the quotes
that are stale or crossed.
"""

from __future__ import annotations

import math

import numpy as np

__all__ = ["implied_forward"]

#: strikes nearest the C~P crossing used in the regression
N_NEAR = 12
#: robust trimming threshold, in robust standard deviations
TRIM_Z = 3.5


def _wls_line(K, y, wt):
    """Weighted LS y = alpha + beta*K. Returns (alpha, beta) or None if degenerate."""
    sw = wt.sum()
    if sw <= 0 or K.size < 2:
        return None
    kb = (wt * K).sum() / sw
    yb = (wt * y).sum() / sw
    sxx = (wt * (K - kb) ** 2).sum()
    if not (sxx > 0):
        return None
    beta = (wt * (K - kb) * (y - yb)).sum() / sxx
    alpha = yb - beta * kb
    return float(alpha), float(beta)


def _crossing_strike(K, y, spot):
    """Strike where C - P changes sign (linear interpolation); falls back to min |C-P| or spot."""
    order = np.argsort(K)
    Ks, ys = K[order], y[order]
    s = np.sign(ys)
    idx = np.nonzero(s[:-1] * s[1:] < 0)[0]
    if idx.size:
        # several sign changes (noise): take the one nearest spot (or the median one)
        if spot is not None and math.isfinite(spot):
            j = idx[np.argmin(np.abs(Ks[idx] - spot))]
        else:
            j = idx[idx.size // 2]
        k0, k1, y0, y1 = Ks[j], Ks[j + 1], ys[j], ys[j + 1]
        return float(k0 + (k1 - k0) * y0 / (y0 - y1))
    zero = np.nonzero(ys == 0)[0]
    if zero.size:
        return float(Ks[zero[0]])
    if spot is not None and math.isfinite(spot) and spot > 0:
        return float(spot)
    return float(Ks[np.argmin(np.abs(ys))])


def implied_forward(strikes, call_mids, put_mids, T, spot, *, call_spreads=None, put_spreads=None,
                    rate_fallback=0.04, fixed_rate=None) -> dict:
    """Forward F and discount factor df for one expiry from put-call parity.

    Parameters
    ----------
    strikes, call_mids, put_mids : arrays (USD), one entry per strike; non-finite
        or non-positive mids mean "side not quoted".
    T : years to expiry (> 0). spot : current underlying price (USD), used only
        to break ties / as a last-resort anchor (may be None).
    call_spreads, put_spreads : optional bid-ask widths (USD). The residual of
        C - P is weighted by 1/(spread_C + spread_P) (i.e. LS weights
        1/spread^2, inverse variance if quote noise ~ spread), with the spread
        floored at 10 % of the median so one ultra-tight quote cannot dominate.
    rate_fallback : flat rate used when parity cannot pin df.
    fixed_rate : if given, skip the regression for df altogether: df =
        exp(-fixed_rate T) and only F is solved (the "pcp_fixed_rate" branch).
        Use this for AMERICAN chains: the early-exercise premium of in-the-money
        puts grows with K, steepens the C - P line and biases the regression df
        upward (implied rates come out too low, even negative, at long T).

    Method
    ------
    1. Pairs with both sides quoted; locate the strike K* where C - P crosses 0.
    2. Keep the ``N_NEAR`` (12) strikes nearest K*; WLS of (C-P) on K:
       slope = -df, intercept = df*F.
    3. One trimming pass: drop |residual| > 3.5 robust sigmas (MAD of
       spread-normalized residuals), refit if >= 3 pairs remain.
    4. Accept if df in [exp(-0.15 T), exp(0.03 T)] and F > 0 ("pcp").
       Otherwise (or with < 3 pairs) fix df = exp(-rate_fallback T) and take
       F = weighted median of K + (C-P)/df over the near pairs
       ("pcp_fixed_rate"). With no pairs at all, F = spot*exp(rate_fallback T)
       ("spot_carry", no-dividend assumption); without spot either, nan
       ("failed").

    Returns
    -------
    {"F", "df", "r_implied" (= -ln(df)/T; equals rate_fallback when fixed),
     "method", "n_pairs" (pairs used in the final estimate),
     "n_trimmed", "resid_rmse" (USD, of C-P around the fitted line)}
    """
    T = float(T)
    spot_f = float(spot) if spot is not None and np.isfinite(spot) else None
    out = {"F": math.nan, "df": math.nan, "r_implied": math.nan, "method": "failed",
           "n_pairs": 0, "n_trimmed": 0, "resid_rmse": math.nan}
    if not (math.isfinite(T) and T > 0):
        return out
    if fixed_rate is not None and math.isfinite(float(fixed_rate)):
        rate_fallback = float(fixed_rate)
    df_fb = math.exp(-rate_fallback * T)
    try:
        K = np.asarray(strikes, dtype=float).ravel()
        C = np.asarray(call_mids, dtype=float).ravel()
        P = np.asarray(put_mids, dtype=float).ravel()
        n = K.size
        sc = np.full(n, np.nan) if call_spreads is None else np.asarray(call_spreads, dtype=float).ravel()
        sp = np.full(n, np.nan) if put_spreads is None else np.asarray(put_spreads, dtype=float).ravel()
        if not (C.size == n and P.size == n and sc.size == n and sp.size == n):
            raise ValueError("array length mismatch")
    except Exception:
        K = C = P = sc = sp = np.zeros(0)
    ok = np.isfinite(K) & (K > 0) & np.isfinite(C) & (C > 0) & np.isfinite(P) & (P > 0)
    K, C, P, sc, sp = K[ok], C[ok], P[ok], sc[ok], sp[ok]

    def fallback_no_pairs():
        res = dict(out)
        if spot_f is not None and spot_f > 0:
            res.update(F=spot_f / df_fb, df=df_fb, r_implied=rate_fallback, method="spot_carry")
        return res

    if K.size == 0:
        return fallback_no_pairs()
    # collapse duplicate strikes (keep the tightest pair)
    spread = sc + sp
    order = np.lexsort((np.where(np.isfinite(spread), spread, np.inf), K))
    K, C, P, spread = K[order], C[order], P[order], spread[order]
    first = np.concatenate(([True], np.diff(K) > 0))
    K, C, P, spread = K[first], C[first], P[first], spread[first]

    y = C - P
    if np.any(np.isfinite(spread) & (spread > 0)):
        med = float(np.median(spread[np.isfinite(spread) & (spread > 0)]))
        s_eff = np.where(np.isfinite(spread) & (spread > 0), spread, med)
        s_eff = np.maximum(s_eff, 0.1 * med)
    else:
        s_eff = np.ones_like(K)
    wt_all = 1.0 / s_eff ** 2

    k_star = _crossing_strike(K, y, spot_f)
    near = np.argsort(np.abs(K - k_star))[:N_NEAR]
    Kn, yn, wn, sn = K[near], y[near], wt_all[near], s_eff[near]

    method, n_trim, used = None, 0, Kn.size
    F_hat = df_hat = math.nan
    resid_rmse = math.nan
    if Kn.size >= 3 and fixed_rate is None:
        line = _wls_line(Kn, yn, wn)
        if line is not None:
            alpha, beta = line
            res = (yn - (alpha + beta * Kn)) / sn
            mad = float(np.median(np.abs(res - np.median(res))))
            scale = 1.4826 * mad if mad > 0 else float(np.std(res)) or 1.0
            keep = np.abs(res - np.median(res)) <= TRIM_Z * scale
            if keep.sum() >= 3 and (~keep).any():
                line2 = _wls_line(Kn[keep], yn[keep], wn[keep])
                if line2 is not None:
                    alpha, beta = line2
                    n_trim = int((~keep).sum())
                    Kn, yn, wn, sn = Kn[keep], yn[keep], wn[keep], sn[keep]
            df_hat = -beta
            F_hat = alpha / df_hat if df_hat != 0 else math.nan
            used = Kn.size
            lo_df, hi_df = math.exp(-0.15 * T), math.exp(0.03 * T)
            if math.isfinite(F_hat) and F_hat > 0 and lo_df <= df_hat <= hi_df:
                method = "pcp"
                r = (yn - (alpha + beta * Kn))
                resid_rmse = float(math.sqrt(np.average(r * r, weights=wn)))
    if method is None:
        # fixed rate: each pair gives F_i = K_i + (C_i - P_i)/df ; robust weighted median
        df_hat = df_fb
        Fi = Kn + yn / df_hat
        order = np.argsort(Fi)
        cw = np.cumsum(wn[order])
        F_hat = float(Fi[order][np.searchsorted(cw, 0.5 * cw[-1])])
        if not (math.isfinite(F_hat) and F_hat > 0):
            return fallback_no_pairs()
        method = "pcp_fixed_rate"
        used = Kn.size
        r = yn - df_hat * (F_hat - Kn)
        resid_rmse = float(math.sqrt(np.average(r * r, weights=wn)))
    return {"F": float(F_hat), "df": float(df_hat), "r_implied": float(-math.log(df_hat) / T),
            "method": method, "n_pairs": int(used), "n_trimmed": int(n_trim),
            "resid_rmse": resid_rmse}
