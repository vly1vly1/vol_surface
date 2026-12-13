"""Across-expiry analytics (DESIGN.md §5.3-5.11): term structure and forward vols,
event detection, constant-maturity 30d metrics, probabilities, weekend gap,
carry and the ATM Greeks block.

Units: vols decimal; T years ACT/365 from the chain's as_of; prices USD
(venue frame unless the name ends in ``_hl``); probabilities in [0, 1].
"""

from __future__ import annotations

import math
from datetime import date, datetime, time, timedelta, timezone

import numpy as np

from .config import PARAMS, Params
from .core.black import GREEK_KEYS, greeks
from .core.interp import constant_maturity, constant_maturity_delta, constant_maturity_vol
from .sources.cboe import session_close
from .surface import Slice, svi_cdf, year_frac

CM_DAYS = 30.0
EVENT_RATIO = 1.5            # forward vol > 1.5 x median of its neighbours -> event window
EVENT_BASE_RATIO = 1.25      # ... and > 1.25 x the base (median unflagged) forward vol
CARRY_MIN_DAYS = 7.0         # carry ln(F/S)/T is noise below this (a 2 bp spot/forward mismatch = 10 %/yr)
TRADING_DAYS = 252.0

try:
    from zoneinfo import ZoneInfo
    _ET = ZoneInfo("America/New_York")
except Exception:  # pragma: no cover
    from .sources.cboe import ET as _ET

# NYSE full-day holidays (used only to weight time for event detection; a
# missing holiday shifts one window by one trading day, nothing more).
US_HOLIDAYS = frozenset(date.fromisoformat(d) for d in (
    "2025-12-25", "2026-01-01", "2026-01-19", "2026-02-16", "2026-04-03", "2026-05-25", "2026-06-19",
    "2026-07-03", "2026-09-07", "2026-11-26", "2026-12-25",
    "2027-01-01", "2027-01-18", "2027-02-15", "2027-03-26", "2027-05-31", "2027-06-18", "2027-07-05",
    "2027-09-06", "2027-11-25", "2027-12-24",
    "2028-01-17", "2028-02-21", "2028-04-14", "2028-05-29", "2028-06-19", "2028-07-04", "2028-09-04",
    "2028-11-23", "2028-12-25",
))
_OPEN, _CLOSE = time(9, 30), time(16, 0)
_SESSION_S = 6.5 * 3600.0


def is_trading_day(d: date) -> bool:
    return d.weekday() < 5 and d not in US_HOLIDAYS


def trading_years(t0: datetime, t1: datetime) -> float:
    """US-equity business time between two instants, in years of 252 sessions.

    Each regular session (09:30-16:00 ET on a weekday that is not an NYSE
    holiday) counts as 1/252, pro rata for partial overlap; nights, weekends
    and holidays count zero. An NYSE early-close day (13:00 ET,
    :func:`sources.cboe.session_close`) counts 3.5/6.5 of a session. Used to compare forward variances of CBOE
    expiries without the weekend artefact (a Fri->Mon window has 3 calendar
    days but one session of variance).
    """
    if t1 <= t0:
        return 0.0
    a, b = t0.astimezone(_ET), t1.astimezone(_ET)
    total = 0.0
    d = a.date()
    while d <= b.date():
        if is_trading_day(d):
            o = datetime.combine(d, _OPEN, tzinfo=_ET)
            c = datetime.combine(d, session_close(d), tzinfo=_ET)
            lo, hi = max(o, a), min(c, b)
            if hi > lo:
                total += (hi - lo).total_seconds() / _SESSION_S
        d += timedelta(days=1)
    return total / TRADING_DAYS


# ----------------------------------------------------------------------------
# term structure & events
# ----------------------------------------------------------------------------
def forward_vols(Ts, ws) -> list[float]:
    """Forward vols between consecutive expiries: sqrt((w2 - w1)/(T2 - T1)); the
    first window runs from now (T=0, w=0). nan where w falls (calendar arbitrage)."""
    out = []
    T_prev, w_prev = 0.0, 0.0
    for T, w in zip(Ts, ws):
        dT, dw = T - T_prev, w - w_prev
        out.append(math.sqrt(dw / dT) if (dT > 0 and dw >= 0 and math.isfinite(dw)) else math.nan)
        T_prev, w_prev = T, w
    return out


def detect_events(times, ws, ratio: float = EVENT_RATIO) -> tuple[list[bool], list[float], float]:
    """Flag event windows in a term structure of ATM total variances.

    ``times``: expiry times in the clock that should carry equal variance per
    unit (trading years for equities, calendar years for 24/7 crypto); ``ws``:
    ATM total variances (sigma^2 T, calendar). A window's forward vol
    sqrt(dw/dtau) above ``ratio`` x the median of its neighbours' (previous and
    next window) AND above EVENT_BASE_RATIO x the base forward vol is flagged
    (the second test stops one depressed neighbouring slice from creating a
    false event). Returns (flags, forward vols in that clock, sigma_base^2 =
    median squared forward vol of the unflagged windows).
    """
    fv = forward_vols(times, ws)
    n = len(fv)
    flags = [False] * n
    for i in range(n):
        nb = [fv[j] for j in (i - 1, i + 1) if 0 <= j < n and math.isfinite(fv[j])]
        if nb and math.isfinite(fv[i]) and fv[i] > ratio * float(np.median(nb)):
            flags[i] = True

    def base_of(fl):
        b = [fv[i] ** 2 for i in range(n) if not fl[i] and math.isfinite(fv[i])]
        return float(np.median(b)) if b else math.nan

    base_var = base_of(flags)
    if math.isfinite(base_var) and base_var > 0:
        flags = [f and fv[i] > EVENT_BASE_RATIO * math.sqrt(base_var) for i, f in enumerate(flags)]
        base_var = base_of(flags)
    return flags, fv, base_var


def term_block(slices: list[Slice], records: list[dict], as_of: datetime, venue: str,
               spot: float | None) -> tuple[dict, list[dict]]:
    """Term structure arrays + event list (DESIGN.md §5.3, §5.10). Fills
    ``fwd_vol``, ``event`` (and ``carry``) into each per-expiry record in place.

    * fwd_vol: CALENDAR-time ATM forward vol sqrt((w2-w1)/(T2-T1)) (DESIGN §5.3).
    * events: detected in trading time for CBOE names (no weekend artefact),
      calendar time for 24/7 crypto. Implied event move (1-sd, decimal)
      sqrt(max(0, dw - sigma_base^2 dtau)).
    * carry: options-implied cost of carry ln(F/S)/T per expiry (crypto: the
      basis of Deribit's forward over its index; CBOE: r - q from the parity
      forward over the close) — comparable with annualized HL funding. Null
      below CARRY_MIN_DAYS: spot and option quotes are not snapshotted at the
      same second (ETF options trade to 16:15 ET), so very short forwards
      carry no information about carry.
    """
    Ts = [s.T for s in slices]
    ws = [s.atm_iv ** 2 * s.T for s in slices]
    fwd_cal = forward_vols(Ts, ws)
    if venue == "cboe":
        taus = [trading_years(as_of, s.expiry) for s in slices]
    else:
        taus = Ts
    flags, fv_det, base_var = detect_events(taus, ws)
    events = []
    for i, s in enumerate(slices):
        records[i]["fwd_vol"] = fwd_cal[i]
        records[i]["event"] = bool(flags[i])
        # ATM total variance falling with T leaves fwd_vol null; whether that is
        # arbitrage beyond fit noise is decided by surface.calendar_flags.
        records[i]["fwd_var_negative"] = bool(i > 0 and not math.isfinite(fwd_cal[i]))
        if flags[i]:
            tau0 = taus[i - 1] if i > 0 else 0.0
            w0 = ws[i - 1] if i > 0 else 0.0
            excess = (ws[i] - w0) - (base_var * (taus[i] - tau0) if math.isfinite(base_var) else 0.0)
            move = math.sqrt(max(0.0, excess))
            events.append({
                "from": slices[i - 1].label if i > 0 else as_of.astimezone(_ET if venue == "cboe" else timezone.utc)
                .date().isoformat(),
                "to": s.label, "fwd_vol": fwd_cal[i], "implied_move_pct": move,
                "fwd_vol_ratio": (fv_det[i] / math.sqrt(base_var)) if base_var and base_var > 0 else None,
                "clock": "trading" if venue == "cboe" else "calendar",
            })
    carry = []
    for s in slices:
        ok = spot and spot > 0 and s.T > 0 and s.days >= CARRY_MIN_DAYS
        carry.append(math.log(s.F / spot) / s.T if ok else math.nan)
    for rec, c in zip(records, carry):
        rec["carry"] = c
    term = {
        "days": [s.days for s in slices], "T": Ts, "expiry": [s.label for s in slices],
        "atm_iv": [s.atm_iv for s in slices], "fwd_vol": fwd_cal,
        "rr25": [s.metrics["rr25"] for s in slices], "bf25": [s.metrics["bf25"] for s in slices],
        "implied_move_pct": [s.metrics["implied_move_pct"] for s in slices], "carry": carry,
        "event": [bool(f) for f in flags],
        "venue_atm_iv": [s.venue_atm_iv for s in slices],
    }
    return term, events


def cm30_block(slices: list[Slice]) -> dict:
    """Constant-maturity 30-day ATM vol, 25d risk reversal and butterfly.

    Built from each slice's PUBLISHED (headline) pillars — ATM and the 25-delta
    call / put vols of :func:`surface.slice_metrics`, read off the quotes where
    they bracket the pillar and from SVI elsewhere — each interpolated linearly
    in total variance across expiries (:func:`core.interp.constant_maturity_vol`,
    flat-vol extrapolation outside the expiry range); rr = c - p, bf =
    (c + p)/2 - atm. Re-reading the SVI parameters here would bring back the
    raw-SVI ATM / butterfly bias the headline pillars remove. Slices whose
    metrics lack a pillar fall back to the fitted smile at fixed forward delta.
    """
    T30 = CM_DAYS / 365.0
    if not slices:
        return {"atm_iv": None, "rr25": None, "bf25": None}
    Ts = [s.T for s in slices]

    def pillar(key: str) -> list[float]:
        return [float(s.metrics.get(key, math.nan)) if s.metrics.get(key) is not None else math.nan
                for s in slices]

    atm = constant_maturity_vol(T30, Ts, pillar("atm_iv"))
    c25 = constant_maturity_vol(T30, Ts, pillar("iv25c"))
    p25 = constant_maturity_vol(T30, Ts, pillar("iv25p"))
    sl = [(s.T, s.params) for s in slices]
    if not math.isfinite(atm):
        atm = constant_maturity(T30, sl, 0.0)
    if not math.isfinite(c25):
        c25 = constant_maturity_delta(T30, sl, 0.25, "C")
    if not math.isfinite(p25):
        p25 = constant_maturity_delta(T30, sl, -0.25, "P")
    rr = c25 - p25
    bf = 0.5 * (c25 + p25) - atm
    return {"atm_iv": atm, "rr25": rr, "bf25": bf, "iv25c": c25, "iv25p": p25,
            "extrapolated": bool(T30 < slices[0].T or T30 > slices[-1].T)}


def constant_move(records: list[dict], days: float) -> float:
    """Expected absolute move (decimal, ATM straddle / (df F)) over a constant
    ``days`` horizon: the published per-expiry ATM vols interpolated in total
    variance to T = days/365 (flat-vol extrapolation), then 2 (2 N(sd/2) - 1)
    with sd = sigma sqrt(T) — the same formula as each expiry's
    ``implied_move_pct``. Comparable across assets whatever their listed
    expiries (the front expiry ranges from hours to a week away). nan if no
    usable expiry."""
    T = float(days) / 365.0
    Ts = [r.get("T") for r in records]
    vols = [r.get("atm_iv") for r in records]
    try:
        sig = constant_maturity_vol(T, [math.nan if x is None else x for x in Ts],
                                    [math.nan if x is None else x for x in vols])
    except Exception:  # noqa: BLE001
        return math.nan
    if not (math.isfinite(sig) and sig > 0 and T > 0):
        return math.nan
    return 2.0 * math.erf(sig * math.sqrt(T) / (2.0 * math.sqrt(2.0)))


def venue_cm30(slices: list[Slice]) -> float | None:
    """30d constant-maturity of the venue's own ATM IV (Deribit mark_iv / CBOE iv at
    the forward), interpolated in total variance — the like-for-like cross-check of
    our fitted 30d ATM."""
    pts = [(s.T, s.venue_atm_iv) for s in slices if s.venue_atm_iv and s.venue_atm_iv > 0]
    if not pts:
        return None
    Ts = np.array([p[0] for p in pts])
    ws = np.array([p[1] ** 2 * p[0] for p in pts])
    T30 = CM_DAYS / 365.0
    if T30 <= Ts[0]:
        w = ws[0] * T30 / Ts[0]
    elif T30 >= Ts[-1]:
        w = ws[-1] * T30 / Ts[-1]
    else:
        w = float(np.interp(T30, Ts, ws))
    return math.sqrt(w / T30) if w > 0 else None


# ----------------------------------------------------------------------------
# probabilities
# ----------------------------------------------------------------------------
def probabilities_block(slices: list[Slice], hl_ref: float, ratio: float,
                        params: Params = PARAMS) -> list[dict]:
    """P(S_T above / below L) for L = hl_ref (1 + pct/100), each expiry (DESIGN.md §5.7).

    L is mapped to the venue frame with ``ratio`` and read off the slice's
    risk-neutral cdf — Breeden-Litzenberger on the SVI smile evaluated at
    k = ln(L / F) (:func:`surface.svi_cdf`, exact at any strike, clipped to
    [0, 1]; the slices are static-arbitrage free so it is monotone). ``p_touch_approx`` = min(1, 2 P(finish beyond L)) — the
    reflection-principle approximation for a driftless diffusion (an
    approximation: it ignores skew and drift). ``range1sd_hl`` = F_hl
    exp(+-atm sqrt(T)).
    """
    out = []
    for s in slices:
        if not (hl_ref and ratio and s.F > 0):
            continue
        levels = []
        pb_prev = 0.0
        for pct in sorted(params.prob_levels_pct):
            L_hl = hl_ref * (1.0 + pct / 100.0)
            pb = float(svi_cdf(np.array([math.log(L_hl / ratio / s.F)]), s.params)[0])
            if not math.isfinite(pb):
                continue
            pb = min(max(pb, pb_prev, 0.0), 1.0)      # monotone in L even far outside the quotes
            pb_prev = pb
            beyond = pb if pct < 0 else 1.0 - pb
            levels.append({"pct": pct, "level_hl": L_hl, "p_above": 1.0 - pb, "p_below": pb,
                           "p_touch_approx": min(1.0, 2.0 * beyond)})
        Fh = s.F * ratio
        sd = s.atm_iv * math.sqrt(s.T)
        out.append({"expiry": s.label, "days": s.days, "forward_hl": Fh,
                    "range1sd_hl": [Fh * math.exp(-sd), Fh * math.exp(sd)], "levels": levels})
    return out


# ----------------------------------------------------------------------------
# weekend / off-hours gap
# ----------------------------------------------------------------------------
def weekend_block(venue: str, as_of: datetime, now: datetime, venue_spot: float | None,
                  hl_now: float | None, hl_at_asof: float | None, sigma_front: float | None) -> dict | None:
    """What the 24/7 perp did while the listed options market was shut (DESIGN.md §5.9).

    ``move_pct = hl_now / hl_at_asof - 1``; ``z = ln(hl_now/hl_at_asof) /
    (sigma_front sqrt(hours / 8760))`` — calendar-time sigma OVERSTATES weekend
    variance (little news, thin trading), so |z| is conservative. ``active``
    when the venue snapshot is more than an hour old. None for crypto.
    """
    if venue != "cboe":
        return None
    hours = max(0.0, (now - as_of).total_seconds() / 3600.0)
    move = z = None
    if hl_now and hl_at_asof:
        move = hl_now / hl_at_asof - 1.0
        if sigma_front and sigma_front > 0 and hours > 0:
            z = math.log(hl_now / hl_at_asof) / (sigma_front * math.sqrt(hours / (24.0 * 365.0)))
    return {"active": bool(hours > 1.0), "venue_close": venue_spot, "hl_now": hl_now, "hl_at_close": hl_at_asof,
            "move_pct": move, "z": z, "hours": hours, "sigma_front": sigma_front}


# ----------------------------------------------------------------------------
# Greeks at the ~30d expiry
# ----------------------------------------------------------------------------
GREEK_UNITS = {
    "price": "USD", "delta": "per $1", "gamma": "per $1 per $1", "vega": "USD per 1.00 vol (/100 per vol pt)",
    "theta": "USD per year (/365 per day)", "rho": "USD per 1.00 rate", "vanna": "per $1 per 1.00 vol",
    "volga": "USD per vol^2", "charm": "delta per year", "veta": "vega per year", "speed": "per $1^3",
    "zomma": "gamma per vol", "color": "gamma per year", "ultima": "USD per vol^3", "dual_delta": "per $1 of K",
    "dual_gamma": "per $1 of K squared", "elasticity": "dimensionless", "d1": "", "d2": "",
    "prob_itm": "probability",
}


def greeks_atm_block(slices: list[Slice], venue: str, venue_spot: float | None, hl_mid: float | None,
                     ratio: float, now: datetime) -> dict | None:
    """Full Greeks (core.black.greeks) of the ATM call and put at the expiry nearest 30d,
    in the Hyperliquid frame (DESIGN.md §5.11).

    * crypto (Deribit, r = 0): Black-76 on the forward: S = F_hl = F ratio,
      r = b = 0.
    * CBOE: S = the HL mid now; r = r_implied of that expiry; b = ln(F/S_venue)/T,
      the carry implied by the parity forward (= r - q). Using b = r_implied would
      ignore the dividend yield; for non-payers the two coincide.
    K = the listed strike nearest the ATM forward of S (mapped by ``ratio``);
    sigma = the fitted smile vol at that strike (sticky strike); T = time from
    ``now`` to expiry (live). Units: see ``units`` (GREEK_UNITS).
    """
    if not slices or not ratio:
        return None
    s = min(slices, key=lambda x: abs(x.days - CM_DAYS))
    T_live = year_frac(now, s.expiry)
    T = T_live if T_live > 1.0 / 365.0 else s.T
    if venue == "cboe":
        if not (hl_mid and venue_spot):
            return None
        S = float(hl_mid)
        r = float(s.r_implied or 0.0)
        b = math.log(s.F / venue_spot) / s.T
        fwd_hl = S * math.exp(b * T)
    else:
        S = s.F * ratio
        r = b = 0.0
        fwd_hl = S
    strikes = sorted({row["K"] for row in s.rows})
    if not strikes:
        return None
    Kv = min(strikes, key=lambda k: abs(k - fwd_hl / ratio))
    sigma = float(s.iv(math.log(Kv / s.F)))
    if not (math.isfinite(sigma) and sigma > 0):
        return None
    K = Kv * ratio
    return {"expiry": s.label, "days": s.days, "T": T, "S": S, "K": K, "K_venue": Kv, "sigma": sigma, "r": r, "b": b,
            "call": greeks(S, K, T, sigma, r, b, "C"), "put": greeks(S, K, T, sigma, r, b, "P"),
            "units": dict(GREEK_UNITS), "keys": list(GREEK_KEYS)}
