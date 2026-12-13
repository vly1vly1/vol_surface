"""Raw SVI smiles: calibration, static-arbitrage diagnostics, risk-neutral density.

Raw SVI (Gatheral 2004) for one expiry, in total implied variance::

    w(k) = a + b ( rho (k - m) + sqrt((k - m)^2 + s^2) ),   k = ln(K/F),  w = sigma_imp^2 T

Parameters (``SVIParams``): ``a`` level, ``b`` wing angle (b >= 0), ``rho`` skew
(|rho| < 1), ``m`` horizontal shift, ``sigma`` (= s above) ATM curvature (> 0).
Constraints enforced by the fit::

    b >= 0,  |rho| < 1,  s > 0,
    a + b s sqrt(1 - rho^2) >= 0          (min total variance non-negative)
    b (1 + |rho|) <= 2                    (Roger Lee's moment bound on wing slopes)

Calibration (``fit_svi``) — Zeller–Mrazek / Zeliade quasi-explicit method:
for fixed (m, s) put y = (k - m)/s; then
``w = a + u (sqrt(y^2+1) - y)/2 + v (sqrt(y^2+1) + y)/2`` with
``u = b s (1 - rho)`` (left-wing slope * s) and ``v = b s (1 + rho)``
(right-wing slope * s). That is LINEAR in (a, u, v), and Lee's bound plus
|rho| <= 1, b >= 0 become simple boxes ``0 <= u, v <= 2 s``. The inner problem
is a 3-variable box-constrained weighted least squares solved exactly by
enumerating the 9 active-set faces (convex QP: the best feasible KKT candidate
is the global optimum). The outer 2-D problem over (m, log s) is a coarse grid
followed by bounded Nelder–Mead from the best few seeds. A final polish
optimizes all 5 raw parameters with SLSQP directly on the weighted IV error,
under the exact (nonlinear) constraints, and is kept only if it improves the
fit while staying feasible.

Weights are in IV space; variance-space residuals are rescaled by
1/(2 sigma T)^2 (since dw = 2 sigma T dsigma) so the linear stage approximates
the IV least-squares objective.

ATM band (``fit_svi(..., atm_band=(lo, hi))``): raw SVI is a 5-parameter
curve, and on tight, richly quoted smiles (SPY/QQQ, NVDA, BTC) the
least-squares optimum trades the at-the-money level against the wings: the
residual is one-signed near k = 0, the fit sits BELOW the quoted ATM bid
(about -0.5 vol pt on SPY with a 0.27 vol-pt spread), and every headline
number built on sigma(k=0) inherits it (ATM, BF = wings - ATM). The band is a
hard constraint lo <= sigma_SVI(0) <= hi, typically the bid/ask of a virtual
ATM quote from :func:`market_atm`. It stays exact in the quasi-explicit stage
because w(0) is LINEAR in (a, u, v): for fixed (m, s) the box-constrained
optimum either already lies in the band or lies on the violated edge (one
linear inequality on a convex QP), so the inner solve just pins w(0) at that
edge and eliminates ``a``. The SLSQP polish carries the band as two more
inequality constraints.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass

import numpy as np
from scipy.optimize import brentq, minimize
from scipy.special import ndtr

__all__ = [
    "SVIParams", "svi_w", "svi_w_derivs", "svi_iv", "fit_svi", "g_function",
    "butterfly_check", "calendar_check", "density_from_svi", "as_svi_params",
    "market_atm", "atm_band_violation",
]

_EPS_CONS = 1e-12          # feasibility tolerance on constraints
_RHO_MAX = 0.999           # |rho| < 1 strictly
_INV_SQRT_2PI = 1.0 / math.sqrt(2.0 * math.pi)


@dataclass
class SVIParams:
    """Raw-SVI parameters of one slice (total-variance units; ``sigma`` is SVI's s, not a vol)."""
    a: float
    b: float
    rho: float
    m: float
    sigma: float

    def to_dict(self) -> dict:
        return {k: float(v) for k, v in asdict(self).items()}

    def is_finite(self) -> bool:
        return all(math.isfinite(float(x)) for x in (self.a, self.b, self.rho, self.m, self.sigma))


def as_svi_params(p) -> SVIParams:
    """Accept an SVIParams, a dict with keys a,b,rho,m,sigma, or a 5-sequence."""
    if isinstance(p, SVIParams):
        return p
    if isinstance(p, dict):
        return SVIParams(float(p["a"]), float(p["b"]), float(p["rho"]), float(p["m"]), float(p["sigma"]))
    a, b, rho, m, s = (float(x) for x in p)
    return SVIParams(a, b, rho, m, s)


# ----------------------------------------------------------------------------
# smile evaluation
# ----------------------------------------------------------------------------
def svi_w(k, p) -> np.ndarray:
    """Total implied variance w(k) = a + b(rho(k-m) + sqrt((k-m)^2 + s^2)), vectorized."""
    p = as_svi_params(p)
    x = np.asarray(k, dtype=float) - p.m
    return p.a + p.b * (p.rho * x + np.sqrt(x * x + p.sigma * p.sigma))


def svi_w_derivs(k, p) -> tuple:
    """(w, w', w'') with respect to k: w' = b(rho + x/R), w'' = b s^2 / R^3, x = k-m, R = sqrt(x^2+s^2)."""
    p = as_svi_params(p)
    x = np.asarray(k, dtype=float) - p.m
    R = np.sqrt(x * x + p.sigma * p.sigma)
    w = p.a + p.b * (p.rho * x + R)
    with np.errstate(all="ignore"):
        w1 = p.b * (p.rho + x / R)
        w2 = p.b * p.sigma * p.sigma / (R * R * R)
    return w, w1, w2


def svi_iv(k, T, p) -> np.ndarray:
    """Implied vol sqrt(w(k)/T) (decimal); nan where w <= 0 or T <= 0."""
    w = np.asarray(svi_w(k, p), dtype=float)
    with np.errstate(all="ignore"):
        return np.where((w > 0) & (T > 0), np.sqrt(np.maximum(w, 0.0) / T), np.nan)


# ----------------------------------------------------------------------------
# calibration
# ----------------------------------------------------------------------------
def _feasible(p: SVIParams, tol: float = 1e-10) -> bool:
    if not p.is_finite():
        return False
    return (p.b >= -tol and abs(p.rho) < 1.0 and p.sigma > 0
            and p.a + p.b * p.sigma * math.sqrt(max(0.0, 1.0 - p.rho * p.rho)) >= -tol
            and p.b * (1.0 + abs(p.rho)) <= 2.0 + tol)


def _inner(m: float, s: float, k: np.ndarray, w_obs: np.ndarray, om: np.ndarray, wband=None):
    """Exact box-constrained weighted LS for (a, u, v) at fixed (m, s).

    Minimizes sum om_i (X_i beta - w_i)^2 with X = [1, (R-y)/2, (R+y)/2],
    0 <= u, v <= 2s, a free. Returns (sse, a, u, v); the min-variance constraint
    a + sqrt(u v) >= 0 is then enforced by raising ``a`` if needed (feasible,
    slightly conservative; the SLSQP polish refines it).

    ``wband = (w_lo, w_hi)``: also w(0) = X(0) beta in [w_lo, w_hi]. Solved
    exactly: if the unconstrained optimum's w(0) is outside, the constrained
    optimum has w(0) on the violated edge (:func:`_inner_pinned`).
    """
    res = _inner_free(m, s, k, w_obs, om)
    if wband is None:
        return res
    f, a, u, v = res
    w0 = _w0_quasi(a, u, v, m, s)
    if wband[0] <= w0 <= wband[1]:
        return res
    return _inner_pinned(m, s, k, w_obs, om, wband[0] if w0 < wband[0] else wband[1])


def _w0_quasi(a: float, u: float, v: float, m: float, s: float) -> float:
    """w(k=0) of the quasi-explicit parametrization."""
    y0 = -m / s
    R0 = math.sqrt(y0 * y0 + 1.0)
    return a + 0.5 * u * (R0 - y0) + 0.5 * v * (R0 + y0)


def _inner_pinned(m: float, s: float, k: np.ndarray, w_obs: np.ndarray, om: np.ndarray, wp: float):
    """Box-constrained weighted LS for (u, v) with w(0) = wp (``a`` eliminated:
    a = wp - u (R0-y0)/2 - v (R0+y0)/2). Same face enumeration, rho bound and
    min-variance lift as :func:`_inner_free`; returns (sse, a, u, v)."""
    y = (k - m) / s
    R = np.sqrt(y * y + 1.0)
    y0 = -m / s
    R0 = math.sqrt(y0 * y0 + 1.0)
    c1, c2 = 0.5 * (R0 - y0), 0.5 * (R0 + y0)
    Z = np.column_stack((0.5 * (R - y) - c1, 0.5 * (R + y) - c2))
    t = w_obs - wp
    Zw = Z * om[:, None]
    G = Z.T @ Zw
    h = Zw.T @ t
    c0 = float(t @ (om * t))
    ub = 2.0 * s

    def obj2(z):
        return float(z @ G @ z - 2.0 * h @ z + c0)

    def solve_face(fu, fv):
        """LS with u/v free (None) or fixed at a bound; None if outside the box."""
        z = np.zeros(2)
        free = [i for i, val in ((0, fu), (1, fv)) if val is None]
        for i, val in ((0, fu), (1, fv)):
            if val is not None:
                z[i] = val
        if free:
            fx = [i for i in (0, 1) if i not in free]
            rhs = h[free] - (G[np.ix_(free, fx)] @ z[fx] if fx else 0.0)
            Gff = G[np.ix_(free, free)]
            try:
                z[free] = np.linalg.solve(Gff, rhs)
            except np.linalg.LinAlgError:
                z[free] = np.linalg.lstsq(Gff, rhs, rcond=None)[0]
        tol_b = 1e-12 * max(ub, 1e-12)
        if not np.all(np.isfinite(z)) or np.any(z < -tol_b) or np.any(z > ub + tol_b):
            return None
        return np.clip(z, 0.0, ub)

    # interior first (feasible => global optimum of this convex QP), else the 8 boundary faces
    z0 = solve_face(None, None)
    best = (obj2(z0), z0) if z0 is not None else None
    if best is None:
        for fu in (None, 0.0, ub):
            for fv in (None, 0.0, ub):
                if fu is None and fv is None:
                    continue
                z = solve_face(fu, fv)
                if z is not None:
                    f = obj2(z)
                    if best is None or f < best[0]:
                        best = (f, z)
    if best is None:
        return math.inf, float(wp), 0.0, 0.0
    f, (u, v) = best
    u, v = float(u), float(v)
    if u + v > 0 and abs(v - u) > _RHO_MAX * (u + v):
        # rho pinned at the bound: w = wp + c (z(y) - z(y0)), c in [0, 2s/(1+rho_max)]
        rho = math.copysign(_RHO_MAX, v - u)
        zz = rho * y + R - (rho * y0 + R0)
        den = float(zz @ (om * zz))
        c_hi = 2.0 * s / (1.0 + _RHO_MAX)
        c = float(zz @ (om * t)) / den if den > 0 else 0.0
        c = min(max(c if math.isfinite(c) else 0.0, 0.0), c_hi)
        u, v = c * (1.0 - rho), c * (1.0 + rho)
        f = obj2(np.array([u, v]))
    a = wp - c1 * u - c2 * v
    floor = -math.sqrt(max(u * v, 0.0))
    if a < floor:                 # min total variance would be negative -> lift a (leaves the pin)
        a = floor
        X = np.column_stack((np.ones_like(y), 0.5 * (R - y), 0.5 * (R + y)))
        r = X @ np.array([a, u, v]) - w_obs
        f = float(r @ (om * r))
    return max(f, 0.0), float(a), float(u), float(v)


def _inner_free(m: float, s: float, k: np.ndarray, w_obs: np.ndarray, om: np.ndarray):
    """:func:`_inner` without the ATM band."""
    y = (k - m) / s
    R = np.sqrt(y * y + 1.0)
    X = np.column_stack((np.ones_like(y), 0.5 * (R - y), 0.5 * (R + y)))
    Xw = X * om[:, None]
    G = X.T @ Xw
    h = Xw.T @ w_obs
    c0 = float(w_obs @ (om * w_obs))
    ub = 2.0 * s

    def obj(beta):
        return float(beta @ G @ beta - 2.0 * h @ beta + c0)

    def solve_face(fix_u, fix_v):
        """LS with u/v either free (None) or fixed at a bound; None if infeasible."""
        beta = np.zeros(3)
        free, fx = [0], []
        for i, val in ((1, fix_u), (2, fix_v)):
            if val is None:
                free.append(i)
            else:
                beta[i] = val
                fx.append(i)
        rhs = h[free] - (G[np.ix_(free, fx)] @ beta[fx] if fx else 0.0)
        Gff = G[np.ix_(free, free)]
        try:
            sol = np.linalg.solve(Gff, rhs)
        except np.linalg.LinAlgError:
            sol = np.linalg.lstsq(Gff, rhs, rcond=None)[0]
        beta[free] = sol
        if not np.all(np.isfinite(beta)):
            return None
        tol_b = 1e-12 * max(ub, 1e-12)
        if beta[1] < -tol_b or beta[1] > ub + tol_b or beta[2] < -tol_b or beta[2] > ub + tol_b:
            return None
        beta[1] = min(max(beta[1], 0.0), ub)
        beta[2] = min(max(beta[2], 0.0), ub)
        return beta

    # Interior first (the common case); otherwise the best of the 8 boundary faces.
    beta0 = solve_face(None, None)
    best = (obj(beta0), beta0) if beta0 is not None else None
    if best is None:
        for fu in (None, 0.0, ub):
            for fv in (None, 0.0, ub):
                if fu is None and fv is None:
                    continue
                beta = solve_face(fu, fv)
                if beta is None:
                    continue
                f = obj(beta)
                if best is None or f < best[0]:
                    best = (f, beta)
    if best is None:
        return math.inf, float(np.average(w_obs, weights=om)), 0.0, 0.0
    f, (a, u, v) = best
    if u + v > 0 and abs(v - u) > _RHO_MAX * (u + v):
        # |rho| would exceed rho_max: re-solve exactly with rho pinned at the bound.
        # w = a + c (rho y + R), c = b s in [0, 2s/(1+|rho|)] (Lee), a free.
        rho = math.copysign(_RHO_MAX, v - u)
        z = rho * y + R
        Z = np.column_stack((np.ones_like(z), z))
        Zw = Z * om[:, None]
        Gz, hz = Z.T @ Zw, Zw.T @ w_obs
        c_hi = 2.0 * s / (1.0 + _RHO_MAX)
        try:
            a2, c2 = np.linalg.solve(Gz, hz)
        except np.linalg.LinAlgError:
            a2, c2 = np.linalg.lstsq(Gz, hz, rcond=None)[0]
        if not (0.0 <= c2 <= c_hi) or not np.isfinite(c2):
            c2 = min(max(float(c2) if np.isfinite(c2) else 0.0, 0.0), c_hi)
            a2 = (hz[0] - Gz[0, 1] * c2) / Gz[0, 0]
        a, u, v = float(a2), float(c2 * (1.0 - rho)), float(c2 * (1.0 + rho))
        f = obj(np.array([a, u, v]))
    floor = -math.sqrt(max(u * v, 0.0))
    if a < floor:                 # min total variance would be negative -> lift a
        a = floor
        f = obj(np.array([a, u, v]))
    return max(f, 0.0), float(a), float(u), float(v)


def _raw_from_quasi(a: float, u: float, v: float, m: float, s: float) -> SVIParams:
    c = 0.5 * (u + v)
    b = c / s
    rho = (v - u) / (u + v) if (u + v) > 0 else 0.0
    rho = float(np.clip(rho, -_RHO_MAX, _RHO_MAX))
    return SVIParams(float(a), float(b), rho, float(m), float(s))


def _iv_obj(p: SVIParams, k, iv, T, om_iv) -> float:
    """Weighted mean squared IV error in vol points^2."""
    w = svi_w(k, p)
    fit = np.sqrt(np.maximum(w, 1e-14) / T)
    e = fit - iv
    return float(1e4 * np.sum(om_iv * e * e) / np.sum(om_iv))


def _flat_result(k, iv, T, om, n, method, msg):
    if n == 0 or not (math.isfinite(T) and T > 0):
        p = SVIParams(math.nan, math.nan, math.nan, math.nan, math.nan)
        return p, {"rmse_volpts": math.nan, "n": int(n), "success": False, "method": method, "message": msg,
                   "objective": math.nan}
    wbar = float(np.average(iv * iv * T, weights=om))
    p = SVIParams(wbar, 0.0, 0.0, 0.0, 0.1)
    rmse = 100.0 * math.sqrt(float(np.average((math.sqrt(wbar / T) - iv) ** 2, weights=om)))
    return p, {"rmse_volpts": rmse, "n": int(n), "success": False, "method": method, "message": msg,
               "objective": rmse * rmse}


def fit_svi(k, iv, T, weights=None, *, robust=True, atm_band=None) -> tuple:
    """Calibrate raw SVI to one smile. Never raises.

    Parameters
    ----------
    k : log-moneyness ln(K/F) per quote.
    iv : implied vols (decimal) per quote.
    T : expiry in years (> 0).
    weights : optional IV-space weights (e.g. 1/max(ask_iv - bid_iv, 0.005));
        default equal. Non-finite / non-positive weights drop the point.
    robust : conservative outlier rejection (default on). After a fit, points
        whose IV residual deviates from the median residual by more than
        max(6 robust sd, 3 vol pts, 5 % of the median IV) are dropped (worst
        first) and the smile is refit; repeated up to 3 times (a gross outlier
        can mask a smaller one), dropping at most 10 % of the points in total
        and only while >= 5 remain. Catches stale / fat-fingered quotes that
        slip through the quote filters without touching a smile SVI merely
        misfits.
    atm_band : optional (iv_lo, iv_hi): hard constraint iv_lo <= sigma_SVI(k=0)
        <= iv_hi, e.g. :func:`market_atm`'s ``band`` (the bid/ask of a virtual
        ATM quote). Ignored (message says so) unless 0 <= iv_lo <= iv_hi and
        iv_hi > 0 are finite. Keeps the headline ATM inside the market where
        the 5-parameter curve would otherwise trade it against the wings.

    Returns
    -------
    (SVIParams, info) with info = {
      "rmse_volpts": 100*sqrt(sum w (iv_fit-iv)^2 / sum w) over the points used,
      "n": points used in the final fit, "success": bool, "method": str,
      "message": str, "objective": weighted MSE in vol-pts^2,
      "outliers": indices (into the INPUT arrays) dropped by the robust pass,
      "atm_band": [iv_lo, iv_hi] used or None, "atm_pinned": True if the band
      is binding (the unconstrained fit's ATM would lie outside it),
      "atm_band_ok": sigma_SVI(0) inside the band (within 1e-6 vol) or None}.
    With 1–4 usable points a flat smile (b = 0) at the weighted mean variance is
    returned with success=False; with none, nan params.
    """
    try:
        k = np.asarray(k, dtype=float).ravel()
        iv = np.asarray(iv, dtype=float).ravel()
        T = float(T)
        om = np.ones_like(k) if weights is None else np.broadcast_to(
            np.asarray(weights, dtype=float), k.shape).astype(float)
        mask = np.isfinite(k) & np.isfinite(iv) & (iv > 0) & np.isfinite(om) & (om > 0)
        idx = np.nonzero(mask)[0]
        k, iv, om = k[mask], iv[mask], om[mask]
        n = int(k.size)
    except Exception as exc:  # malformed input
        p, info = _flat_result(np.zeros(0), np.zeros(0), math.nan, np.zeros(0), 0, "none", f"bad input: {exc}")
        info.update(outliers=[], atm_band=None, atm_pinned=False, atm_band_ok=None)
        return p, info
    band, band_msg = _clean_band(atm_band)
    wband = (band[0] ** 2 * T, band[1] ** 2 * T) if band is not None and math.isfinite(T) and T > 0 else None
    if not (math.isfinite(T) and T > 0):
        p, info = _flat_result(k, iv, T, om, 0, "none", "T must be > 0")
    elif n == 0:
        p, info = _flat_result(k, iv, T, om, 0, "none", "no usable points")
    elif n < 5:
        p, info = _flat_result(k, iv, T, om / om.mean(), n, "flat", "fewer than 5 points: flat smile")
    else:
        om = om / om.mean()
        try:
            p, info = _fit_svi_core(k, iv, T, om, wband)
            info["outliers"] = []
            if robust and info["success"] and n >= 8:
                p, info = _robust_pass(p, info, k, iv, T, om, idx, wband=wband)
        except Exception as exc:  # pragma: no cover - last-resort safety net
            p, info = _flat_result(k, iv, T, om, n, "flat", f"fit failed: {type(exc).__name__}: {exc}")
    info.setdefault("outliers", [])
    info.setdefault("atm_pinned", False)
    info["atm_band"] = [float(band[0]), float(band[1])] if band is not None else None
    if band is not None and p.is_finite() and math.isfinite(T) and T > 0:
        info["atm_band_ok"] = bool(atm_band_violation(p, T, band) <= 1e-6)
    else:
        info["atm_band_ok"] = None
    if band_msg:
        info["message"] = f"{info.get('message', '')}; {band_msg}".lstrip("; ")
    return p, info


def _clean_band(atm_band):
    """(band or None, message): a usable (lo, hi) IV band, else None and why."""
    if atm_band is None:
        return None, ""
    try:
        lo, hi = (float(x) for x in atm_band)
    except Exception:  # noqa: BLE001
        return None, "atm_band ignored (not a pair)"
    if not (math.isfinite(lo) and math.isfinite(hi) and 0.0 <= lo <= hi and hi > 0.0):
        return None, "atm_band ignored (need finite 0 <= lo <= hi, hi > 0)"
    return (lo, hi), ""


def atm_band_violation(p, T, band) -> float:
    """How far sigma_SVI(k=0) lies outside ``band`` = (iv_lo, iv_hi), in vol (0 inside;
    nan if the slice has no positive ATM variance). For penalties in other refits."""
    v = float(svi_iv(0.0, T, p))
    if not math.isfinite(v):
        return math.nan
    lo, hi = float(band[0]), float(band[1])
    return max(lo - v, v - hi, 0.0)


def _robust_pass(p, info, k, iv, T, om, idx, max_passes=3, wband=None):
    """Iterated outlier rejection (<= max_passes refits, cumulative drop <= 10 %)."""
    keep = np.ones(k.size, dtype=bool)
    max_drop = max(1, int(0.1 * k.size))
    for _ in range(max_passes):
        kk, ii = k[keep], iv[keep]
        e = 100.0 * (np.asarray(svi_iv(kk, T, p)) - ii)          # vol points
        dev = np.abs(e - np.median(e))
        mad = 1.4826 * float(np.median(dev))
        thr = max(6.0 * mad, 3.0, 5.0 * float(np.median(ii)))
        bad_local = np.nonzero(dev > thr)[0]
        budget = max_drop - int((~keep).sum())
        if bad_local.size == 0 or budget <= 0:
            break
        bad_local = bad_local[np.argsort(-dev[bad_local])][:budget]
        new_keep = keep.copy()
        new_keep[np.nonzero(keep)[0][bad_local]] = False
        if new_keep.sum() < 5:
            break
        om_k = om[new_keep] / om[new_keep].mean()
        p2, info2 = _fit_svi_core(k[new_keep], iv[new_keep], T, om_k, wband)
        if not info2["success"]:
            break
        keep, p, info = new_keep, p2, info2
    if (~keep).any():
        info["outliers"] = sorted(int(i) for i in idx[~keep])
        if "+robust" not in info["method"]:
            info["method"] += "+robust"
    else:
        info["outliers"] = []
    return p, info


def _fit_svi_core(k, iv, T, om, wband=None):
    n = k.size
    w_obs = iv * iv * T
    om_w = om / (2.0 * iv * T) ** 2          # variance-space weights ~ IV-space objective
    scale = 1e4 / om.sum()                   # -> weighted MSE in vol pts^2
    kmin, kmax = float(k.min()), float(k.max())
    span = max(kmax - kmin, 1e-3)
    m_lo, m_hi = kmin - span, kmax + span
    s_lo, s_hi = max(1e-4, 1e-3 * span), max(3.0 * span, 0.05)
    ls_lo, ls_hi = math.log(s_lo), math.log(s_hi)

    def outer(x):
        m, ls = float(x[0]), float(x[1])
        if not (m_lo <= m <= m_hi and ls_lo <= ls <= ls_hi):
            return 1e30
        f, *_ = _inner(m, math.exp(ls), k, w_obs, om_w, wband)
        return f * scale

    # coarse grid for seeds
    grid = []
    for m in np.linspace(m_lo + 0.25 * span, m_hi - 0.25 * span, 11):
        for ls in np.linspace(ls_lo, ls_hi, 10):
            grid.append((outer((m, ls)), m, ls))
    grid.sort(key=lambda t: t[0])
    seeds, seen = [], []
    for f, m, ls in grid:
        if all(abs(m - m2) > 0.15 * span or abs(ls - l2) > 0.5 for m2, l2 in seen):
            seeds.append((m, ls))
            seen.append((m, ls))
        if len(seeds) >= 3:
            break
    best = None
    for m0, ls0 in seeds:
        try:
            res = minimize(outer, x0=np.array([m0, ls0]), method="Nelder-Mead",
                           bounds=[(m_lo, m_hi), (ls_lo, ls_hi)],
                           options={"xatol": 1e-7, "fatol": 1e-10, "maxiter": 600, "maxfev": 1200})
            cand = (float(res.fun), float(res.x[0]), float(res.x[1]))
        except Exception:
            cand = (outer((m0, ls0)), m0, ls0)
        if best is None or cand[0] < best[0]:
            best = cand
    _, m_b, ls_b = best
    s_b = math.exp(ls_b)
    _, a_b, u_b, v_b = _inner(m_b, s_b, k, w_obs, om_w, wband)
    p_qe = _raw_from_quasi(a_b, u_b, v_b, m_b, s_b)
    if not _feasible(p_qe):           # rho clipping can only lower |rho|: re-lift a if needed
        p_qe.a = max(p_qe.a, -p_qe.b * p_qe.sigma * math.sqrt(1 - p_qe.rho ** 2))
    obj_qe = _iv_obj(p_qe, k, iv, T, om)

    # ---- polish: all 5 params, SLSQP on the IV objective, exact constraints ----
    p_best, obj_best, method = p_qe, obj_qe, "quasi-explicit"
    try:
        p_pol, obj_pol = _polish(p_qe, k, iv, T, om, (m_lo, m_hi), (s_lo, s_hi), wband)
        if (p_pol is not None and _feasible(p_pol) and _in_wband(p_pol, wband)
                and (obj_pol < obj_best - 1e-12 or not _in_wband(p_best, wband))):
            p_best, obj_best, method = p_pol, obj_pol, "quasi-explicit+slsqp"
    except Exception:
        pass
    rmse = math.sqrt(max(obj_best, 0.0))       # already vol points
    ok = _feasible(p_best) and math.isfinite(rmse)
    info = {"rmse_volpts": rmse, "n": int(n), "success": bool(ok), "method": method,
            "message": "ok" if ok else "infeasible or non-finite fit", "objective": obj_best,
            "atm_pinned": False}
    if wband is not None and ok:
        # binding? = the band edge is where the fit sits (the free optimum lies outside)
        w0 = float(svi_w(0.0, p_best))
        tol = 1e-9 + 1e-6 * max(wband[1], 1e-12)
        info["atm_pinned"] = bool(abs(w0 - wband[0]) <= tol or abs(w0 - wband[1]) <= tol)
        if info["atm_pinned"]:
            info["method"] = method + "+atm"
    return p_best, info


def _in_wband(p: SVIParams, wband, rel: float = 1e-6) -> bool:
    if wband is None:
        return True
    w0 = float(svi_w(0.0, p))
    tol = 1e-12 + rel * max(wband[1], 1e-12)
    return wband[0] - tol <= w0 <= wband[1] + tol


def _polish(p0: SVIParams, k, iv, T, om, m_bounds, s_bounds, wband=None):
    sw = om.sum()

    def unpack(x):
        return SVIParams(float(x[0]), float(x[1]), float(x[2]), float(x[3]), float(x[4]))

    def fun(x):
        a, b, rho, m, s = x
        xk = k - m
        R = np.sqrt(xk * xk + s * s)
        w = a + b * (rho * xk + R)
        wc = np.maximum(w, 1e-14)
        fit = np.sqrt(wc / T)
        e = fit - iv
        f = 1e4 * np.sum(om * e * e) / sw
        dfit = 1.0 / (2.0 * T * fit) * (w > 1e-14)
        coef = 2e4 * om * e * dfit / sw
        J = np.column_stack((np.ones_like(k), rho * xk + R, b * xk, b * (-rho - xk / R), b * s / R))
        return f, coef @ J

    cons = [
        {"type": "ineq",
         "fun": lambda x: np.array([x[0] + x[1] * x[4] * math.sqrt(max(0.0, 1 - x[2] ** 2))]),
         "jac": lambda x: np.array([[1.0, x[4] * math.sqrt(max(1e-16, 1 - x[2] ** 2)),
                                     -x[1] * x[4] * x[2] / math.sqrt(max(1e-16, 1 - x[2] ** 2)),
                                     0.0, x[1] * math.sqrt(max(0.0, 1 - x[2] ** 2))]])},
        {"type": "ineq", "fun": lambda x: np.array([2.0 - x[1] * (1 + x[2])]),
         "jac": lambda x: np.array([[0.0, -(1 + x[2]), -x[1], 0.0, 0.0]])},
        {"type": "ineq", "fun": lambda x: np.array([2.0 - x[1] * (1 - x[2])]),
         "jac": lambda x: np.array([[0.0, -(1 - x[2]), x[1], 0.0, 0.0]])},
    ]
    if wband is not None:
        def w0_and_grad(x):
            a, b, rho, m, s = x
            r0 = math.sqrt(m * m + s * s)
            w0 = a + b * (-rho * m + r0)
            return w0, np.array([1.0, -rho * m + r0, -b * m, b * (-rho + m / r0), b * s / r0])

        cons += [
            {"type": "ineq", "fun": lambda x: np.array([w0_and_grad(x)[0] - wband[0]]),
             "jac": lambda x: w0_and_grad(x)[1][None, :]},
            {"type": "ineq", "fun": lambda x: np.array([wband[1] - w0_and_grad(x)[0]]),
             "jac": lambda x: -w0_and_grad(x)[1][None, :]},
        ]
    wmax = float(np.max(iv * iv * T))
    bounds = [(-10.0 * wmax - 1.0, 10.0 * wmax + 1.0), (0.0, 2.0), (-_RHO_MAX, _RHO_MAX),
              m_bounds, s_bounds]
    x0 = np.array([p0.a, p0.b, p0.rho, p0.m, p0.sigma])
    x0 = np.array([min(max(v, lo), hi) for v, (lo, hi) in zip(x0, bounds)])
    res = minimize(fun, x0, jac=True, method="SLSQP", bounds=bounds, constraints=cons,
                   options={"maxiter": 300, "ftol": 1e-14})
    x = np.array([min(max(v, lo), hi) for v, (lo, hi) in zip(res.x, bounds)])
    p = unpack(x)
    if not np.all(np.isfinite(x)):
        return None, math.inf
    return p, _iv_obj(p, k, iv, T, om)


# ----------------------------------------------------------------------------
# model-free ATM
# ----------------------------------------------------------------------------
def _as_float_array(x, shape):
    """Float array of ``shape`` (None entries -> nan); all-nan if ``x`` is None."""
    if x is None:
        return np.full(shape, np.nan)
    arr = np.asarray([np.nan if v is None else v for v in np.ravel(np.asarray(x, dtype=object))], dtype=float)
    if arr.shape != shape:
        raise ValueError("shape mismatch")
    return arr


def _local_quote_estimate(x, iv, spr, x0: float, n_near: int = 6) -> dict:
    """Model-free value of a quoted curve iv(x) at x0 from the quotes nearest x0.

    The ``n_near`` quotes with the smallest |x - x0| (plus the nearest quote on
    the other side of x0 if those are all on one side). With >= 4 of them on
    both sides, a weighted quadratic in (x - x0) (weights 1/spread^2 times a
    tricube kernel) gives the estimate; it is kept only if it lies within half
    a spread of the two quotes bracketing x0, else (and with 2-3 points) the
    linear interpolation between those two is used. ``half_spread`` = half the
    bid/ask width interpolated to x0 (median of the near quotes if a bracketing
    one has no spread; nan without spreads). ``se`` = standard error of the
    quadratic's value at x0 (weighted LS with the variance scale estimated
    from the residuals; needs >= 5 points, else nan): how precisely the
    neighbouring mids pin the value down, which on a smooth, densely quoted
    smile is far below the half-spread. Not bracketed -> the nearest quote,
    method "nearest". Returns {"iv", "half_spread", "se", "n", "method", "bracketed"}.
    """
    out = {"iv": math.nan, "half_spread": math.nan, "se": math.nan, "n": 0, "method": "none",
           "bracketed": False}
    ok = np.isfinite(x) & np.isfinite(iv) & (iv > 0)
    if not ok.any():
        return out
    x, iv, spr = x[ok] - x0, iv[ok], spr[ok]
    order = np.argsort(np.abs(x), kind="stable")
    chosen = list(order[: max(2, int(n_near))])
    left = [i for i in order if x[i] <= 0]
    right = [i for i in order if x[i] >= 0]
    bracketed = bool(left and right)
    if not bracketed:
        i = int(order[0])
        out.update(iv=float(iv[i]), n=1, method="nearest",
                   half_spread=float(0.5 * spr[i]) if np.isfinite(spr[i]) else math.nan)
        return out
    for side in (left, right):
        if not any(i in side for i in chosen):
            chosen.append(side[0])
    chosen = np.asarray(chosen)
    iL, iR = int(left[0]), int(right[0])
    xL, xR = float(x[iL]), float(x[iR])
    t = 0.0 if xR == xL else (0.0 - xL) / (xR - xL)
    lin = float(iv[iL] + t * (iv[iR] - iv[iL]))
    sc = spr[chosen]
    if np.isfinite(spr[iL]) and np.isfinite(spr[iR]):
        hs = 0.5 * float(spr[iL] + t * (spr[iR] - spr[iL]))
    else:
        fin = sc[np.isfinite(sc)]
        hs = 0.5 * float(np.median(fin)) if fin.size else math.nan
    est, method, n_used = lin, "linear", 2
    xc, ivc = x[chosen], iv[chosen]
    if xc.size >= 4 and (xc < 0).any() and (xc > 0).any():
        h = 1.25 * float(np.max(np.abs(xc))) + 1e-300
        kern = (1.0 - (np.abs(xc) / h) ** 3) ** 3
        if np.isfinite(sc).any():
            floor = max(1e-4, 0.25 * float(np.nanmedian(sc)))
            s_eff = np.where(np.isfinite(sc), sc, float(np.nanmax(sc)))
            wq = kern / np.maximum(s_eff, floor) ** 2
        else:
            wq = kern
        X = np.column_stack((np.ones_like(xc), xc, xc * xc))
        sw = np.sqrt(wq)
        se = math.nan
        try:
            Xw = X * sw[:, None]
            coef = np.linalg.lstsq(Xw, ivc * sw, rcond=None)[0]
            quad = float(coef[0])
            if xc.size >= 5:
                r = (ivc - X @ coef) * sw
                s2 = float(r @ r) / (xc.size - 3)
                cov = s2 * np.linalg.pinv(Xw.T @ Xw)
                se = math.sqrt(max(float(cov[0, 0]), 0.0))
        except np.linalg.LinAlgError:
            quad = math.nan
        tol = hs if math.isfinite(hs) else 0.5 * abs(float(iv[iR] - iv[iL]))
        if (math.isfinite(quad) and quad > 0
                and min(iv[iL], iv[iR]) - tol <= quad <= max(iv[iL], iv[iR]) + tol):
            est, method, n_used = quad, "quadratic", int(xc.size)
            out["se"] = se
    out.update(iv=est, half_spread=hs, n=n_used, method=method, bracketed=True)
    return out


def market_atm(k, iv, bid_iv=None, ask_iv=None, *, n_near: int = 6) -> dict:
    """Model-free at-the-money implied vol (k = ln(K/F) = 0) and its bid/ask band.

    A local estimate from the ``n_near`` quotes nearest the forward
    (:func:`_local_quote_estimate`: weighted quadratic in k, guarded by the
    linear interpolation between the two quotes bracketing k = 0) — what a
    trader reads off the screen, free of any smile model. ``half_spread`` is
    half the bid/ask width in vol at k = 0 and ``band = (iv - half_spread,
    iv + half_spread)`` (lower edge floored at 0): the bid/ask of a virtual ATM
    quote, ready for ``fit_svi(..., atm_band=band)``.

    Inputs are per-quote arrays (``None`` entries allowed in bid/ask).
    Returns {"iv", "half_spread", "se" (standard error of the local estimate,
    nan unless quadratic with >= 5 quotes), "band" (None without bid/ask or
    when no quote lies on one side of the forward), "n" (quotes used),
    "method" ("quadratic" | "linear" | "nearest" | "none"), "bracketed"};
    ``iv`` is nan without quotes.
    """
    try:
        k = np.asarray(k, dtype=float).ravel()
        iv = np.asarray(iv, dtype=float).ravel()
        if iv.shape != k.shape:
            raise ValueError("shape mismatch")
        bid, ask = _as_float_array(bid_iv, k.shape), _as_float_array(ask_iv, k.shape)
    except Exception:  # noqa: BLE001
        return {"iv": math.nan, "half_spread": math.nan, "se": math.nan, "band": None, "n": 0,
                "method": "none", "bracketed": False}
    spr = np.where(np.isfinite(bid) & np.isfinite(ask) & (ask >= bid), ask - bid, np.nan)
    out = _local_quote_estimate(k, iv, spr, 0.0, n_near)
    hs, est = out["half_spread"], out["iv"]
    out["band"] = (max(est - hs, 0.0), est + hs) if (out["bracketed"] and math.isfinite(hs)
                                                     and hs >= 0 and math.isfinite(est)) else None
    return out


# ----------------------------------------------------------------------------
# static arbitrage
# ----------------------------------------------------------------------------
def g_function(k, p) -> np.ndarray:
    """Gatheral's butterfly factor g(k) (Gatheral & Jacquier 2014):

        g(k) = (1 - k w'/(2w))^2 - (w'^2/4) (1/w + 1/4) + w''/2

    The risk-neutral density is g(k)/sqrt(2 pi w) exp(-d2^2/2) (per unit k),
    so g >= 0 everywhere <=> no butterfly arbitrage. Returns -inf where w <= 0
    (non-positive total variance is an arbitrage in itself).
    """
    w, w1, w2 = svi_w_derivs(k, p)
    kk = np.asarray(k, dtype=float)
    with np.errstate(all="ignore"):
        g = (1.0 - kk * w1 / (2.0 * w)) ** 2 - 0.25 * w1 * w1 * (1.0 / w + 0.25) + 0.5 * w2
    return np.where(w > 0, g, -np.inf)


def butterfly_check(p, k_range=(-1.5, 1.5), *, n=2001, tol=1e-9) -> dict:
    """Butterfly-arbitrage check of one SVI slice.

    ``k_range``: (k_lo, k_hi) evaluated on an n-point uniform grid, or an explicit
    array of k values (length > 2). Returns {"ok": min g >= -tol, "min_g": float
    (may be -inf if w <= 0 somewhere), "k_at_min": float}.
    """
    kr = np.asarray(k_range, dtype=float).ravel()
    kg = np.linspace(float(kr[0]), float(kr[1]), int(n)) if kr.size == 2 else kr
    kg = kg[np.isfinite(kg)]
    try:
        g = np.asarray(g_function(kg, p), dtype=float)
    except Exception:
        return {"ok": False, "min_g": math.nan, "k_at_min": math.nan}
    if kg.size == 0 or np.all(np.isnan(g)):
        return {"ok": False, "min_g": math.nan, "k_at_min": math.nan}
    g = np.where(np.isnan(g), -np.inf, g)
    i = int(np.argmin(g))
    return {"ok": bool(g[i] >= -tol), "min_g": float(g[i]), "k_at_min": float(kg[i])}


def calendar_check(params_by_T, k_grid, *, tol=1e-10) -> list:
    """Calendar-arbitrage check: total variance must not decrease with T at fixed k.

    ``params_by_T``: list of (T, SVIParams-or-dict). Slices are sorted by T and each
    consecutive pair is compared on ``k_grid``. Returns one dict per pair::

        {"i1", "i2": indices into the INPUT list, "T1", "T2",
         "ok": min(w2 - w1) >= -tol, "min_diff": min over grid of w(k,T2) - w(k,T1),
         "k_at_min": k of that minimum, "n_violations": grid points with w2 < w1 - tol}
    """
    kg = np.asarray(k_grid, dtype=float).ravel()
    kg = kg[np.isfinite(kg)]
    items = []
    for i, (T, p) in enumerate(params_by_T):
        try:
            items.append((float(T), i, as_svi_params(p)))
        except Exception:
            continue
    items = [it for it in items if math.isfinite(it[0]) and it[2].is_finite()]
    items.sort(key=lambda t: t[0])
    out = []
    for (T1, i1, p1), (T2, i2, p2) in zip(items[:-1], items[1:]):
        if kg.size == 0:
            out.append({"i1": i1, "i2": i2, "T1": T1, "T2": T2, "ok": False, "min_diff": math.nan,
                        "k_at_min": math.nan, "n_violations": 0})
            continue
        diff = np.asarray(svi_w(kg, p2)) - np.asarray(svi_w(kg, p1))
        j = int(np.argmin(diff))
        out.append({"i1": i1, "i2": i2, "T1": T1, "T2": T2, "ok": bool(diff[j] >= -tol),
                    "min_diff": float(diff[j]), "k_at_min": float(kg[j]),
                    "n_violations": int(np.sum(diff < -tol))})
    return out


# ----------------------------------------------------------------------------
# risk-neutral density
# ----------------------------------------------------------------------------
def _d2_of_k(k, p):
    w = np.asarray(svi_w(k, p), dtype=float)
    sw = np.sqrt(np.maximum(w, 1e-300))
    return -np.asarray(k, dtype=float) / sw - 0.5 * sw


def _tail_k(p, z: float, side: int, k_cap: float) -> float:
    """Log-moneyness bounding a tail: side=-1 (left) solves d2(k) = +z on [-k_cap, 0],
    side=+1 (right) solves d2(k) = -z on [0, k_cap]; returns the cap if no root."""
    target = -side * z
    f = lambda kk: float(_d2_of_k(kk, p)) - target
    k_end = side * k_cap
    try:
        if f(0.0) * f(k_end) < 0:
            return float(brentq(f, 0.0, k_end, xtol=1e-10))
    except Exception:
        pass
    return k_end


def density_from_svi(p, T, F, df=1.0, n=121, k_range=None, *, z=6.0) -> dict:
    """Risk-neutral density of S_T from an SVI slice (Breeden–Litzenberger).

    pdf(K) = (1/df) d^2C/dK^2 where C(K) = df * Black76(F, K, T, sigma_SVI(K)).
    The second derivative is taken ANALYTICALLY (total-variance chain rule;
    Gatheral & Jacquier 2014):

        pdf(K) = g(k) / (K sqrt(2 pi w(k))) * exp(-d2(k)^2 / 2),
        cdf(K) = 1 + (1/df) dC/dK = N(-d2) + n(d2) w'(k) / (2 sqrt w),

    with k = ln(K/F), d2 = -k/sqrt(w) - sqrt(w)/2 and g Gatheral's butterfly
    factor. ``df`` cancels (kept for signature symmetry).

    Grid: n points uniform in k over ``k_range`` (tuple) if given, else
    adaptive: from d2 = +z (left tail) to d2 = -z (right tail), i.e. ~z
    "local" standard deviations each side, capped at |k| <= 12 sqrt(w_atm)+1
    and |k| <= 15.

    Returns dict with numpy arrays ``K`` (USD), ``pdf`` (per USD), ``cdf``
    (in [0, 1], monotone), ``k`` and diagnostics: ``mass`` (trapezoid
    integral of pdf over the grid), ``mean`` (trapezoid E[S_T] on the grid,
    should be ~F), ``tail_lo`` / ``tail_hi`` (cdf mass outside the grid),
    ``neg_mass`` (integral of the negative pdf part clipped to 0; > 0 means
    butterfly arbitrage or noise), ``clipped`` (bool).
    """
    p = as_svi_params(p)
    T, F, n = float(T), float(F), max(int(n), 5)
    nan_arr = np.full(n, np.nan)
    empty = {"K": nan_arr, "pdf": nan_arr.copy(), "cdf": nan_arr.copy(), "k": nan_arr.copy(),
             "mass": math.nan, "mean": math.nan, "tail_lo": math.nan, "tail_hi": math.nan,
             "neg_mass": math.nan, "clipped": False}
    if not (p.is_finite() and math.isfinite(T) and T > 0 and math.isfinite(F) and F > 0):
        return empty
    w_atm = float(svi_w(0.0, p))
    if not (w_atm > 0):
        return empty
    if k_range is not None:
        k_lo, k_hi = (float(x) for x in k_range)
    else:
        k_cap = min(12.0 * math.sqrt(w_atm) + 1.0, 15.0)
        k_lo = _tail_k(p, z, -1, k_cap)
        k_hi = _tail_k(p, z, +1, k_cap)
    if not (k_hi > k_lo):
        return empty
    k = np.linspace(k_lo, k_hi, n)
    w, w1, _ = svi_w_derivs(k, p)
    K = F * np.exp(k)
    with np.errstate(all="ignore"):
        sw = np.sqrt(np.maximum(w, 1e-300))
        d2 = -k / sw - 0.5 * sw
        g = np.asarray(g_function(k, p), dtype=float)
        nd2 = _INV_SQRT_2PI * np.exp(-0.5 * d2 * d2)
        pdf_raw = np.where(w > 0, g * nd2 / (K * sw), np.nan)
        cdf_an = ndtr(-d2) + nd2 * w1 / (2.0 * sw)
    pdf_raw = np.where(np.isfinite(pdf_raw), pdf_raw, 0.0)
    neg = np.minimum(pdf_raw, 0.0)
    neg_mass = float(-np.trapezoid(neg, K))
    clipped = bool(np.any(neg < 0))
    pdf = np.maximum(pdf_raw, 0.0)
    if clipped or not np.all(np.isfinite(cdf_an)):
        # integrate the clipped pdf, anchored at the analytic left-tail mass
        c0 = float(cdf_an[0]) if np.isfinite(cdf_an[0]) else 0.0
        c0 = min(max(c0, 0.0), 1.0)
        inc = np.concatenate(([0.0], np.cumsum(0.5 * (pdf[1:] + pdf[:-1]) * np.diff(K))))
        cdf = c0 + inc
    else:
        cdf = cdf_an
    cdf = np.clip(np.maximum.accumulate(np.clip(cdf, 0.0, 1.0)), 0.0, 1.0)
    mass = float(np.trapezoid(pdf, K))
    mean = float(np.trapezoid(K * pdf, K))
    return {"K": K, "pdf": pdf, "cdf": cdf, "k": k, "mass": mass, "mean": mean,
            "tail_lo": float(cdf[0]), "tail_hi": float(1.0 - cdf[-1]),
            "neg_mass": neg_mass, "clipped": clipped}
