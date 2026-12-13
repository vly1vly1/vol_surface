"""Realized volatility from Hyperliquid OHLC candles (DESIGN.md §6).

Units and conventions
---------------------
* Inputs are :class:`volsurf.types.Candle` lists (prices in USD, times in ms UTC)
  or plain numpy arrays of opens/highs/lows/closes.
* Every estimator returns an ANNUALIZED vol as a decimal (0.55 == 55 %).
  Hyperliquid perps trade 24/7, so daily candles are CALENDAR days:
  daily estimators annualize with sqrt(365), hourly with sqrt(24 * 365)
  (``Params.annualization_days``), matching the ACT/365 calendar time used for
  implied vols. For xyz equity perps the weekend days carry little variance,
  so calendar-day RV is diluted relative to a 252-trading-day convention —
  that is the right comparison with ACT/365 IV, but say so in the UI.
* Close-to-close vol is the ZERO-MEAN root mean square of log returns,
  sqrt(ppy * mean(r^2)) — the realized-variance convention of variance swaps
  and the one comparable with implied vol (no drift is subtracted; over 7-30
  observations demeaning only adds noise and biases RV low).
* Range estimators (per period, then averaged and annualized):
    Parkinson         ln(H/L)^2 / (4 ln 2)
    Garman-Klass      0.5 ln(H/L)^2 - (2 ln 2 - 1) ln(C/O)^2
    Rogers-Satchell   ln(H/C) ln(H/O) + ln(L/C) ln(L/O)        (drift-robust)
    Yang-Zhang        s_o^2 + k s_c^2 + (1 - k) s_rs^2,  k = 0.34 / (1.34 + (n+1)/(n-1))
  with s_o^2 the sample variance of "overnight" returns ln(O_t/C_{t-1}) and
  s_c^2 that of open-to-close returns ln(C_t/O_t). On a 24/7 venue the open
  of a day is (almost) the previous close, so s_o^2 ~ 0 and YZ ~ a blend of
  close-to-close and Rogers-Satchell.
* Missing days: a return spanning a gap of g periods is divided by sqrt(g),
  so it contributes one period's worth of variance (24/7 venues rarely gap).
"""

from __future__ import annotations

import math
from datetime import datetime, timezone

import numpy as np

from .config import PARAMS, Params
from .types import Candle

__all__ = [
    "log_returns", "cc_vol", "parkinson", "garman_klass", "rogers_satchell", "yang_zhang",
    "rolling_cc", "vol_cone", "realized_block", "candles_to_arrays", "detect_splits", "adjust_splits",
]

DAY_MS = 86_400_000
HOUR_MS = 3_600_000


# ----------------------------------------------------------------------------
# array helpers
# ----------------------------------------------------------------------------
def candles_to_arrays(candles: list[Candle] | None, *, interval_ms: int,
                      now_ms: int | None = None) -> dict:
    """Sorted, de-duplicated candles -> dict of numpy arrays ``t, o, h, l, c, gap``.

    Candles still in progress (close time ``T >= now_ms``) are dropped, as are
    rows with non-positive or inconsistent prices. ``gap[i]`` is the number of
    intervals between candle i-1 and i (1 = consecutive; ``gap[0] = 1``).
    """
    rows = {}
    for c in candles or []:
        try:
            if now_ms is not None and c.T >= now_ms:
                continue
            o, h, lo, cl = float(c.o), float(c.h), float(c.l), float(c.c)
        except (AttributeError, TypeError, ValueError):
            continue
        if not all(math.isfinite(x) and x > 0 for x in (o, h, lo, cl)):
            continue
        if h < max(o, cl, lo) * (1 - 1e-12) or lo > min(o, cl, h) * (1 + 1e-12):
            continue          # inconsistent bar
        rows[int(c.t)] = (o, h, lo, cl)
    ts = np.array(sorted(rows), dtype=np.int64)
    if ts.size == 0:
        e = np.zeros(0)
        return {"t": ts, "o": e, "h": e, "l": e, "c": e, "gap": e}
    arr = np.array([rows[t] for t in ts], dtype=float)
    gap = np.ones(ts.size)
    if ts.size > 1:
        gap[1:] = np.maximum(1.0, np.round(np.diff(ts) / float(interval_ms)))
    return {"t": ts, "o": arr[:, 0], "h": arr[:, 1], "l": arr[:, 2], "c": arr[:, 3], "gap": gap}


SPLIT_RATIOS = (2, 3, 4, 5, 8, 10, 15, 20, 25, 30, 40, 50, 100)


def detect_splits(closes, *, min_jump: float = math.log(1.7)) -> list[tuple[int, float]]:
    """Stock splits in a close series: ``[(i, factor), ...]`` meaning bars BEFORE index
    i must be multiplied by ``factor`` to be comparable with bar i.

    A close-to-close jump with |ln| >= ln 1.7 whose ratio is within a tolerance of
    1/N (forward split N:1) or N (reverse split) for a standard N is a split;
    the leftover move is kept as a genuine return. Tolerance: +-25 % of the
    ratio for N >= 3, but only +-12 % for N = 2 (a 2:1 split matches -44 %
    to -55 % days), so that a genuine -40 % crash is not mistaken for a split. Only meaningful for equities (an xyz perp
    re-denominates when the stock splits, e.g. SNDK 10:1 on 2026-11-20); never
    apply it to crypto.
    """
    c = np.asarray(closes, dtype=float)
    out = []
    for i in range(1, c.size):
        if not (c[i] > 0 and c[i - 1] > 0):
            continue
        r = math.log(c[i] / c[i - 1])
        if abs(r) < min_jump:
            continue
        best = None
        for n in SPLIT_RATIOS:
            for factor in (1.0 / n, float(n)):          # forward split: price / n ; reverse: price * n
                resid = abs(r - math.log(factor))
                tol = math.log(1.12) if n == 2 else math.log(1.25)
                if resid <= tol and (best is None or resid < best[0]):
                    best = (resid, factor)
        if best is not None:
            out.append((i, best[1]))
    return out


def adjust_splits(arr: dict) -> tuple[dict, list[tuple[int, float]]]:
    """Split-adjust the OHLC arrays of :func:`candles_to_arrays` (returns a copy and the splits)."""
    splits = detect_splits(arr["c"])
    if not splits:
        return arr, []
    out = {k: (np.array(v, dtype=float) if k in ("o", "h", "l", "c") else v) for k, v in arr.items()}
    for i, factor in splits:
        for key in ("o", "h", "l", "c"):
            out[key][:i] *= factor
    return out, splits


def log_returns(closes, gaps=None) -> np.ndarray:
    """Log returns ln(c_i / c_{i-1}) (length n-1), each divided by sqrt(gap_i).

    Non-finite results become nan (and are ignored by the estimators).
    """
    c = np.asarray(closes, dtype=float)
    if c.size < 2:
        return np.zeros(0)
    with np.errstate(all="ignore"):
        r = np.diff(np.log(c))
        if gaps is not None:
            g = np.asarray(gaps, dtype=float)[1:]
            r = r / np.sqrt(np.where(g > 0, g, 1.0))
    return np.where(np.isfinite(r), r, np.nan)


def cc_vol(returns, periods_per_year: float, *, demean: bool = False, min_obs: int = 2) -> float:
    """Annualized close-to-close vol from log returns.

    Zero-mean RMS by default: sqrt(ppy * mean(r^2)); ``demean=True`` gives the
    sample standard deviation (ddof=1) instead. nan with < ``min_obs`` returns.
    """
    r = np.asarray(returns, dtype=float)
    r = r[np.isfinite(r)]
    if r.size < max(min_obs, 2 if demean else 1):
        return math.nan
    var = float(np.var(r, ddof=1)) if demean else float(np.mean(r * r))
    return math.sqrt(max(var, 0.0) * periods_per_year)


def _finite_ohlc(o, h, l, c):
    o, h, l, c = (np.asarray(x, dtype=float) for x in (o, h, l, c))
    ok = np.isfinite(o) & np.isfinite(h) & np.isfinite(l) & np.isfinite(c) & (o > 0) & (h > 0) & (l > 0) & (c > 0)
    return o[ok], h[ok], l[ok], c[ok]


def parkinson(h, l, periods_per_year: float) -> float:
    """Parkinson (1980) high-low estimator, annualized: sqrt(ppy * mean(ln(H/L)^2) / (4 ln 2))."""
    h, l = np.asarray(h, dtype=float), np.asarray(l, dtype=float)
    ok = np.isfinite(h) & np.isfinite(l) & (h > 0) & (l > 0)
    if not ok.any():
        return math.nan
    hl = np.log(h[ok] / l[ok])
    return math.sqrt(float(np.mean(hl * hl)) / (4.0 * math.log(2.0)) * periods_per_year)


def garman_klass(o, h, l, c, periods_per_year: float) -> float:
    """Garman-Klass (1980): mean(0.5 ln(H/L)^2 - (2 ln2 - 1) ln(C/O)^2), annualized."""
    o, h, l, c = _finite_ohlc(o, h, l, c)
    if o.size == 0:
        return math.nan
    hl, co = np.log(h / l), np.log(c / o)
    v = float(np.mean(0.5 * hl * hl - (2.0 * math.log(2.0) - 1.0) * co * co))
    return math.sqrt(max(v, 0.0) * periods_per_year)


def _rs_terms(o, h, l, c):
    return np.log(h / c) * np.log(h / o) + np.log(l / c) * np.log(l / o)


def rogers_satchell(o, h, l, c, periods_per_year: float) -> float:
    """Rogers-Satchell (1991), drift-independent: mean(ln(H/C)ln(H/O) + ln(L/C)ln(L/O)), annualized."""
    o, h, l, c = _finite_ohlc(o, h, l, c)
    if o.size == 0:
        return math.nan
    v = float(np.mean(_rs_terms(o, h, l, c)))
    return math.sqrt(max(v, 0.0) * periods_per_year)


def yang_zhang(o, h, l, c, periods_per_year: float) -> float:
    """Yang-Zhang (2000) over the n = len - 1 periods that have a previous close.

    sigma^2 = s_o^2 + k s_c^2 + (1-k) s_rs^2,  k = 0.34 / (1.34 + (n+1)/(n-1)),
    s_o^2 = var(ln(O_t / C_{t-1})), s_c^2 = var(ln(C_t / O_t)) (ddof=1),
    s_rs^2 = mean Rogers-Satchell term. Needs n >= 3.
    """
    o, h, l, c = (np.asarray(x, dtype=float) for x in (o, h, l, c))
    if o.size < 4:
        return math.nan
    prev_c = c[:-1]
    o1, h1, l1, c1 = o[1:], h[1:], l[1:], c[1:]
    ok = (np.isfinite(prev_c) & (prev_c > 0) & np.isfinite(o1) & (o1 > 0) & np.isfinite(h1) & (h1 > 0)
          & np.isfinite(l1) & (l1 > 0) & np.isfinite(c1) & (c1 > 0))
    prev_c, o1, h1, l1, c1 = prev_c[ok], o1[ok], h1[ok], l1[ok], c1[ok]
    n = o1.size
    if n < 3:
        return math.nan
    ro = np.log(o1 / prev_c)
    rc = np.log(c1 / o1)
    s_o = float(np.var(ro, ddof=1))
    s_c = float(np.var(rc, ddof=1))
    s_rs = float(np.mean(_rs_terms(o1, h1, l1, c1)))
    k = 0.34 / (1.34 + (n + 1) / (n - 1))
    v = s_o + k * s_c + (1.0 - k) * s_rs
    return math.sqrt(max(v, 0.0) * periods_per_year)


def rolling_cc(returns, window: int, periods_per_year: float) -> np.ndarray:
    """Rolling zero-mean close-to-close vol over ``window`` returns (nan until full).

    ``out[i]`` uses returns ``i-window+1 .. i``; nan returns inside a window
    are skipped if at least 80 % of the window is finite, else the value is nan.
    """
    r = np.asarray(returns, dtype=float)
    n = r.size
    out = np.full(n, np.nan)
    if window < 1 or n < window:
        return out
    fin = np.isfinite(r)
    r2 = np.where(fin, r * r, 0.0)
    cs = np.concatenate(([0.0], np.cumsum(r2)))
    cn = np.concatenate(([0], np.cumsum(fin.astype(int))))
    s = cs[window:] - cs[:-window]
    m = cn[window:] - cn[:-window]
    with np.errstate(all="ignore"):
        v = np.where(m >= max(1, int(math.ceil(0.8 * window))), np.sqrt(s / np.maximum(m, 1) * periods_per_year),
                     np.nan)
    out[window - 1:] = v
    return out


def vol_cone(returns, windows, periods_per_year: float) -> dict:
    """Vol cone: for each window, min / 25th / 50th / 75th pct / max of the rolling
    close-to-close vol over the whole history, plus the current (latest) value.
    Entries are nan when the history is shorter than the window."""
    out = {"windows": [int(w) for w in windows], "min": [], "p25": [], "p50": [], "p75": [], "max": [],
           "current": []}
    for w in windows:
        rv = rolling_cc(returns, int(w), periods_per_year)
        v = rv[np.isfinite(rv)]
        if v.size == 0:
            for key in ("min", "p25", "p50", "p75", "max", "current"):
                out[key].append(math.nan)
            continue
        out["min"].append(float(v.min()))
        out["p25"].append(float(np.percentile(v, 25)))
        out["p50"].append(float(np.percentile(v, 50)))
        out["p75"].append(float(np.percentile(v, 75)))
        out["max"].append(float(v.max()))
        out["current"].append(float(rv[-1]) if np.isfinite(rv[-1]) else math.nan)
    return out


# ----------------------------------------------------------------------------
# the JSON block
# ----------------------------------------------------------------------------
def realized_block(daily: list[Candle] | None, hourly: list[Candle] | None, now: datetime,
                   params: Params = PARAMS, *, split_adjust: bool = False) -> dict:
    """The ``realized`` block of the asset JSON (DESIGN.md §6/§7). Never raises on bad data.

    ``daily``: 1d candles (up to ``rv_history_days``); ``hourly``: 1h candles
    (last ~30 days). Candles still in progress at ``now`` are excluded.
    ``split_adjust``: detect and back-adjust stock splits (equity perps only);
    detected splits are listed in ``splits``. All vols annualized decimals;
    ``series.t`` are UTC dates of the daily candles, ``series.close`` split-adjusted.
    """
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    now_ms = int(now.timestamp() * 1000)
    ppy_d = float(params.annualization_days)
    ppy_h = 24.0 * params.annualization_days
    d = candles_to_arrays(daily, interval_ms=DAY_MS, now_ms=now_ms)
    hrs = candles_to_arrays(hourly, interval_ms=HOUR_MS, now_ms=now_ms)
    splits_out = []
    if split_adjust:
        d, sp = adjust_splits(d)
        hrs, _ = adjust_splits(hrs)
        splits_out = [{"date": datetime.fromtimestamp(int(d["t"][i]) / 1000, tz=timezone.utc).strftime("%Y-%m-%d"),
                       "factor": f, "ratio": (f"{round(1 / f)}:1" if f < 1 else f"1:{round(f)}")} for i, f in sp]
    n = int(d["c"].size)
    r = log_returns(d["c"], d["gap"])

    cc = {}
    for w in params.rv_windows_days:
        cc[f"{int(w)}d"] = cc_vol(r[-int(w):], ppy_d, min_obs=max(2, int(0.8 * w))) if r.size >= w else math.nan

    w30 = 30
    if n >= w30 + 1:
        o, h, lo, c = d["o"][-w30:], d["h"][-w30:], d["l"][-w30:], d["c"][-w30:]
        est = {
            "close_close": cc.get("30d", math.nan),
            "parkinson": parkinson(h, lo, ppy_d),
            "garman_klass": garman_klass(o, h, lo, c, ppy_d),
            "rogers_satchell": rogers_satchell(o, h, lo, c, ppy_d),
            # YZ needs the previous close: pass 31 bars -> 30 periods
            "yang_zhang": yang_zhang(d["o"][-w30 - 1:], d["h"][-w30 - 1:], d["l"][-w30 - 1:], d["c"][-w30 - 1:],
                                     ppy_d),
        }
    else:
        est = {k: math.nan for k in ("close_close", "parkinson", "garman_klass", "rogers_satchell", "yang_zhang")}

    rh = log_returns(hrs["c"], hrs["gap"])
    hourly_7d = cc_vol(rh[-24 * 7:], ppy_h, min_obs=24 * 5) if rh.size >= 24 * 5 else math.nan

    cone = vol_cone(r, params.rv_windows_days, ppy_d) if r.size else None
    rv30 = rolling_cc(r, 30, ppy_d)
    series = None
    if n:
        dates = [datetime.fromtimestamp(int(t) / 1000, tz=timezone.utc).strftime("%Y-%m-%d") for t in d["t"]]
        series = {"t": dates, "close": [float(x) for x in d["c"]],
                  # rv30 aligned with closes: the first close has no return
                  "rv30": [math.nan] + [float(x) for x in rv30]}
    return {
        "history_days": n,
        "cc": cc,
        "estimators_30d": est,
        "hourly_7d": hourly_7d,
        "cone": cone,
        "series": series,
        "annualization_days": int(params.annualization_days),
        "splits": splits_out,
    }
