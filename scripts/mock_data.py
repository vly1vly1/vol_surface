#!/usr/bin/env python3
"""Generate SYNTHETIC, schema-exact dashboard data (DESIGN.md §7) into docs/data/.

Purpose: lets the frontend be built and tested while (or without) the real
pipeline. Every field of the §7 schema is produced — with `null` where the
schema allows — for all assets in volsurf/config.py:

* a raw-SVI smile per expiry (equity-like put skew for stocks and indices,
  call skew for gold/silver, a two-sided crypto smile for BTC/ETH/HYPE/SOL),
* an earnings variance kink (MU mid-December, others later),
* noisy two-sided quotes with tick-rounded bid/ask and the IVs implied by them,
* risk-neutral densities, probabilities, Greeks, a simulated realized-vol
  history with OHLC estimators and a vol cone, and history.json.

Nothing here is market data. `build.version` ends in "-mock" and every asset
carries a warning, so the UI can label it as simulated.

Usage:
    .venv/bin/python scripts/mock_data.py                 # all assets ok
    .venv/bin/python scripts/mock_data.py --degrade       # also exercise stale/error/null paths
    .venv/bin/python scripts/mock_data.py --out docs/data --seed 7 --now 2026-12-13T14:00:00Z

Dependencies: numpy + the standard library only.
"""

from __future__ import annotations

import argparse
import json
import math
import pathlib
import sys
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import numpy as np

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from volsurf.config import PARAMS, UNIVERSE  # noqa: E402

UTC = timezone.utc
NY = ZoneInfo("America/New_York")
SQRT2 = math.sqrt(2.0)
SQRT2PI = math.sqrt(2.0 * math.pi)

# --------------------------------------------------------------------------- per-asset knobs
# spot: venue spot (Deribit index or ETF/stock close); hl: Hyperliquid mid;
# atm_f/atm_l: front / long ATM vol (exp. decay, tau years); p, c: left/right wing
# (SVI-JW style, vol units; ATM skew psi = (c - p)/4); kappa: smile roundness;
# q: dividend/yield; event: (days after as_of, 1-sd move); spr: half-spread vol pts.
ASSETS = {
    "BTC":    dict(spot=47800.0, hl=47924.5, atm_f=0.62, atm_l=0.565, tau=0.12, p=1.10, c=0.70, kappa=3.0, carry=0.034, spr=0.6, fund=0.0000087, oi=43360, vlm=1.85e9, rv_gap=0.06),
    "ETH":    dict(spot=1478.5, hl=1481.15, atm_f=0.67, atm_l=0.65, tau=0.15, p=1.00, c=0.78, kappa=3.0, carry=0.031, spr=0.8, fund=0.0000125, oi=767158, vlm=4.06e8, rv_gap=0.04),
    "HYPE":   dict(spot=61.19, hl=61.3735, atm_f=0.90, atm_l=0.86, tau=0.15, p=0.95, c=0.92, kappa=3.0, carry=0.012, spr=2.0, fund=0.0000125, oi=1.85e7, vlm=1.55e8, rv_gap=0.03),
    "SOL":    dict(spot=57.28, hl=57.4845, atm_f=0.80, atm_l=0.77, tau=0.15, p=1.00, c=0.89, kappa=3.3, carry=0.010, spr=1.5, fund=0.0000024, oi=4.55e6, vlm=9.5e7, rv_gap=0.05),
    "GOLD":   dict(spot=340.79, hl=3731.45, ratio=10.9440, atm_f=0.255, atm_l=0.24, tau=0.3, p=0.55, c=0.78, kappa=3.0, q=0.004, spr=0.5, fund=0.00000625, oi=54737, vlm=3.56e6, rv_gap=0.02, iv30v=0.26489),
    "SILVER": dict(spot=39.32, hl=43.8375, ratio=1.1135, atm_f=0.47, atm_l=0.42, tau=0.3, p=0.60, c=0.80, kappa=3.0, q=0.005, spr=0.9, fund=0.00000625, oi=1.956e6, vlm=2.4e6, rv_gap=0.03, iv30v=0.47932),
    "CL":     dict(spot=136.33, hl=76.548, ratio=0.5612, atm_f=0.33, atm_l=0.31, tau=0.3, p=0.75, c=0.53, kappa=3.0, q=0.0, spr=1.0, fund=0.00000625, oi=1.55e6, vlm=4.7e6, rv_gap=0.02, iv30v=0.32658),
    "SP500":  dict(spot=705.29, hl=7102.1, ratio=10.0682, atm_f=0.165, atm_l=0.205, tau=0.4, p=1.30, c=0.25, kappa=1.1, q=0.012, spr=0.3, fund=0.00000625, oi=66973, vlm=3.95e7, rv_gap=0.035, iv30v=0.19414),
    "NDX":    dict(spot=640.57, hl=26419.5, ratio=41.2265, atm_f=0.235, atm_l=0.26, tau=0.4, p=1.05, c=0.31, kappa=1.15, q=0.006, spr=0.4, fund=0.00000625, oi=18079, vlm=4.87e7, rv_gap=0.03, iv30v=0.27629),
    "MU":     dict(spot=756.75, hl=771.29, ratio=1.00046, atm_f=0.64, atm_l=0.56, tau=0.3, p=0.82, c=0.66, kappa=2.15, q=0.0006, spr=1.0, fund=0.0000282, oi=177764, vlm=8.0e6, rv_gap=0.06, iv30v=0.78724, event=(5.6, 0.085)),
    "SNDK":   dict(spot=85.59, hl=87.28, ratio=1.0012, atm_f=0.98, atm_l=0.84, tau=0.3, p=0.78, c=0.72, kappa=2.7, q=0.0, spr=2.0, fund=0.0000696, oi=442163, vlm=1.04e7, rv_gap=0.05, iv30v=1.00991, event=(46.4, 0.12)),
    "NVDA":   dict(spot=127.53, hl=128.095, ratio=1.0009, atm_f=0.55, atm_l=0.52, tau=0.3, p=0.85, c=0.63, kappa=2.25, q=0.0003, spr=0.7, fund=0.00000625, oi=3.09e6, vlm=2.23e7, rv_gap=0.05, iv30v=0.59932, event=(73.4, 0.07)),
    "TSLA":   dict(spot=349.17, hl=352.385, ratio=1.0021, atm_f=0.47, atm_l=0.53, tau=0.3, p=0.72, c=0.78, kappa=2.0, q=0.0, spr=0.6, fund=0.00000625, oi=94077, vlm=2.7e6, rv_gap=0.04, iv30v=0.49195, event=(45.4, 0.075)),
    "COIN":   dict(spot=97.53, hl=100.255, ratio=1.0034, atm_f=0.76, atm_l=0.70, tau=0.3, p=0.80, c=0.72, kappa=2.5, q=0.0, spr=1.4, fund=0.0000322, oi=93227, vlm=1.22e6, rv_gap=0.05, iv30v=0.77073, event=(60.4, 0.08)),
    "MSTR":   dict(spot=60.16, hl=62.507, ratio=1.0011, atm_f=0.98, atm_l=0.88, tau=0.3, p=0.76, c=0.73, kappa=2.65, q=0.0, spr=1.8, fund=0.0000636, oi=367734, vlm=2.49e6, rv_gap=0.06, iv30v=0.99823, event=(53.4, 0.09)),
}
HISTORY_DAYS = {"BTC": 365, "ETH": 365, "HYPE": 365, "SOL": 365, "GOLD": 230, "SILVER": 230, "CL": 190,
                "SP500": 260, "NDX": 260, "MU": 160, "SNDK": 120, "NVDA": 300, "TSLA": 300, "COIN": 240, "MSTR": 210}
RATE = 0.0395   # synthetic USD rate for equity forwards


# --------------------------------------------------------------------------- math helpers
def ncdf(x):
    x = np.asarray(x, dtype=float)
    return 0.5 * np.vectorize(math.erfc)(-x / SQRT2)


def npdf(x):
    x = np.asarray(x, dtype=float)
    return np.exp(-0.5 * x * x) / SQRT2PI


def black76(F, K, T, sig, cp, df=1.0):
    """Discounted Black-76 price (USD). cp: +1 call, -1 put. Vectorized."""
    F, K, sig = np.asarray(F, float), np.asarray(K, float), np.asarray(sig, float)
    w = np.asarray(cp, float)
    v = sig * math.sqrt(T)
    d1 = (np.log(F / K) + 0.5 * v * v) / v
    d2 = d1 - v
    return df * w * (F * ncdf(w * d1) - K * ncdf(w * d2))


def iv_black76(price, F, K, T, cp, df=1.0):
    """Scalar Black-76 implied vol: safeguarded Newton on [1e-4, 10]; nan if no solution."""
    if not (price > 0 and T > 0):
        return float("nan")
    p = price / df
    intrinsic = max(cp * (F - K), 0.0)
    upper = F if cp > 0 else K
    if p <= intrinsic or p >= upper:
        return float("nan")
    lo, hi = 1e-4, 10.0
    sig = 0.6
    sqT = math.sqrt(T)
    for _ in range(100):
        v = sig * sqT
        d1 = (math.log(F / K) + 0.5 * v * v) / v
        d2 = d1 - v
        val = cp * (F * 0.5 * math.erfc(-cp * d1 / SQRT2) - K * 0.5 * math.erfc(-cp * d2 / SQRT2)) - p
        if abs(val) < 1e-12 * max(p, 1e-12):
            return sig
        if val > 0:
            hi = sig
        else:
            lo = sig
        vega = F * math.exp(-0.5 * d1 * d1) / SQRT2PI * sqT
        nxt = sig - val / vega if vega > 1e-300 else 0.5 * (lo + hi)
        sig = nxt if lo < nxt < hi else 0.5 * (lo + hi)
        if hi - lo < 1e-13:
            return sig
    return sig


def bsm_greeks(S, K, T, sig, r, b, cp):
    """Generalized BSM Greeks, same keys/units as DESIGN.md §4 (theta etc. per year)."""
    w = 1.0 if cp in ("C", 1) else -1.0
    sqT = math.sqrt(T)
    v = sig * sqT
    d1 = (math.log(S / K) + (b + 0.5 * sig * sig) * T) / v
    d2 = d1 - v
    carry, disc = math.exp((b - r) * T), math.exp(-r * T)
    nd1, nd2 = float(npdf(d1)), float(npdf(d2))
    Nw1, Nw2 = float(ncdf(w * d1)), float(ncdf(w * d2))
    price = w * (S * carry * Nw1 - K * disc * Nw2)
    delta = w * carry * Nw1
    gamma = carry * nd1 / (S * v)
    vega = S * carry * nd1 * sqT
    theta = -S * carry * nd1 * sig / (2 * sqT) - w * (b - r) * S * carry * Nw1 - w * r * K * disc * Nw2
    rho = w * K * T * disc * Nw2
    vanna = -carry * nd1 * d2 / sig
    volga = vega * d1 * d2 / sig
    charm = -carry * (nd1 * (b / v - d2 / (2 * T)) + w * (b - r) * Nw1)
    veta = vega * (r - b + b * d1 / v - (1 + d1 * d2) / (2 * T))
    speed = -gamma * (1 + d1 / v) / S
    zomma = gamma * (d1 * d2 - 1) / sig
    color = gamma * (r - b + b * d1 / v + (1 - d1 * d2) / (2 * T))
    ultima = vega / sig ** 2 * (d1 * d1 * d2 * d2 - d1 * d1 - d2 * d2 - d1 * d2)
    return {
        "price": price, "delta": delta, "gamma": gamma, "vega": vega, "theta": theta, "rho": rho,
        "vanna": vanna, "volga": volga, "charm": charm, "veta": veta, "speed": speed, "zomma": zomma,
        "color": color, "ultima": ultima, "dual_delta": -w * disc * Nw2, "dual_gamma": disc * nd2 / (K * v),
        "elasticity": delta * S / price if price > 0 else None, "d1": d1, "d2": d2, "prob_itm": Nw2,
    }


# ---------------------------------------------------------------------------- SVI
def svi_w(k, p):
    x = np.asarray(k, float) - p["m"]
    return p["a"] + p["b"] * (p["rho"] * x + np.sqrt(x * x + p["sigma"] ** 2))


def svi_iv(k, T, p):
    return np.sqrt(np.maximum(svi_w(k, p), 1e-12) / T)


def svi_g(k, p):
    x = np.asarray(k, float) - p["m"]
    s = np.sqrt(x * x + p["sigma"] ** 2)
    w = p["a"] + p["b"] * (p["rho"] * x + s)
    w1 = p["b"] * (p["rho"] + x / s)
    w2 = p["b"] * p["sigma"] ** 2 / s ** 3
    kk = np.asarray(k, float)
    return (1 - kk * w1 / (2 * w)) ** 2 - (w1 ** 2 / 4) * (1 / w + 0.25) + w2 / 2


def make_svi(T, atm, p_wing, c_wing, kappa, mu=0.0, extra_w=0.0):
    """Raw SVI with ATM vol `atm`, JW-style wings p/c (vol units), roundness kappa.
    extra_w adds a flat event variance (earnings) to every strike."""
    w0 = atm * atm * T
    sq = math.sqrt(w0)
    b = sq / 2.0 * (c_wing + p_wing)
    rho = (c_wing - p_wing) / (c_wing + p_wing)
    sig = kappa * sq
    m = mu * sq
    a = w0 - b * (rho * (-m) + math.sqrt(m * m + sig * sig))
    return {"a": a + extra_w, "b": b, "rho": rho, "m": m, "sigma": sig}


def k_for_call_delta(delta, T, p):
    """Fixed point: k with forward call delta N(d1) = delta on the smile."""
    d1 = float(np.vectorize(lambda q: _ninv(q))(delta))
    k = 0.0
    for _ in range(60):
        v = float(svi_iv(k, T, p)) * math.sqrt(T)
        k_new = v * (0.5 * v - d1)
        if abs(k_new - k) < 1e-12:
            break
        k = 0.5 * k + 0.5 * k_new
    return k


def _ninv(p):
    lo, hi = -12.0, 12.0
    for _ in range(100):
        mid = 0.5 * (lo + hi)
        if 0.5 * math.erfc(-mid / SQRT2) < p:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


# ---------------------------------------------------------------------------- formatting
def sig6(x):
    if x is None:
        return None
    x = float(x)
    if not math.isfinite(x):
        return None
    if x == 0:
        return 0.0
    return float(f"{x:.6g}")


def v5(x):
    if x is None:
        return None
    x = float(x)
    return round(x, 5) if math.isfinite(x) else None


def iso(t: datetime) -> str:
    return t.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def nice_step(x):
    """Round a raw strike spacing to 1/2/2.5/5 x 10^n."""
    if x <= 0:
        return 1.0
    e = 10 ** math.floor(math.log10(x))
    for m in (1, 2, 2.5, 5, 10):
        if x <= m * e:
            return m * e
    return 10 * e


# ---------------------------------------------------------------------------- calendars
def holiday_adjust(d: date) -> date:
    while (d.month, d.day) in ((12, 25), (1, 1), (7, 4)) or d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


def third_friday(y, m):
    d = date(y, m, 15)
    while d.weekday() != 4:
        d += timedelta(days=1)
    return d


def last_friday(y, m):
    d = (date(y + (m // 12), m % 12 + 1, 1) - timedelta(days=1))
    while d.weekday() != 4:
        d -= timedelta(days=1)
    return d


def add_months(y, m, n):
    m0 = m - 1 + n
    return y + m0 // 12, m0 % 12 + 1


def deribit_expiries(now: datetime, linear: bool):
    today = now.date()
    out = set()
    start = today if now.hour < 8 else today + timedelta(days=1)
    for i in range(2 if linear else 4):
        out.add(start + timedelta(days=i))
    d = start
    while d.weekday() != 4:
        d += timedelta(days=1)
    for i in range(2 if linear else 4):
        out.add(d + timedelta(weeks=i))
    y, m = today.year, today.month
    for i in range(0, 4 if not linear else 3):
        yy, mm = add_months(y, m, i)
        lf = last_friday(yy, mm)
        if lf > today:
            out.add(lf)
    if not linear:
        for i in range(1, 14):
            yy, mm = add_months(y, m, i)
            if mm in (3, 6, 9, 12):
                out.add(last_friday(yy, mm))
    else:
        for i in range(1, 6):
            yy, mm = add_months(y, m, i)
            if mm in (3,):
                out.add(last_friday(yy, mm))
    exps = sorted(datetime(d.year, d.month, d.day, 8, 0, tzinfo=UTC) for d in out)
    return [e for e in exps if (e - now).total_seconds() / 86400 >= PARAMS.min_days
            and (e - now).days <= PARAMS.max_years * 365]


def cboe_expiries(asof: datetime, kind: str, extra_wed: bool):
    today = asof.astimezone(NY).date()
    out = set()
    if kind == "index":
        d = today + timedelta(days=1)
        n = 0
        while n < 4:
            if d.weekday() < 5:
                out.add(holiday_adjust(d))
                n += 1
            d += timedelta(days=1)
    d = today + timedelta(days=1)
    while d.weekday() != 4:
        d += timedelta(days=1)
    for i in range(6 if kind != "proxy" else 5):
        out.add(holiday_adjust(d + timedelta(weeks=i)))
    if extra_wed:
        w = today + timedelta(days=1)
        while w.weekday() != 2:
            w += timedelta(days=1)
        out.add(w)
    y, m = today.year, today.month
    for i in range(0, 5):
        yy, mm = add_months(y, m, i)
        tf = third_friday(yy, mm)
        if tf > today:
            out.add(holiday_adjust(tf))
    for i in range(5, 15):
        yy, mm = add_months(y, m, i)
        if mm in (3, 6, 9, 12) or (mm == 1 and i > 6):
            out.add(holiday_adjust(third_friday(yy, mm)))
    exps = []
    for d in sorted(out):
        e = datetime(d.year, d.month, d.day, 16, 0, tzinfo=NY).astimezone(UTC)
        days = (e - asof).total_seconds() / 86400
        if PARAMS.min_days <= days <= PARAMS.max_years * 365:
            exps.append(e)
    if len(exps) > PARAMS.max_expiries:   # keep the nearest, then spread the rest out
        head = exps[:9]
        tail = exps[9:]
        idx = np.linspace(0, len(tail) - 1, PARAMS.max_expiries - 9).round().astype(int)
        exps = head + [tail[i] for i in sorted(set(idx))]
    return exps


def cboe_asof(now: datetime) -> datetime:
    """Last US close (15:59:59 ET) at or before now; intraday -> now minus 15 min (delayed)."""
    loc = now.astimezone(NY)
    d = loc.date()
    if loc.weekday() < 5 and (loc.hour, loc.minute) >= (16, 0):
        return datetime(d.year, d.month, d.day, 15, 59, 59, tzinfo=NY).astimezone(UTC)
    if loc.weekday() < 5 and (loc.hour, loc.minute) >= (9, 45):
        return now - timedelta(minutes=15)
    d -= timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return datetime(d.year, d.month, d.day, 15, 59, 59, tzinfo=NY).astimezone(UTC)


# ---------------------------------------------------------------------------- realized
def simulate_history(rng, days, hl_end, target_rv30, crypto):
    """Hourly path with log-OU stochastic vol + jumps -> daily OHLC; scaled so that
    the final 30-day close-to-close RV equals target_rv30 and the last close = hl_end."""
    n_h = days * 24
    lvl = math.log(target_rv30)
    x = np.empty(days)
    x[0] = lvl + rng.normal(0, 0.25)
    for i in range(1, days):
        x[i] = x[i - 1] + 0.06 * (lvl - x[i - 1]) + rng.normal(0, 0.09)
    sig_d = np.exp(x)
    sig_h = np.repeat(sig_d, 24) / math.sqrt(24 * 365)
    if not crypto:   # weekends are quiet on xyz equity perps
        dow = (np.arange(n_h) // 24 + 3) % 7
        sig_h = sig_h * np.where(dow >= 5, 0.35, 1.08)
    ret = rng.standard_t(5, n_h) * math.sqrt(3 / 5) * sig_h
    jumps = rng.random(n_h) < (1.0 / (24 * 40))
    ret = ret + jumps * rng.normal(0, 4 * sig_h.mean() * math.sqrt(24), n_h)
    daily_r = ret.reshape(days, 24).sum(axis=1)
    cur = np.std(daily_r[-30:], ddof=1) * math.sqrt(365)
    ret *= target_rv30 / cur
    logp = np.concatenate([[0.0], np.cumsum(ret)])
    logp += math.log(hl_end) - logp[-1]
    px = np.exp(logp)
    o = px[:-1].reshape(days, 24)[:, 0]
    c = px[1:].reshape(days, 24)[:, -1]
    seg = px[1:].reshape(days, 24)
    wig = np.exp(np.abs(rng.normal(0, 1, (days, 24))) * sig_h.reshape(days, 24) * 0.6)
    h = np.maximum((seg * wig).max(axis=1), np.maximum(o, c))
    lo = np.minimum((seg / wig).min(axis=1), np.minimum(o, c))
    return o, h, lo, c, ret[-24 * 7:]


def rv_cc(closes, n):
    r = np.diff(np.log(closes))
    if len(r) < n:
        return None
    return float(np.std(r[-n:], ddof=1) * math.sqrt(365))


def realized_block(o, h, l, c, hourly_ret, history_days):
    ann = 365
    r = np.diff(np.log(c))
    cc = {f"{w}d": v5(rv_cc(c, w)) for w in PARAMS.rv_windows_days}
    n = 30
    oo, hh, ll, ccl = o[-n:], h[-n:], l[-n:], c[-n:]
    park = math.sqrt(np.mean(np.log(hh / ll) ** 2) / (4 * math.log(2)) * ann)
    gk = math.sqrt(np.mean(0.5 * np.log(hh / ll) ** 2 - (2 * math.log(2) - 1) * np.log(ccl / oo) ** 2) * ann)
    rs = math.sqrt(np.mean(np.log(hh / ccl) * np.log(hh / oo) + np.log(ll / ccl) * np.log(ll / oo)) * ann)
    prev_c = c[-n - 1:-1]
    so = np.var(np.log(oo / prev_c), ddof=1)
    sc = np.var(np.log(ccl / oo), ddof=1)
    srs = np.mean(np.log(hh / ccl) * np.log(hh / oo) + np.log(ll / ccl) * np.log(ll / oo))
    kk = 0.34 / (1.34 + (n + 1) / (n - 1))
    yz = math.sqrt((so + kk * sc + (1 - kk) * srs) * ann)
    hourly = float(np.std(hourly_ret, ddof=1) * math.sqrt(24 * 365))
    cone = {"windows": list(PARAMS.rv_windows_days), "min": [], "p25": [], "p50": [], "p75": [], "max": [], "current": []}
    for w in PARAMS.rv_windows_days:
        if len(r) < w + 5:
            for key in ("min", "p25", "p50", "p75", "max", "current"):
                cone[key].append(None)
            continue
        roll = np.array([np.std(r[i - w:i], ddof=1) for i in range(w, len(r) + 1)]) * math.sqrt(365)
        cone["min"].append(v5(roll.min()))
        cone["p25"].append(v5(np.percentile(roll, 25)))
        cone["p50"].append(v5(np.percentile(roll, 50)))
        cone["p75"].append(v5(np.percentile(roll, 75)))
        cone["max"].append(v5(roll.max()))
        cone["current"].append(v5(roll[-1]))
    rv30 = [None] * len(c)
    for i in range(30, len(c)):
        rv30[i] = v5(np.std(r[i - 30:i], ddof=1) * math.sqrt(365))
    return {
        "history_days": int(history_days),
        "cc": cc,
        "estimators_30d": {"close_close": cc["30d"], "parkinson": v5(park), "garman_klass": v5(gk),
                           "rogers_satchell": v5(rs), "yang_zhang": v5(yz)},
        "hourly_7d": v5(hourly),
        "cone": cone,
    }, rv30


# ---------------------------------------------------------------------------- one asset
def build_asset(spec, now, rng, degrade=False):
    kn = ASSETS[spec.id]
    crypto = spec.venue == "deribit"
    linear = crypto and spec.deribit_currency == "USDC"
    asof = now - timedelta(seconds=83) if crypto else cboe_asof(now)
    S = kn["spot"]
    hl_mid = kn["hl"]
    if crypto:
        ratio = hl_mid / S
        px_at_asof = hl_mid
    else:
        px_at_asof = S * kn["ratio"]
        ratio = px_at_asof / S
    is_weekend = (not crypto) and (now - asof).total_seconds() > 3600

    if crypto:
        exps = deribit_expiries(now, linear)
    else:
        kind = "index" if spec.asset_class == "index" else ("proxy" if spec.proxy else "equity")
        exps = cboe_expiries(asof, kind, extra_wed=spec.id in ("MU", "NVDA", "TSLA"))

    ev = kn.get("event")
    ev_T = ev[0] / 365.0 if ev else None
    ev_w = ev[1] ** 2 if ev else 0.0
    q = kn.get("q", 0.0)
    r_rate = 0.0 if crypto else RATE
    spr = kn["spr"] / 100.0

    expiries, fits = [], []
    for e in exps:
        T = (e - asof).total_seconds() / (365 * 86400)
        days = T * 365
        atm_base = kn["atm_l"] + (kn["atm_f"] - kn["atm_l"]) * math.exp(-T / kn["tau"])
        extra = ev_w if (ev_T is not None and T > ev_T) else 0.0
        p = make_svi(T, atm_base, kn["p"], kn["c"], kn["kappa"], mu=0.05 if crypto else 0.0, extra_w=extra)
        if crypto:
            F = S * math.exp(kn["carry"] * T)
            df, r_impl, method = 1.0, None, "venue"
        else:
            r_impl = RATE + rng.normal(0, 0.0015)
            method = "pcp"
            if days > 300 and rng.random() < 0.5:
                r_impl, method = PARAMS.rate_fallback, "rate_fallback"
            F = S * math.exp((r_impl - q) * T)
            df = math.exp(-r_impl * T)
        atm_iv = float(svi_iv(0.0, T, p))
        sqT = math.sqrt(T)
        sdev = atm_iv * sqT

        # ---- strike grid & quotes
        if crypto:
            step = nice_step(F * sdev / 7)
            step = max(step, {"BTC": 250.0, "ETH": 10.0}.get(spec.id, 0.5))
            tick_coin = 0.0001
        else:
            step = nice_step(F * sdev / 9)
            step = max(step, 0.5 if F < 200 else 1.0)
        k_lo, k_hi = -min(4.2 * sdev, 1.4), min(3.2 * sdev, 1.2)
        Ks = np.arange(math.floor(F * math.exp(k_lo) / step) * step, F * math.exp(k_hi) + step, step)
        Ks = Ks[Ks > 0]
        quotes = []
        for K in Ks:
            K = float(K)
            k = math.log(K / F)
            z = k / sdev
            cp = -1 if K < F else 1
            true_iv = float(svi_iv(k, T, p))
            mid_iv_true = true_iv + rng.normal(0, 0.0012 + 0.0025 * abs(z)) * (1 + 0.3 * math.sqrt(7 / max(days, 0.5)))
            half = spr * (1 + 0.45 * abs(z)) * (1 + 0.35 * math.sqrt(7 / max(days, 0.5)))
            bid_px = float(black76(F, K, T, max(mid_iv_true - half, 0.02), cp, df))
            ask_px = float(black76(F, K, T, mid_iv_true + half, cp, df))
            if crypto and not linear:
                bid_px = math.floor(bid_px / F / tick_coin) * tick_coin * F
                ask_px = math.ceil(ask_px / F / tick_coin) * tick_coin * F
            else:
                tick = 0.01 if (crypto or ask_px < 3 or spec.id in ("SP500", "NDX")) else 0.05
                bid_px = math.floor(bid_px / tick + 1e-9) * tick
                ask_px = math.ceil(ask_px / tick - 1e-9) * tick
            if bid_px <= 0 or ask_px <= bid_px:
                continue
            mid = 0.5 * (bid_px + ask_px)
            if mid < PARAMS.min_mid_usd or (ask_px - bid_px) / mid > PARAMS.max_rel_spread:
                continue
            biv = iv_black76(bid_px, F, K, T, cp, df)
            miv = iv_black76(mid, F, K, T, cp, df)
            aiv = iv_black76(ask_px, F, K, T, cp, df)
            if not (PARAMS.iv_floor <= miv <= PARAMS.iv_cap):
                continue
            if abs(k) > PARAMS.max_abs_k_sigmas * atm_iv * sqT:
                continue
            d1 = -k / sdev + 0.5 * sdev if cp > 0 else None
            fv = true_iv * sqT
            d1 = (-k + 0.5 * fv * fv) / fv
            delta = float(ncdf(d1)) if cp > 0 else float(ncdf(d1)) - 1.0
            vega_pt = df * F * float(npdf(d1)) * sqT / 100.0
            venue_iv = None
            if rng.random() > 0.04:
                venue_iv = true_iv + rng.normal(0, 0.0008 if crypto else 0.003)
            peak = math.exp(-0.5 * z * z / 1.8)
            oi_scale = {"BTC": 900, "ETH": 9000, "HYPE": 40000, "SOL": 30000}.get(spec.id, 2500)
            oi = float(np.round(oi_scale * peak * rng.lognormal(0, 0.7) * (1.5 if days > 20 else 1.0), 1 if crypto else 0))
            vol = float(np.round(oi * rng.uniform(0, 0.35), 1 if crypto else 0))
            quotes.append({
                "K": sig6(K), "K_hl": sig6(K * ratio), "k": v5(k), "cp": "C" if cp > 0 else "P",
                "bid": sig6(bid_px), "ask": sig6(ask_px),
                "bid_iv": v5(biv), "mid_iv": v5(miv), "ask_iv": v5(aiv), "venue_iv": v5(venue_iv),
                "delta": v5(delta), "vega": sig6(vega_pt), "oi": oi, "volume": vol,
            })
        if len(quotes) < PARAMS.min_quotes_per_slice:
            continue

        # ---- the "fit" (mock: the generating smile, lightly perturbed) & diagnostics
        pf = dict(p)
        pf["a"] = p["a"] * (1 + rng.normal(0, 0.004))
        qk = np.array([qq["k"] for qq in quotes])
        qiv = np.array([qq["mid_iv"] for qq in quotes])
        rmse = float(np.sqrt(np.mean((svi_iv(qk, T, pf) - qiv) ** 2)) * 100)
        kfit = np.linspace(qk.min(), qk.max(), 61)
        ivfit = svi_iv(kfit, T, pf)
        vfit = ivfit * sqT
        call_delta = ncdf((-kfit + 0.5 * vfit * vfit) / vfit)
        gk = np.linspace(min(qk.min(), -1.0), max(qk.max(), 1.0), 400)
        gvals = svi_g(gk, pf)
        min_g = float(np.min(gvals))

        k25c, k25p = k_for_call_delta(0.25, T, pf), k_for_call_delta(0.75, T, pf)
        k10c, k10p = k_for_call_delta(0.10, T, pf), k_for_call_delta(0.90, T, pf)
        s = lambda kk: float(svi_iv(kk, T, pf))  # noqa: E731
        atm = s(0.0)
        rr25, bf25 = s(k25c) - s(k25p), 0.5 * (s(k25c) + s(k25p)) - atm
        rr10, bf10 = s(k10c) - s(k10p), 0.5 * (s(k10c) + s(k10p)) - atm
        h = 1e-4
        slope = (s(h) - s(-h)) / (2 * h)
        # ATM-forward straddle = call + put at K = F: each leg is df F (2N(sd/2) - 1), so the
        # straddle is twice that and straddle / (df F) = 2 (2N(sd/2) - 1) ~ 0.8 sd (DESIGN.md §5.2)
        move = 2 * (2 * float(ncdf(atm * sqT / 2)) - 1)
        straddle = df * F * move
        # mock "market" ATM read off the quotes, and its half bid/ask, a hair off the curve
        atm_mkt = atm + rng.normal(0, 0.0015)
        atm_hs = abs(rng.normal(0.004, 0.0015)) + 0.0005

        # ---- density (venue frame) via the SVI g-function; cdf from call-price slope
        kd = np.linspace(max(-6.0 * atm * sqT, -3.5), min(6.0 * atm * sqT, 3.0), PARAMS.density_points)
        Kd = F * np.exp(kd)
        wk = svi_w(kd, pf)
        d2m = -kd / np.sqrt(wk) - np.sqrt(wk) / 2
        pdf = np.maximum(svi_g(kd, pf), 0) / np.sqrt(2 * np.pi * wk) * np.exp(-0.5 * d2m ** 2) / Kd
        hk = 1e-4
        cp_up = black76(F, Kd * math.exp(hk), T, svi_iv(kd + hk, T, pf), 1)
        cp_dn = black76(F, Kd * math.exp(-hk), T, svi_iv(kd - hk, T, pf), 1)
        cdf = 1 + (cp_up - cp_dn) / (Kd * (math.exp(hk) - math.exp(-hk)))
        cdf = np.clip(np.maximum.accumulate(cdf), 0, 1)

        cross = None
        if spec.cross_checks:
            cross = []
            for qq in quotes[::2]:
                cross.append({"venue": spec.cross_checks[0][0], "K": qq["K"], "K_hl": qq["K_hl"], "cp": qq["cp"],
                              "iv": v5(float(svi_iv(qq["k"], T, pf)) + 0.012 + rng.normal(0, 0.006))})

        exp_rec = {
            "expiry": e.astimezone(NY if not crypto else UTC).strftime("%Y-%m-%d"),
            "expiry_ts": iso(e), "T": v5(T), "days": round(days, 3),
            "forward": sig6(F), "forward_hl": sig6(F * ratio), "df": round(df, 6),
            "r_implied": v5(r_impl), "fwd_method": method,
            "atm_iv": v5(atm), "rr25": v5(rr25), "bf25": v5(bf25), "rr10": v5(rr10), "bf10": v5(bf10),
            "skew_slope": v5(slope), "straddle": sig6(straddle), "implied_move_pct": v5(move),
            "sd_move_pct": v5(atm * sqT), "atm_iv_svi": v5(atm), "atm_iv_mkt": v5(atm_mkt),
            "atm_half_spread": v5(atm_hs),
            "pillar_source": {"atm_iv": "fit", "iv25c": "fit", "iv25p": "fit", "iv10c": "fit", "iv10p": "fit"},
            "fwd_vol": None, "event": False, "fit_rmse_volpts": round(rmse, 3), "n_quotes": len(quotes),
            "svi": {kk: sig6(vv) for kk, vv in pf.items()},
            "arb": {"butterfly_ok": bool(min_g >= 0), "min_g": sig6(min_g), "calendar_ok": True},
            "quotes": quotes,
            "fit": {"k": [v5(x) for x in kfit], "K": [sig6(x) for x in F * np.exp(kfit)],
                    "K_hl": [sig6(x) for x in F * np.exp(kfit) * ratio], "iv": [v5(x) for x in ivfit],
                    "delta": [v5(x) for x in call_delta]},
            "density": {"K": [sig6(x) for x in Kd], "K_hl": [sig6(x) for x in Kd * ratio],
                        "pdf": [sig6(x) for x in pdf], "cdf": [v5(x) for x in cdf]},
        }
        if cross is not None:
            exp_rec["cross"] = cross
        expiries.append(exp_rec)
        fits.append((T, pf, F, df, Kd, cdf, atm))

    # ---- calendar check, forward vols, events
    kgrid = np.linspace(-0.5, 0.5, 41)
    for i in range(1, len(fits)):
        ok = bool(np.all(svi_w(kgrid, fits[i][1]) >= svi_w(kgrid, fits[i - 1][1]) - 1e-12))
        expiries[i]["arb"]["calendar_ok"] = ok
    Ts = np.array([f[0] for f in fits])
    atms = np.array([f[6] for f in fits])
    ws = atms ** 2 * Ts
    fwd = np.full(len(fits), np.nan)
    if len(fits):
        fwd[0] = atms[0]
    for i in range(1, len(fits)):
        dw = ws[i] - ws[i - 1]
        fwd[i] = math.sqrt(dw / (Ts[i] - Ts[i - 1])) if dw > 0 else np.nan
    flags = np.zeros(len(fits), bool)
    for i in range(len(fits)):
        nb = [fwd[j] for j in (i - 1, i + 1) if 0 <= j < len(fits) and np.isfinite(fwd[j])]
        if nb and np.isfinite(fwd[i]) and fwd[i] > 1.5 * float(np.median(nb)):
            flags[i] = True
    base = float(np.median(fwd[~flags & np.isfinite(fwd)])) if np.any(~flags & np.isfinite(fwd)) else float("nan")
    events = []
    for i in range(len(fits)):
        expiries[i]["fwd_vol"] = v5(fwd[i])
        expiries[i]["event"] = bool(flags[i])
        if flags[i]:
            T1 = Ts[i - 1] if i > 0 else 0.0
            w1 = ws[i - 1] if i > 0 else 0.0
            mv = math.sqrt(max(0.0, (ws[i] - w1) - base ** 2 * (Ts[i] - T1)))
            events.append({"from": expiries[i - 1]["expiry"] if i > 0 else asof.strftime("%Y-%m-%d"),
                           "to": expiries[i]["expiry"], "fwd_vol": v5(fwd[i]), "implied_move_pct": v5(mv)})

    carry = []
    for ex in expiries:
        if crypto:
            carry.append(v5(math.log(ex["forward"] / S) / ex["T"]))
        else:
            carry.append(ex["r_implied"])
    term = {
        "days": [ex["days"] for ex in expiries], "T": [ex["T"] for ex in expiries],
        "atm_iv": [ex["atm_iv"] for ex in expiries], "fwd_vol": [ex["fwd_vol"] for ex in expiries],
        "rr25": [ex["rr25"] for ex in expiries], "bf25": [ex["bf25"] for ex in expiries],
        "implied_move_pct": [ex["implied_move_pct"] for ex in expiries], "carry": carry,
        "event": [ex["event"] for ex in expiries],
    }

    # ---- constant maturity 30d (linear in total variance)
    def cm(key_fn, T_target=30 / 365):
        if len(fits) == 0:
            return None
        if T_target <= Ts[0]:
            return key_fn(0)
        if T_target >= Ts[-1]:
            return key_fn(len(fits) - 1)
        j = int(np.searchsorted(Ts, T_target))
        wl = (Ts[j] - T_target) / (Ts[j] - Ts[j - 1])
        return wl * key_fn(j - 1) + (1 - wl) * key_fn(j)

    cm_w = cm(lambda i: ws[i])
    cm30 = {"atm_iv": v5(math.sqrt(cm_w / (30 / 365))) if cm_w else None,
            "rr25": v5(cm(lambda i: expiries[i]["rr25"])), "bf25": v5(cm(lambda i: expiries[i]["bf25"]))}

    # ---- surface grids
    surf_idx = [i for i, ex in enumerate(expiries) if ex["days"] >= PARAMS.surface_min_days]
    half = min(1.5, PARAMS.k_grid_sigmas * fits[surf_idx[-1]][6] * math.sqrt(fits[surf_idx[-1]][0])) if surf_idx else 0.5
    kg = np.linspace(-half, half, PARAMS.k_grid_n)
    surface = {
        "moneyness": {"k": [v5(x) for x in kg], "m": [v5(x) for x in np.exp(kg)],
                      "days": [expiries[i]["days"] for i in surf_idx],
                      "iv": [[v5(x) for x in svi_iv(kg, fits[i][0], fits[i][1])] for i in surf_idx]},
        "delta": {"delta": list(PARAMS.delta_grid), "days": [expiries[i]["days"] for i in surf_idx],
                  "iv": [[v5(float(svi_iv(k_for_call_delta(dl, fits[i][0], fits[i][1]), fits[i][0], fits[i][1])))
                          for dl in PARAMS.delta_grid] for i in surf_idx]},
    }

    # ---- probabilities
    probs = []
    for ex, (T, pf, F, df, Kd, cdf, atm) in zip(expiries, fits):
        Fh = F * ratio
        levels = []
        for pct in PARAMS.prob_levels_pct:
            L_hl = hl_mid * (1 + pct / 100)
            pb = float(np.interp(L_hl / ratio, Kd, cdf, left=0.0, right=1.0))
            beyond = pb if pct < 0 else 1 - pb
            levels.append({"pct": pct, "level_hl": sig6(L_hl), "p_above": v5(1 - pb), "p_below": v5(pb),
                           "p_touch_approx": v5(min(1.0, 2 * beyond))})
        probs.append({"expiry": ex["expiry"], "days": ex["days"],
                      "range1sd_hl": [sig6(Fh * math.exp(-atm * math.sqrt(T))), sig6(Fh * math.exp(atm * math.sqrt(T)))],
                      "levels": levels})

    # ---- greeks at the ~30d expiry (HL frame spot)
    greeks_atm = None
    if expiries:
        j = int(np.argmin([abs(ex["days"] - 30) for ex in expiries]))
        ex, (T, pf, F, df, Kd, cdf, atm) = expiries[j], fits[j]
        Ks_list = sorted({qq["K"] for qq in ex["quotes"]})
        Kv = min(Ks_list, key=lambda x: abs(x - F))
        sigma = float(svi_iv(math.log(Kv / F), T, pf))
        r_g = 0.0 if crypto else -math.log(df) / T
        b_g = math.log(F / S) / T
        greeks_atm = {"expiry": ex["expiry"], "days": ex["days"], "S": sig6(hl_mid), "K": sig6(Kv * ratio),
                      "sigma": v5(sigma), "r": v5(r_g), "b": v5(b_g),
                      "call": {k2: sig6(v2) for k2, v2 in bsm_greeks(hl_mid, Kv * ratio, T, sigma, r_g, b_g, "C").items()
                               if k2 not in ("d1", "d2", "prob_itm")},
                      "put": {k2: sig6(v2) for k2, v2 in bsm_greeks(hl_mid, Kv * ratio, T, sigma, r_g, b_g, "P").items()
                              if k2 not in ("d1", "d2", "prob_itm")}}

    # ---- realized
    hist_days = HISTORY_DAYS[spec.id]
    rv_target = max(0.08, (cm30["atm_iv"] or 0.5) - kn["rv_gap"] + rng.normal(0, 0.01))
    o, hh, ll, cc, hret = simulate_history(rng, hist_days, hl_mid, rv_target, crypto)
    realized, rv30_series = realized_block(o, hh, ll, cc, hret, hist_days)
    t0 = now.date() - timedelta(days=hist_days - 1)
    realized["series"] = {"t": [(t0 + timedelta(days=i)).isoformat() for i in range(hist_days)],
                          "close": [sig6(x) for x in cc], "rv30": rv30_series}
    vrp30 = v5(cm30["atm_iv"] - realized["cc"]["30d"]) if cm30["atm_iv"] and realized["cc"]["30d"] else None

    # ---- HL & venue blocks
    prev = cc[-2] if len(cc) > 1 else hl_mid
    prev_day_px = kn.get("prev", hl_mid / (1 + rng.normal(0.004, 0.012)))
    chg24 = hl_mid / prev_day_px - 1
    hl = {"symbol": spec.hl_symbol, "mid": sig6(hl_mid), "mark": sig6(hl_mid * (1 + rng.normal(0, 3e-5))),
          "oracle": sig6(hl_mid * (1 + rng.normal(0, 4e-4))), "funding_hourly": sig6(kn["fund"]),
          "funding_ann": v5(kn["fund"] * 24 * 365),
          "funding_baseline_ann": v5((0.0000125 if not spec.hl_symbol.startswith("xyz:") else 0.00000625) * 24 * 365),
          "open_interest": sig6(kn["oi"]), "day_ntl_vlm": sig6(kn["vlm"]),
          "prev_day_px": sig6(prev_day_px), "chg24h": v5(chg24), "px_at_venue_asof": sig6(px_at_asof)}
    del prev
    venue = {"name": spec.venue, "symbol": spec.venue_symbol, "spot": sig6(S),
             "settlement": ("linear" if linear else "inverse") if crypto else "equity",
             "exercise": "european" if crypto else "american",
             "iv30_venue": kn.get("iv30v")}
    weekend = None
    if not crypto:
        hours = (now - asof).total_seconds() / 3600
        mv = hl_mid / px_at_asof - 1
        sig_front = expiries[0]["atm_iv"] if expiries else None
        z = (math.log(hl_mid / px_at_asof) / (sig_front * math.sqrt(hours / 24 / 365))) if (sig_front and hours > 0) else None
        weekend = {"active": bool(is_weekend), "venue_close": sig6(S), "hl_now": sig6(hl_mid),
                   "move_pct": v5(mv), "z": round(z, 3) if z is not None else None, "hours": round(hours, 2)}

    caveats = list(spec.caveats)
    if not crypto:
        caveats.append("Listed US options are American-style: only OTM quotes are used, priced as European Black-76 on the put-call-parity forward.")
        caveats.append("CBOE quotes are delayed and frozen at the last US close; Hyperliquid trades 24/7, so the two can disagree off-hours.")
        if spec.proxy:
            caveats.append(f"{spec.venue_symbol} is a proxy: strikes are mapped to the Hyperliquid frame with a same-instant price ratio ({ratio:.4f}). Vol is unchanged by the mapping.")
    else:
        caveats.append("Deribit expiries settle at 08:00 UTC; forwards are Deribit's per-expiry underlying prices (r = 0).")
    warnings = ["MOCK DATA: synthetic numbers from scripts/mock_data.py for UI development. Not market prices."]
    bad = [ex["expiry"] for ex in expiries if not ex["arb"]["butterfly_ok"]]
    if bad:
        warnings.append(f"SVI fit shows butterfly arbitrage (g<0) on {len(bad)} slice(s): {', '.join(bad[:3])}.")
    cal = [ex["expiry"] for ex in expiries if not ex["arb"]["calendar_ok"]]
    if cal:
        warnings.append(f"Calendar-spread arbitrage between consecutive slices near {', '.join(cal[:3])}.")

    # ---- desk note
    note = []
    if expiries:
        # same front rule as volsurf/narrative.py and the asset page: the first expiry >= 2 days out
        fr = next((ex for ex in expiries if ex["days"] >= 2.0), expiries[0])
        j30 = int(np.argmin([abs(ex["days"] - 30) for ex in expiries]))
        e30 = expiries[j30]
        note.append(f"Options price an expected move of ±{fr['implied_move_pct'] * 100:.1f}% by {fr['expiry']} "
                    f"({fr['days']:.1f}d) and ±{e30['implied_move_pct'] * 100:.1f}% by {e30['expiry']} "
                    f"({e30['days']:.0f}d). That is the ATM straddle's expected absolute move; a 1-sd move is "
                    f"about 1.25x larger.")
        rr = cm30["rr25"] or 0
        if rr < -0.005:
            note.append(f"30d 25Δ risk reversal is {rr * 100:+.1f} vol pts: puts trade over calls — the market pays up for downside protection.")
        elif rr > 0.005:
            note.append(f"30d 25Δ risk reversal is {rr * 100:+.1f} vol pts: calls trade over puts — upside demand (chasing or squeeze hedging).")
        else:
            note.append("30d 25Δ risk reversal is near zero: the smile is roughly symmetric.")
        long_i = int(np.argmin([abs(ex["days"] - 90) for ex in expiries]))
        a_f, a_l = expiries[0]["atm_iv"], expiries[long_i]["atm_iv"]
        shape = "backwardated (front above 3m) — near-term stress or an event is priced" if a_f > a_l + 0.01 else (
            "in contango (front below 3m) — a calm near term" if a_f < a_l - 0.01 else "flat between the front and 3m")
        note.append(f"Term structure is {shape}: {a_f * 100:.0f}% front vs {a_l * 100:.0f}% at ~3m.")
        for evt in events[:1]:
            note.append(f"A forward-vol spike into {evt['to']} ({evt['fwd_vol'] * 100:.0f}% fwd vol) is consistent with an event (earnings?); "
                        f"implied event move ±{evt['implied_move_pct'] * 100:.1f}%.")
    if vrp30 is not None:
        note.append(f"30d implied {cm30['atm_iv'] * 100:.0f}% vs 30d realized {realized['cc']['30d'] * 100:.0f}%: "
                    f"{'implied is rich to realized (positive VRP)' if vrp30 > 0 else 'implied is cheap to realized (negative VRP)'}, {vrp30 * 100:+.1f} vol pts.")
    base = hl["funding_baseline_ann"]
    gap = hl["funding_ann"] - base
    note.append(f"Hyperliquid funding is {hl['funding_ann'] * 100:+.1f}% annualized against the venue's fixed "
                f"{base * 100:.2f}% baseline: " + ("no premium on top, so it says nothing about crowding."
                                                   if abs(gap) <= 0.00005 else
                                                   f"{gap * 100:+.1f} pts {'over' if gap > 0 else 'under'} it "
                                                   f"({'longs pay up' if gap > 0 else 'short demand'})."))
    if weekend and weekend["active"]:
        note.append(f"Since the US close the 24/7 perp moved {weekend['move_pct'] * 100:+.2f}% over {weekend['hours']:.0f}h "
                    f"(z = {weekend['z']:+.2f} vs front implied vol) while listed options were shut.")

    asset = {
        "id": spec.id, "name": spec.name, "class": spec.asset_class, "status": "ok",
        "generated_at": iso(now), "as_of": iso(asof), "blurb": spec.blurb,
        "caveats": caveats, "warnings": warnings, "venue": venue, "hl": hl, "ratio": round(ratio, 6),
        "weekend": weekend, "expiries": expiries, "term": term, "cm30": cm30, "events": events,
        "surface": surface, "probabilities": probs, "greeks_atm": greeks_atm, "realized": realized,
        "vrp30": vrp30, "desk_note": note,
    }
    if degrade and spec.id == "NVDA":   # exercise every null path in the UI
        asset.update({"greeks_atm": None, "probabilities": [], "weekend": None, "vrp30": None,
                      "events": [], "desk_note": []})
        asset["realized"]["cone"] = None
        asset["realized"]["series"] = None
        asset["realized"]["estimators_30d"]["yang_zhang"] = None
        asset["venue"]["iv30_venue"] = None
        asset["hl"]["funding_ann"] = None
        for ex in asset["expiries"][::3]:
            ex["density"] = None
            ex["fit"] = None
            ex.pop("svi", None)
        asset["surface"]["delta"] = None
    return asset


def manifest_row(spec, asset):
    if asset is None:
        return {"id": spec.id, "name": spec.name, "class": spec.asset_class, "status": "error",
                "hl_symbol": spec.hl_symbol, "venue": spec.venue, "venue_symbol": spec.venue_symbol,
                "as_of": None, "hl_mid": None, "chg24h": None, "funding_ann": None, "funding_baseline_ann": None,
                "atm30": None, "rr25_30": None, "bf25_30": None, "rv30": None, "vrp30": None, "front_move_pct": None,
                "move7_pct": None,
                "n_expiries": 0, "message": "CBOE request failed: HTTP 403 after 4 attempts (mock error)"}
    ex = asset["expiries"]
    return {"id": spec.id, "name": spec.name, "class": spec.asset_class, "status": asset["status"],
            "hl_symbol": spec.hl_symbol, "venue": spec.venue, "venue_symbol": spec.venue_symbol,
            "as_of": asset["as_of"], "hl_mid": asset["hl"]["mid"], "chg24h": asset["hl"]["chg24h"],
            "funding_ann": asset["hl"]["funding_ann"], "funding_baseline_ann": asset["hl"]["funding_baseline_ann"],
            "atm30": asset["cm30"]["atm_iv"],
            "rr25_30": asset["cm30"]["rr25"], "bf25_30": asset["cm30"]["bf25"],
            "rv30": asset["realized"]["cc"]["30d"], "vrp30": asset["vrp30"],
            "front_move_pct": ex[0]["implied_move_pct"] if ex else None, "move7_pct": move7(ex),
            "n_expiries": len(ex), "message": asset.get("message")}


def move7(ex):
    """Constant 7-day expected absolute move from the ATM term structure (as volsurf.analytics.constant_move)."""
    pts = [(e["T"], e["atm_iv"]) for e in ex if e.get("T") and e.get("atm_iv")]
    if not pts:
        return None
    T7 = 7 / 365
    Ts = np.array([x[0] for x in pts])
    ws = np.array([x[1] ** 2 * x[0] for x in pts])
    w = ws[0] * T7 / Ts[0] if T7 <= Ts[0] else ws[-1] * T7 / Ts[-1] if T7 >= Ts[-1] else float(np.interp(T7, Ts, ws))
    sd = math.sqrt(w)
    return v5(2 * (2 * float(ncdf(sd / 2)) - 1))


def history_for(asset, now, rng, points=24 * 14):
    out = []
    atm = asset["cm30"]["atm_iv"] or 0.5
    rr = asset["cm30"]["rr25"] or 0.0
    bf = asset["cm30"]["bf25"] or 0.0
    rv = asset["realized"]["cc"]["30d"] or atm
    hl = asset["hl"]["mid"]
    fm = asset["expiries"][0]["implied_move_pct"] if asset["expiries"] else 0.05
    m7 = move7(asset["expiries"]) or 0.05
    # walk backwards from today's values so the last point matches the snapshot
    for i in range(points):
        t = now - timedelta(hours=i)
        out.append({"t": iso(t), "hl": sig6(hl), "atm30": v5(atm), "rr25": v5(rr), "bf25": v5(bf),
                    "rv30": v5(rv), "front_move": v5(fm), "move7": v5(m7 * atm / (asset["cm30"]["atm_iv"] or 0.5))})
        hl *= math.exp(rng.normal(0, atm / math.sqrt(24 * 365)))
        atm = max(0.05, atm + rng.normal(0, 0.0025) + 0.08 * ((asset['cm30']['atm_iv'] or 0.5) - atm) / 24)
        rr += rng.normal(0, 0.0012) + 0.05 * ((asset['cm30']['rr25'] or 0.0) - rr) / 24
        bf = max(0.0, bf + rng.normal(0, 0.0006))
        rv = max(0.05, rv + rng.normal(0, 0.002))
        fm = max(0.003, fm * math.exp(rng.normal(0, 0.01)))
    out.reverse()
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", default=str(ROOT / "docs" / "data"))
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--now", default=None, help="ISO UTC instant, e.g. 2026-12-13T14:00:00Z (default: now)")
    ap.add_argument("--degrade", action="store_true",
                    help="mark one asset stale, one error, and null out optional fields of another")
    ap.add_argument("--force", action="store_true",
                    help="overwrite an output folder that holds a REAL build (refused by default)")
    args = ap.parse_args(argv)

    # Never clobber live data by accident: if the target holds a real build
    # (manifest without "mock" in build.version), refuse unless --force.
    man = pathlib.Path(args.out) / "manifest.json"
    if man.is_file() and not args.force:
        try:
            ver = str((json.loads(man.read_text(encoding="utf-8")).get("build") or {}).get("version", ""))
        except (OSError, ValueError):
            ver = "mock"
        if "mock" not in ver.lower():
            print(f"refusing to overwrite a real build in {args.out} (version {ver!r}); "
                  "pass --out <scratch dir> or --force", file=sys.stderr)
            return 2

    now = (datetime.fromisoformat(args.now.replace("Z", "+00:00")) if args.now
           else datetime.now(UTC)).astimezone(UTC).replace(microsecond=0)
    out = pathlib.Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(args.seed)

    rows, errors, history = [], [], {}
    t_start = datetime.now(UTC)
    for spec in UNIVERSE:
        if args.degrade and spec.id == "CL":
            rows.append(manifest_row(spec, None))
            errors.append({"id": spec.id, "message": rows[-1]["message"]})
            stale = out / f"{spec.id}.json"
            if stale.exists():
                stale.unlink()
            continue
        asset = build_asset(spec, now, rng, degrade=args.degrade)
        if args.degrade and spec.id == "SILVER":
            asset["status"] = "stale"
            asset["warnings"].append("Live fetch failed; showing the previous snapshot (stale).")
            asset["message"] = "reused previous snapshot"
        with open(out / f"{spec.id}.json", "w", encoding="utf-8") as fh:
            json.dump(asset, fh, separators=(",", ":"), allow_nan=False)
        rows.append(manifest_row(spec, asset))
        history[spec.id] = history_for(asset, now, rng)
        print(f"  {spec.id:7s} {len(asset['expiries']):2d} expiries, "
              f"{sum(len(e['quotes']) for e in asset['expiries']):4d} quotes, atm30 {asset['cm30']['atm_iv']}")

    manifest = {"generated_at": iso(now),
                "build": {"version": "0.1.0-mock", "duration_s": round((datetime.now(UTC) - t_start).total_seconds(), 1)},
                "assets": rows, "errors": errors}
    with open(out / "manifest.json", "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, separators=(",", ":"), allow_nan=False)
    with open(out / "history.json", "w", encoding="utf-8") as fh:
        json.dump(history, fh, separators=(",", ":"), allow_nan=False)
    print(f"wrote {len(rows)} assets to {out.relative_to(ROOT) if out.is_relative_to(ROOT) else out}")


if __name__ == "__main__":
    sys.exit(main())
