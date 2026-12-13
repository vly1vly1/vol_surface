"""Per-asset surface pipeline (DESIGN.md §5): chain -> expiries -> forwards ->
filtered OTM quotes -> implied vols -> SVI fits -> per-slice metrics -> grids.

Units (the same everywhere in this module)
------------------------------------------
* Prices / strikes / forwards in USD per 1 unit of the VENUE underlying
  (venue frame). ``ratio`` maps to the Hyperliquid frame: ``K_hl = K * ratio``.
* T in years, ACT/365 calendar time, measured from the chain's ``as_of``
  (the instant the quotes are valid for — Friday 16:00 ET for CBOE over a
  weekend). ``days = 365 T``.
* Vols decimal; k = ln(K/F) (forward log-moneyness); w = sigma^2 T.
* Deltas are forward (undiscounted, not premium-adjusted) Black deltas.
* ``vega`` on quotes is per 1 VOL POINT (USD per 0.01 change in sigma).

Every slice is built inside its own try/except: a bad expiry is skipped with a
warning, never fatal (DESIGN.md §5 "degrade, not crash").
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone

import numpy as np
from scipy.special import ndtr

from .config import PARAMS, Params
from .core.black import implied_vol_black76
from .core.forward import implied_forward
from .core.interp import delta_to_k, k_to_delta, market_pillars
from .core.svi import SVIParams, atm_band_violation, butterfly_check, calendar_check, fit_svi, market_atm, \
    svi_iv, svi_w, svi_w_derivs
from .types import OptionChain, OptionQuote

log = logging.getLogger("volsurf.surface")

YEAR_S = 365.0 * 86400.0
_INV_SQRT_2PI = 1.0 / math.sqrt(2.0 * math.pi)
NEAR_DAYS = 45.0                 # CBOE: keep (nearly) every expiry within this many days
FIT_POINTS = 61                  # points of the fitted smile written to JSON
POOR_FIT_VOLPTS = 3.0            # warn when the SVI rmse exceeds this (vol points)
ATM_WARN_TOL = 2e-4              # warn when |SVI ATM - quoted ATM| exceeds the ATM half-spread by more than this

try:  # US Eastern for CBOE expiry labels
    from zoneinfo import ZoneInfo
    _ET = ZoneInfo("America/New_York")
except Exception:  # pragma: no cover - tzdata missing
    from .sources.cboe import ET as _ET


def year_frac(t0: datetime, t1: datetime) -> float:
    """ACT/365 year fraction between two tz-aware instants (negative if t1 < t0)."""
    return (t1 - t0).total_seconds() / YEAR_S


def expiry_label(expiry: datetime, venue: str) -> str:
    """Calendar date of the expiry as the venue names it: New York date for CBOE, UTC date otherwise."""
    if venue == "cboe":
        return expiry.astimezone(_ET).date().isoformat()
    return expiry.astimezone(timezone.utc).date().isoformat()


# ----------------------------------------------------------------------------
# expiry selection (DESIGN.md §5.2)
# ----------------------------------------------------------------------------
def third_friday(y: int, m: int) -> date:
    d = date(y, m, 15)
    return d + timedelta(days=(4 - d.weekday()) % 7)


def last_friday(y: int, m: int) -> date:
    nxt = date(y + (m == 12), m % 12 + 1, 1)
    d = nxt - timedelta(days=1)
    return d - timedelta(days=(d.weekday() - 4) % 7)


def is_monthly(d: date, venue: str) -> bool:
    """Standard monthly: CBOE third Friday (or the Thursday before it when the
    Friday is an exchange holiday); crypto venues the last Friday of the month."""
    ref = third_friday(d.year, d.month) if venue == "cboe" else last_friday(d.year, d.month)
    return abs((d - ref).days) <= 1


def select_expiries(chain: OptionChain, now: datetime, params: Params = PARAMS) -> list[datetime]:
    """Candidate expiries in PRIORITY order (the slice builder takes them in this
    order until ``max_expiries`` slices fit, so a failed slice is back-filled).

    Eligible: settles after ``now`` (a stale chain can list an expiry that has
    already settled), ``min_days <= days <= 365 max_years`` (days from as_of) and
    at least 2*min_quotes_per_slice two-sided quotes. Priority tiers, each in
    date order:
      0. the first two expiries and the furthest one (anchors the long end);
      1. weeklies within 45d (the last expiry of each ISO week) and quarter-month
         (Mar/Jun/Sep/Dec) monthlies beyond 45d;
      2. other monthlies beyond 45d;
      3. remaining expiries within 45d (dailies);
      4. anything else (end-of-quarter, odd weeklies beyond 45d).
    """
    by_exp: dict[datetime, int] = {}
    for q in chain.quotes:
        if q.bid is not None and q.ask is not None:
            by_exp[q.expiry] = by_exp.get(q.expiry, 0) + 1
    cands = []
    for e, n2 in by_exp.items():
        days = year_frac(chain.as_of, e) * 365.0
        if e <= now or days < params.min_days or days > params.max_years * 365.0:
            continue
        if n2 < 2 * params.min_quotes_per_slice:
            continue
        cands.append((e, days, date.fromisoformat(expiry_label(e, chain.venue))))
    cands.sort(key=lambda t: t[0])
    if not cands:
        return []
    near = [c for c in cands if c[1] <= NEAR_DAYS]
    far = [c for c in cands if c[1] > NEAR_DAYS]
    tier: dict[datetime, int] = {}
    for c in near[:2]:
        tier[c[0]] = 0
    tier[cands[-1][0]] = 0
    last_of_week: dict[tuple, tuple] = {}
    for c in near:
        wk = c[2].isocalendar()[:2]
        if wk not in last_of_week or c[0] > last_of_week[wk][0]:
            last_of_week[wk] = c
    for c in last_of_week.values():
        tier.setdefault(c[0], 1)
    for c in far:
        if is_monthly(c[2], chain.venue):
            tier.setdefault(c[0], 1 if c[2].month in (3, 6, 9, 12) else 2)
    for c in near:
        tier.setdefault(c[0], 3)
    for c in far:
        tier.setdefault(c[0], 4)
    return [c[0] for c in sorted(cands, key=lambda c: (tier[c[0]], c[0]))]


# ----------------------------------------------------------------------------
# one slice
# ----------------------------------------------------------------------------
class SliceError(RuntimeError):
    """This expiry cannot be fitted (reason in the message)."""


@dataclass
class Slice:
    expiry: datetime
    label: str                      # YYYY-MM-DD (venue's calendar)
    T: float                        # years from as_of
    F: float                        # forward, venue frame (USD)
    df: float                       # discount factor to expiry
    r_implied: float | None         # -ln(df)/T (None for crypto: r = 0 by convention)
    fwd_method: str                 # 'venue' | 'pcp' | 'pcp_fixed_rate' | 'spot_carry'
    params: SVIParams
    info: dict
    rows: list[dict]                # filtered OTM quotes (venue frame)
    k_lo: float                     # quoted log-moneyness range
    k_hi: float
    k_valid: tuple = (math.nan, math.nan)   # data-supported range (density / butterfly / surface)
    metrics: dict = field(default_factory=dict)
    density: dict | None = None
    arb: dict = field(default_factory=dict)
    venue_atm_iv: float | None = None
    fwd_info: dict = field(default_factory=dict)

    @property
    def days(self) -> float:
        return self.T * 365.0

    @property
    def atm_iv(self) -> float:
        return float(self.metrics.get("atm_iv", math.nan))

    def iv(self, k) -> np.ndarray:
        return svi_iv(k, self.T, self.params)


def _two_sided(q: OptionQuote) -> bool:
    return q.bid is not None and q.ask is not None and q.ask >= q.bid > 0


def slice_forward(chain: OptionChain, expiry: datetime, quotes: list[OptionQuote], T: float,
                  params: Params = PARAMS) -> dict:
    """Forward and discount factor for one expiry.

    * Deribit / Bybit (crypto): the venue's per-expiry ``underlying_price``
      (median over the expiry's rows); df = 1 (r = 0, the venue's convention).
    * CBOE (American): F from put-call parity near the money
      (:func:`core.forward.implied_forward`) with the discount factor FIXED at
      df = exp(-rate_fallback T). The free regression's df is biased by the
      early-exercise premium of in-the-money puts (it rises with K, steepening
      C - P): on 2026-12-11 it implied NEGATIVE rates for long-dated GLD/SPY
      (df up to 1.03) and the resulting IV error reached ~1 vol pt. The
      regression's rate is kept as a diagnostic (``r_pcp``). A forward
      implausibly far from spot (|ln F/S| > 0.10 + 0.20 T) is replaced by spot
      carry at the fixed rate and flagged.
    Returns {"F", "df", "r_implied", "method", "n_pairs", "note", "r_pcp"}.
    """
    if chain.venue != "cboe":
        F = chain.forwards.get(expiry)
        if not (F and F > 0):
            ups = [q.underlying_px for q in quotes if q.underlying_px]
            F = float(np.median(ups)) if ups else chain.spot
        if not (F and F > 0):
            raise SliceError("no forward")
        return {"F": float(F), "df": 1.0, "r_implied": None, "method": "venue", "n_pairs": None, "note": None,
                "r_pcp": None}
    calls = {q.strike: q for q in quotes if q.cp == "C" and _two_sided(q)}
    puts = {q.strike: q for q in quotes if q.cp == "P" and _two_sided(q)}
    Ks = sorted(set(calls) & set(puts))
    cm = [0.5 * (calls[k].bid + calls[k].ask) for k in Ks]
    pm = [0.5 * (puts[k].bid + puts[k].ask) for k in Ks]
    cs = [calls[k].ask - calls[k].bid for k in Ks]
    ps = [puts[k].ask - puts[k].bid for k in Ks]
    free = implied_forward(Ks, cm, pm, T, chain.spot, call_spreads=cs, put_spreads=ps,
                           rate_fallback=params.rate_fallback)
    r_pcp = free.get("r_implied") if free.get("method") == "pcp" else None
    res = implied_forward(Ks, cm, pm, T, chain.spot, call_spreads=cs, put_spreads=ps,
                          rate_fallback=params.rate_fallback, fixed_rate=params.rate_fallback)
    F, df = res.get("F"), res.get("df")
    if not (F is not None and math.isfinite(F) and F > 0 and df is not None and math.isfinite(df) and df > 0):
        raise SliceError(f"forward failed ({res.get('method')})")
    note = None
    S = chain.spot
    if S and S > 0 and abs(math.log(F / S)) > 0.10 + 0.20 * T:
        note = f"parity forward {F:.6g} implausible vs spot {S:.6g}; using spot carry"
        df = math.exp(-params.rate_fallback * T)
        F = S / df
        res = dict(res, method="spot_carry")
    r_impl = -math.log(df) / T
    return {"F": float(F), "df": float(df), "r_implied": float(r_impl), "method": res["method"],
            "n_pairs": res.get("n_pairs"), "note": note,
            "r_pcp": float(r_pcp) if r_pcp is not None and math.isfinite(r_pcp) else None}


def prepare_quotes(quotes: list[OptionQuote], F: float, df: float, T: float,
                   params: Params = PARAMS) -> list[dict]:
    """OTM, two-sided, filtered quotes with bid/mid/ask implied vols (DESIGN.md §5.2).

    OTM: puts with K < F, calls with K >= F. Filters: bid and ask present and
    not crossed, mid >= ``min_mid_usd``, (ask-bid)/mid <= ``max_rel_spread``,
    mid inside the no-arbitrage band (else its IV is nan), ``iv_floor <=
    mid_iv <= iv_cap``, wing quotes no cheaper than a nearer quote dropped
    (:func:`_drop_price_floor_runs`) and |k| <= ``max_abs_k_sigmas`` *
    atm_guess * sqrt(T), atm_guess = median mid IV of the 3 quotes nearest the
    forward.
    """
    rows = []
    for q in quotes:
        K = q.strike
        if not (K and K > 0) or q.cp != ("P" if K < F else "C") or not _two_sided(q):
            continue
        bid, ask = float(q.bid), float(q.ask)
        mid = 0.5 * (bid + ask)
        if mid < params.min_mid_usd or (ask - bid) / mid > params.max_rel_spread:
            continue
        mid_iv = implied_vol_black76(mid, F, K, T, q.cp, df)
        if not (math.isfinite(mid_iv) and params.iv_floor <= mid_iv <= params.iv_cap):
            continue
        bid_iv = implied_vol_black76(bid, F, K, T, q.cp, df)
        ask_iv = implied_vol_black76(ask, F, K, T, q.cp, df)
        rows.append({
            "K": float(K), "k": math.log(K / F), "cp": q.cp, "bid": bid, "ask": ask, "mid": mid,
            "bid_iv": bid_iv, "mid_iv": mid_iv, "ask_iv": ask_iv,
            "venue_iv": q.venue_iv, "oi": q.open_interest, "volume": q.volume, "symbol": q.symbol,
        })
    if not rows:
        return rows
    rows.sort(key=lambda r: r["K"])
    rows = _drop_price_floor_runs(rows)
    near = sorted(rows, key=lambda r: abs(r["k"]))[:3]
    atm_guess = float(np.median([r["mid_iv"] for r in near]))
    lim = params.max_abs_k_sigmas * atm_guess * math.sqrt(T)
    return [r for r in rows if abs(r["k"]) <= lim]


def _drop_price_floor_runs(rows: list[dict]) -> list[dict]:
    """Drop wing quotes that are no cheaper than a quote nearer the money.

    An OTM option further from the forward must be strictly cheaper (calls fall
    in K, puts rise). Deep-wing quotes stuck at the tick floor (e.g. a run of
    SPY calls all 0.02 x 0.03) carry no information, and inverting a constant
    price across rising strikes manufactures a steep artificial IV upturn —
    which then shows up as call-spread "arbitrage" in the fit. Walking outwards
    from the forward on each side, keep a quote only if its mid is strictly
    below the last kept quote's mid (ties are dropped)."""
    calls = [r for r in rows if r["cp"] == "C"]             # ascending K = moving away
    puts = [r for r in rows if r["cp"] == "P"][::-1]        # descending K = moving away
    keep = []
    for side in (puts, calls):
        last = None
        for r in side:
            if last is None or r["mid"] < last["mid"]:
                keep.append(r)
                last = r
    keep.sort(key=lambda r: r["K"])
    return keep


def _fit_weights(rows: list[dict]) -> np.ndarray:
    """IV-space weights 1/max(ask_iv - bid_iv, 0.005) (DESIGN.md §5.2); a missing side
    uses twice the distance from mid to the other side."""
    w = []
    for r in rows:
        b, m, a = r["bid_iv"], r["mid_iv"], r["ask_iv"]
        if math.isfinite(a) and math.isfinite(b):
            s = a - b
        elif math.isfinite(a):
            s = 2.0 * (a - m)
        elif math.isfinite(b):
            s = 2.0 * (m - b)
        else:
            s = 0.10
        w.append(1.0 / max(s, 0.005))
    return np.asarray(w, dtype=float)


def _interp_at_zero(ks, vals) -> float | None:
    """Linear interpolation of vals(k) at k = 0 (None if 0 is not bracketed)."""
    pts = sorted((k, v) for k, v in zip(ks, vals) if v is not None and math.isfinite(v) and v > 0)
    lo = [p for p in pts if p[0] <= 0]
    hi = [p for p in pts if p[0] >= 0]
    if not lo or not hi:
        return None
    (k0, v0), (k1, v1) = lo[-1], hi[0]
    if k1 == k0:
        return float(v0)
    return float(v0 + (v1 - v0) * (0.0 - k0) / (k1 - k0))


def _rows_arrays(rows: list[dict]) -> tuple[list, list, list, list]:
    """(k, mid_iv, bid_iv, ask_iv) lists of filtered quote rows, for the model-free estimators."""
    return ([r["k"] for r in rows], [r["mid_iv"] for r in rows],
            [r["bid_iv"] for r in rows], [r["ask_iv"] for r in rows])


def slice_metrics(T: float, F: float, df: float, p: SVIParams, rows: list[dict] | None = None) -> dict:
    """Per-slice smile metrics (forward deltas, DESIGN.md §5.2).

    From the fitted SVI: atm_iv = sigma(k=0); rr25 = sigma(25d call) - sigma(25d
    put); bf25 = (sigma25c + sigma25p)/2 - atm (likewise 10d); skew_slope =
    d sigma/dk at k=0 = w'(0) / (2 sqrt(w(0) T)).

    With ``rows`` (the slice's filtered quotes), the published ATM / RR / BF are
    the HEADLINE pillars of :func:`core.interp.market_pillars`: each SVI pillar
    (k = 0 and the smile-consistent 25/10-delta strikes) is pulled back into the
    model-free value read off the quotes +- ``interp.pillar_tolerance`` where
    quotes bracket the pillar, and kept as fitted elsewhere. Raw SVI is a
    5-parameter curve and on tight, dense chains sits ~0.5 vol pt under the
    quoted ATM with a 25d butterfly about twice the market's; the quotes win
    there. Extra keys then: ``atm_iv_svi`` (the raw SVI ATM), ``atm_iv_mkt``
    (model-free ATM, nan if not bracketed), ``atm_half_spread`` (half the ATM
    bid/ask in vol), ``pillar_source`` ({pillar: "fit" | "market"}) and the
    headline wing vols ``iv25c, iv25p, iv10c, iv10p`` (for cm30).

    straddle = the ATM-forward CALL + PUT (K = F) = black76(F, F, T, atm, 'C', df)
    + black76(F, F, T, atm, 'P', df) = 2 df F (2 N(atm sqrt(T)/2) - 1) (USD,
    venue frame), with atm the published (headline) ATM vol. At K = F the call
    and the put are worth the same, each df F (2 N(sd/2) - 1) with sd = atm
    sqrt(T), so one of them alone is HALF the straddle. implied_move_pct =
    straddle / (df F) = 2 (2 N(sd/2) - 1) = E|S_T - F| / F under the lognormal:
    the market's expected ABSOLUTE move, about sqrt(2/pi) sd ~ 0.80 sd (so the
    1-sd move ``sd_move`` is ~1.25x it).
    """
    atm = float(svi_iv(0.0, T, p))
    out = {"atm_iv": atm, "atm_iv_svi": atm}
    for d in (25, 10):
        kc = delta_to_k(d / 100.0, T, p, "C")
        kp = delta_to_k(-d / 100.0, T, p, "P")
        vc = float(svi_iv(kc, T, p)) if math.isfinite(kc) else math.nan
        vp = float(svi_iv(kp, T, p)) if math.isfinite(kp) else math.nan
        out[f"iv{d}c"], out[f"iv{d}p"] = vc, vp
        out[f"rr{d}"] = vc - vp
        out[f"bf{d}"] = 0.5 * (vc + vp) - atm
        out[f"k{d}c"], out[f"k{d}p"] = kc, kp
    if rows:
        try:
            kq, ivq, bq, aq = _rows_arrays(rows)
            mp = market_pillars(kq, ivq, T, bq, aq, svi=p)
            head = mp["headline"]
            if math.isfinite(head.get("atm_iv", math.nan)) and head["atm_iv"] > 0:
                for key in ("atm_iv", "iv25c", "iv25p", "rr25", "bf25", "iv10c", "iv10p", "rr10", "bf10"):
                    out[key] = float(head[key])
                out["pillar_source"] = dict(mp["source"])
            out["atm_iv_mkt"] = float(mp["atm_iv"])
            out["atm_half_spread"] = float(mp["atm_half_spread"])
        except Exception as exc:  # noqa: BLE001 - the SVI pillars stand if the quotes cannot be read
            log.warning("model-free pillars failed: %s: %s", type(exc).__name__, exc)
    out.setdefault("atm_iv_mkt", math.nan)
    out.setdefault("atm_half_spread", math.nan)
    out.setdefault("pillar_source", None)
    atm = out["atm_iv"]
    w0, w1, _ = svi_w_derivs(0.0, p)
    w0, w1 = float(w0), float(w1)
    out["skew_slope"] = w1 / (2.0 * math.sqrt(w0 * T)) if w0 > 0 else math.nan
    if math.isfinite(atm) and atm > 0:
        # call + put at K = F: each leg is 2N(sd/2) - 1 = erf(sd / (2 sqrt 2)) of df*F
        # (erf avoids the cancellation of 2N(x) - 1 for short expiries); the straddle is twice that
        move = 2.0 * math.erf(atm * math.sqrt(T) / (2.0 * math.sqrt(2.0)))
        out["implied_move_pct"] = move
        out["straddle"] = df * F * move
        out["sd_move"] = atm * math.sqrt(T)                 # 1-sd log move to expiry
    else:
        out["implied_move_pct"] = out["straddle"] = out["sd_move"] = math.nan
    return out


ARB_G_FLOOR = 1e-4       # g(k) >= this on the check grid in the arbitrage-free refit
ARB_LEE_MAX = 1.98       # wing slope b(1+|rho|) <= this (strictly inside Lee's 2, so g(+-inf) > 0)
ARB_CDF_TOL = 1e-5       # vertical-spread check: -tol <= cdf <= 1 + tol (dC/dK off by < 1e-5 df)
KINK_SIGMA_FRAC = 0.05   # SVI sigma below this x sqrt(w_atm) is a degenerate kink (a spike in the density)
ARB_BAND_W = 100.0       # weight of (vol pts outside the ATM band)^2 in the repair (objective is in vol pts^2)


def svi_cdf(k, p: SVIParams) -> np.ndarray:
    """Risk-neutral cdf P(S_T < F e^k) implied by an SVI slice (UNclipped):
    N(-d2) + n(d2) w'(k) / (2 sqrt w), d2 = -k/sqrt(w) - sqrt(w)/2. Equals
    1 + dC/dK / df, so values outside [0, 1] mean call-spread arbitrage."""
    w, w1, _ = svi_w_derivs(k, p)
    with np.errstate(all="ignore"):
        sw = np.sqrt(np.where(w > 0, w, np.nan))
        kk = np.asarray(k, dtype=float)
        d2 = -kk / sw - 0.5 * sw
        return ndtr(-d2) + _INV_SQRT_2PI * np.exp(-0.5 * d2 * d2) * w1 / (2.0 * sw)


def arb_check(p: SVIParams, k_range: tuple[float, float], n: int = 2001) -> dict:
    """Static-arbitrage check of one slice on ``k_range``: butterfly (Gatheral g >= 0,
    i.e. density >= 0) AND vertical spreads (0 <= cdf <= 1, i.e. -df <= dC/dK <= 0).
    Returns {"ok", "butterfly_ok", "vertical_ok", "min_g", "k_at_min", "cdf_min", "cdf_max",
    "k_at_cdf" (worst cdf violation, nan if none)}."""
    bf = butterfly_check(p, k_range, n=n)
    kg = np.linspace(k_range[0], k_range[1], n)
    c = svi_cdf(kg, p)
    c = np.where(np.isfinite(c), c, np.nan)
    cmin = float(np.nanmin(c)) if np.any(np.isfinite(c)) else math.nan
    cmax = float(np.nanmax(c)) if np.any(np.isfinite(c)) else math.nan
    vert = bool(math.isfinite(cmin) and cmin >= -ARB_CDF_TOL and cmax <= 1.0 + ARB_CDF_TOL)
    k_cdf = math.nan
    if not vert and np.any(np.isfinite(c)):
        excess = np.where(np.isfinite(c), np.maximum(c - 1.0, -c), np.inf)
        k_cdf = float(kg[int(np.argmax(excess))])
    return {"ok": bool(bf["ok"]) and vert, "butterfly_ok": bool(bf["ok"]), "vertical_ok": vert,
            "min_g": bf["min_g"], "k_at_min": bf["k_at_min"], "cdf_min": cmin, "cdf_max": cmax,
            "k_at_cdf": k_cdf}


def valid_k_range(p: SVIParams, T: float, k_lo: float, k_hi: float) -> tuple[float, float]:
    """Data-supported log-moneyness range of a slice: the quoted range widened by
    one local sd (sd = sqrt(w_atm) = atm vol * sqrt(T)), at least +-3 sd so
    the body of the distribution is always shown, and never beyond +-6 sd of
    a flat smile nor |k| > 5. The density, the arbitrage checks and the 3-D
    surface live on this range.

    Why not the whole real line: raw SVI is poorly identified outside the
    quotes — on a 3-day SPY smile quoted on k in [-0.06, 0.03] it can put its
    vertex at k = 0.09 with a wing on Lee's bound (IV 260 % just past the last
    quote), harmless inside the data but a negative "density" outside it. The
    Breeden-Litzenberger cdf at a strike depends only on w and w' there, so the
    tail masses beyond the range (``cdf`` at the ends) remain meaningful.
    """
    w0 = float(svi_w(0.0, p))
    sd = math.sqrt(w0) if w0 > 0 else 0.1 * math.sqrt(T)
    lo, hi = min(k_lo - sd, -3.0 * sd), max(k_hi + sd, 3.0 * sd)
    lo, hi = max(lo, -6.0 * sd - 0.5 * w0, -5.0), min(hi, 6.0 * sd - 0.5 * w0, 5.0)
    if not hi > lo:
        lo, hi = k_lo, k_hi
    return lo, hi


def slice_density(p: SVIParams, F: float, k_range: tuple[float, float], n: int) -> dict:
    """Risk-neutral density of S_T on ``n`` points uniform in k over ``k_range``.

    The cdf is the exact SVI Breeden-Litzenberger cdf (:func:`svi_cdf`), clipped
    to [0, 1] and made monotone; the pdf of each point is the cdf increment over
    its cell (edges half-way between points) divided by the cell width in USD.
    So the plotted pdf integrates EXACTLY to the probability inside the range
    (no under-resolved spikes), and ``tail_lo`` / ``tail_hi`` are the masses
    beyond it. Units: K in USD (venue frame), pdf per USD, cdf probability.
    """
    k = np.linspace(k_range[0], k_range[1], n)
    h = np.diff(k)
    edges = np.concatenate(([k[0] - 0.5 * h[0]], k[:-1] + 0.5 * h, [k[-1] + 0.5 * h[-1]]))
    def mono(c):
        c = np.where(np.isfinite(c), c, 0.0)
        return np.maximum.accumulate(np.clip(c, 0.0, 1.0))
    ce = mono(svi_cdf(edges, p))
    K, Ke = F * np.exp(k), F * np.exp(edges)
    pdf = np.diff(ce) / np.diff(Ke)
    cdf = mono(svi_cdf(k, p))
    cdf = np.clip(cdf, ce[:-1], ce[1:])          # consistent with the cell masses
    mass = float(ce[-1] - ce[0])
    mean = float(np.sum(K * np.diff(ce)) / mass) if mass > 0 else math.nan
    return {"K": K, "pdf": pdf, "cdf": cdf, "k": k, "mass": mass, "mean_body": mean,
            "tail_lo": float(ce[0]), "tail_hi": float(1.0 - ce[-1])}


def _rmse_volpts(p: SVIParams, k, iv, T, om) -> float:
    fit = np.asarray(svi_iv(k, T, p), dtype=float)
    e = np.where(np.isfinite(fit), fit - iv, 1.0)
    return float(100.0 * math.sqrt(np.sum(om * e * e) / np.sum(om)))


def _regular_start(k, iv, T, om, sigma_min) -> SVIParams | None:
    """A well-conditioned SVI start: vertex at the lowest-IV quote, curvature
    sigma = max(sqrt(w_atm)/2, sigma_min), then (a, b, rho) by the exact inner
    least squares of the quasi-explicit method (``core.svi._inner``)."""
    from .core import svi as _svi
    try:
        i = int(np.argmin(iv))
        m = float(k[i])
        w0 = float(np.interp(0.0, np.sort(k), (iv * iv * T)[np.argsort(k)]))
        s = max(0.5 * math.sqrt(max(w0, 1e-12)), sigma_min, 1e-4)
        w_obs = iv * iv * T
        om_w = om / (2.0 * iv * T) ** 2
        _, a, u, v = _svi._inner(m, s, k, w_obs, om_w)
        p = _svi._raw_from_quasi(a, u, v, m, s)
        return p if p.is_finite() else None
    except Exception:  # noqa: BLE001
        return None


def arbfree_refit(p0: SVIParams, k, iv, T: float, weights, k_check, *,
                  sigma_min: float = 0.0, atm_band=None) -> tuple[SVIParams, float] | None:
    """Refit raw SVI free of static arbitrage on ``k_check``.

    Same weighted IV least squares as :func:`core.svi.fit_svi` (vol pts^2),
    subject to, on ``k_check``: Gatheral's g(k) >= ARB_G_FLOOR (density >= 0)
    and 0 <= cdf <= 1 (no call-spread arbitrage); plus a + b s sqrt(1-rho^2)
    >= 0, b(1+|rho|) <= 1.98 (just inside Lee's bound, which makes g positive
    at +-infinity) and SVI sigma >= ``sigma_min`` (no degenerate kink).
    Solved as a quadratic-penalty continuation — bounded L-BFGS-B on
    objective + mu * sum(violation^2), mu raised x10 until feasible — far more
    robust here than SLSQP with hundreds of numerically differentiated
    constraints. Starts: the unconstrained fit, damped copies (wings scaled by
    0.8 / 0.5, ATM variance kept) and a regular start (:func:`_regular_start`);
    the search stops early once a feasible fit is within ~5 % RMSE of the
    unconstrained one. Returns (params, rmse in vol pts) of the best feasible solution, or None.

    ``atm_band`` (iv_lo, iv_hi), e.g. the ATM bid/ask band the first fit was
    held to (:func:`core.svi.market_atm`): adds ARB_BAND_W x (vol pts outside
    the band)^2 so the repair does not push the ATM back out of the market. It
    is a soft term with a fixed weight, NOT scaled by the continuation's mu and
    not part of feasibility, so no-arbitrage always wins a conflict.
    """
    from scipy.optimize import minimize

    from .core.svi import g_function

    k = np.asarray(k, dtype=float)
    iv = np.asarray(iv, dtype=float)
    om = np.asarray(weights, dtype=float)
    om = om / om.mean()
    kc = np.asarray(k_check, dtype=float)
    # Feasibility is confirmed on the SAME dense grid arb_check uses, not just on k_check: g can dip
    # below zero between coarse nodes (seen on CI: coarse min g 6.5e-5, fine 1.6e-5 locally and < 0 on
    # another BLAS). When that happens the penalty switches to the dense grid (state["kc"]).
    k_rng = (float(kc.min()), float(kc.max()))
    kc_dense = np.unique(np.concatenate([kc, np.linspace(k_rng[0], k_rng[1], 2001)]))
    state = {"kc": kc}
    kmin, kmax = float(k.min()), float(k.max())
    span = max(kmax - kmin, 1e-3)
    wmax = float(np.max(iv * iv * T))
    s_lo = max(1e-4, 1e-3 * span, sigma_min)
    bounds = [(-10.0 * wmax - 1.0, 10.0 * wmax + 1.0), (0.0, 2.0), (-0.999, 0.999),
              (kmin - span, kmax + span), (s_lo, max(3.0 * span, 0.05, 2.0 * p0.sigma, 2.0 * s_lo))]

    def P(x):
        return SVIParams(float(x[0]), float(x[1]), float(x[2]), float(x[3]), float(x[4]))

    def obj(x):
        w = np.asarray(svi_w(k, P(x)), dtype=float)
        fit = np.sqrt(np.maximum(w, 1e-14) / T)
        e = fit - iv
        return float(1e4 * np.sum(om * e * e) / om.sum())

    def violation(x):
        pp = P(x)
        kcur = state["kc"]
        g = np.asarray(g_function(kcur, pp), dtype=float)
        g = np.where(np.isfinite(g), g, -1.0)
        c = np.asarray(svi_cdf(kcur, pp), dtype=float)
        c = np.where(np.isfinite(c), c, 2.0)
        v1 = np.maximum(ARB_G_FLOOR - g, 0.0)
        v4 = 100.0 * (np.maximum(c - 1.0, 0.0) + np.maximum(-c, 0.0))   # scaled: 1e-2 of cdf ~ 1 of g
        v2 = max(0.0, -(pp.a + pp.b * pp.sigma * math.sqrt(max(0.0, 1.0 - pp.rho ** 2))))
        v3 = max(0.0, pp.b * (1.0 + abs(pp.rho)) - ARB_LEE_MAX)
        # feasible = the actual no-arbitrage conditions (the g floor is only a safety margin)
        feas = (float(g.min()) >= 0.0 and float(v4.max()) <= 100.0 * ARB_CDF_TOL and v2 <= 1e-12
                and pp.b * (1.0 + abs(pp.rho)) <= 2.0)
        return float(np.sum(v1 * v1) + np.sum(v4 * v4) + 100.0 * (v2 * v2 + v3 * v3)), feas

    def band_pen(x):
        # soft ATM-band term with a FIXED weight (not scaled by the continuation's mu, so no-arbitrage
        # always wins a conflict): ARB_BAND_W x (vol pts outside the band)^2
        if atm_band is None:
            return 0.0
        v = atm_band_violation(P(x), T, atm_band)
        return ARB_BAND_W * (100.0 * v) ** 2 if math.isfinite(v) else 0.0

    def soft(x):
        return obj(x) + band_pen(x)

    def clip(x):
        return np.array([min(max(v, lo), hi) for v, (lo, hi) in zip(x, bounds)])

    w0 = float(svi_w(0.0, p0))
    starts = []
    for scale in (1.0, 0.8, 0.5):
        b2 = scale * p0.b
        s2 = max(p0.sigma, s_lo)
        a2 = w0 - b2 * (p0.rho * (-p0.m) + math.sqrt(p0.m ** 2 + s2 ** 2))
        starts.append(clip(np.array([a2, b2, p0.rho, p0.m, s2])))
    reg = _regular_start(k, iv, T, om, s_lo)
    if reg is not None:
        starts.append(clip(np.array([reg.a, reg.b, reg.rho, reg.m, reg.sigma])))
    good_enough = 1.1 * soft(np.array([p0.a, p0.b, p0.rho, p0.m, p0.sigma])) + 0.01   # vol pts^2
    best = None
    for x in starts:
        if best is not None and best[0] <= good_enough:
            break                     # a repair this close to the unconstrained fit: stop searching
        mu = 1e2
        for _ in range(7):
            try:
                res = minimize(lambda z: soft(z) + mu * violation(z)[0], x, method="L-BFGS-B", bounds=bounds,
                               options={"maxiter": 500})
                x = clip(res.x)
            except Exception:  # noqa: BLE001
                break
            _, feas = violation(x)
            if feas and not arb_check(P(x), k_rng)["ok"]:
                feas = False                  # feasible on the nodes, not between them: watch every point
                state["kc"] = kc_dense
            if feas:
                f = soft(x)
                if best is None or f < best[0]:
                    best = (f, P(x))
                break
            mu *= 10.0
    if best is None:
        return None
    return best[1], _rmse_volpts(best[1], k, iv, T, om)


def build_slice(chain: OptionChain, expiry: datetime, quotes: list[OptionQuote],
                params: Params = PARAMS) -> Slice:
    """Forward -> filtered quotes -> IVs -> SVI fit -> arbitrage repair -> metrics ->
    density for one expiry. Raises :class:`SliceError` when the expiry cannot be fitted.
    """
    T = year_frac(chain.as_of, expiry)
    if not (T > 0):
        raise SliceError("expired")
    fw = slice_forward(chain, expiry, quotes, T, params)
    F, df = fw["F"], fw["df"]
    rows = prepare_quotes(quotes, F, df, T, params)
    if len(rows) < params.min_quotes_per_slice:
        raise SliceError(f"only {len(rows)} usable OTM quotes")
    if not any(r["cp"] == "P" for r in rows) or not any(r["cp"] == "C" for r in rows):
        raise SliceError("quotes on one side of the forward only")
    k = np.array([r["k"] for r in rows])
    iv = np.array([r["mid_iv"] for r in rows])
    wts = _fit_weights(rows)
    # the ATM bid/ask band read off the quotes nearest the forward: the fit is held inside it
    # (raw SVI otherwise trades the ATM against the wings on tight chains; DESIGN.md §4 as built)
    band = market_atm(*_rows_arrays(rows))["band"]
    p, info = fit_svi(k, iv, T, weights=wts, atm_band=band)
    if not info.get("success") or not p.is_finite():
        raise SliceError(f"SVI fit failed: {info.get('message')}")
    out_idx = set(info.get("outliers") or [])
    for i, r in enumerate(rows):
        r["outlier"] = i in out_idx
    k_lo, k_hi = float(k.min()), float(k.max())

    # ---- static arbitrage (butterfly + vertical) on the data-supported range; repair if needed ----
    w0 = float(svi_w(0.0, p))
    sigma_min = KINK_SIGMA_FRAC * math.sqrt(max(w0, 0.0))
    kv = valid_k_range(p, T, k_lo, k_hi)
    chk = arb_check(p, kv)
    info["arbfree_refit"] = False
    kinked = p.sigma < sigma_min
    if not chk["ok"] or kinked:
        keep = np.array([not r["outlier"] for r in rows])
        cur, lo, hi = p, kv[0], kv[1]
        grid = np.linspace(lo, hi, 301)
        rmse0 = float(info.get("rmse_volpts") or 0.0)
        for _ in range(3):        # the refit can move the range or dip between nodes: re-check
            res = arbfree_refit(cur, k[keep], iv[keep], T, wts[keep], grid, sigma_min=sigma_min, atm_band=band)
            if res is None:
                break
            cur, rmse2 = res
            if rmse2 > rmse0 + max(1.5, rmse0):     # a repair that wrecks the fit is not a repair
                break
            lo2, hi2 = valid_k_range(cur, T, k_lo, k_hi)     # the range the result will be used on
            chk2 = arb_check(cur, (lo2, hi2))
            if chk2["ok"]:
                info.update({"rmse_unconstrained": info.get("rmse_volpts"), "rmse_volpts": rmse2,
                             "method": info.get("method", "") + "+arbfree", "arbfree_refit": True})
                p = cur
                break
            lo, hi = min(lo, lo2), max(hi, hi2)
            step = (hi - lo) / 300.0
            bad = [x for x in (chk2["k_at_min"] if not chk2["butterfly_ok"] else math.nan, chk2["k_at_cdf"])
                   if math.isfinite(x)]
            grid = np.unique(np.concatenate([np.linspace(lo, hi, 301)]
                                            + [x + step * np.linspace(-2, 2, 41) for x in bad]))
    fit_iv = np.asarray(svi_iv(k, T, p), dtype=float)
    biv = np.array([r["bid_iv"] if math.isfinite(r["bid_iv"]) else 0.0 for r in rows])
    aiv = np.array([r["ask_iv"] if math.isfinite(r["ask_iv"]) else np.inf for r in rows])
    info["n_in_spread"] = int(np.sum((fit_iv >= biv - 1e-9) & (fit_iv <= aiv + 1e-9)))
    spr = aiv - biv
    info["median_spread_volpts"] = float(100.0 * np.median(spr[np.isfinite(spr)])) if np.any(np.isfinite(spr)) \
        else math.nan
    metrics = slice_metrics(T, F, df, p, rows)
    if not (math.isfinite(metrics["atm_iv"]) and metrics["atm_iv"] > 0):
        raise SliceError("non-positive ATM variance")
    kv = valid_k_range(p, T, k_lo, k_hi)
    chk = arb_check(p, kv)
    dens = slice_density(p, F, kv, params.density_points)
    sl = Slice(expiry=expiry, label=expiry_label(expiry, chain.venue), T=T, F=F, df=df,
               r_implied=fw["r_implied"], fwd_method=fw["method"], params=p, info=info, rows=rows,
               k_lo=k_lo, k_hi=k_hi, k_valid=kv, metrics=metrics, density=dens,
               arb={"butterfly_ok": chk["butterfly_ok"], "vertical_ok": chk["vertical_ok"],
                    "min_g": chk["min_g"], "k_at_min_g": chk["k_at_min"],
                    "calendar_ok": True, "calendar_min_dw": None},
               venue_atm_iv=_interp_at_zero([r["k"] for r in rows], [r["venue_iv"] for r in rows]),
               fwd_info=fw)
    return sl


def build_slices(chain: OptionChain, now: datetime, params: Params = PARAMS,
                 warnings: list[str] | None = None) -> list[Slice]:
    """All fitted slices of a chain, sorted by T (at most ``max_expiries``)."""
    warnings = warnings if warnings is not None else []
    by_exp: dict[datetime, list[OptionQuote]] = {}
    for q in chain.quotes:
        by_exp.setdefault(q.expiry, []).append(q)
    out: list[Slice] = []
    failed = []
    for e in select_expiries(chain, now, params):
        if len(out) >= params.max_expiries:
            break
        try:
            sl = build_slice(chain, e, by_exp.get(e, []), params)
        except SliceError as exc:
            failed.append(f"{expiry_label(e, chain.venue)} ({exc})")
            continue
        except Exception as exc:  # noqa: BLE001 - one bad slice never kills the asset
            log.exception("slice %s failed", e)
            failed.append(f"{expiry_label(e, chain.venue)} ({type(exc).__name__}: {exc})")
            continue
        if sl.fwd_info.get("note"):
            warnings.append(f"{sl.label}: {sl.fwd_info['note']}.")
        out.append(sl)
    if failed:
        warnings.append(f"Skipped {len(failed)} expiry slice(s): " + "; ".join(failed[:4])
                        + (" ..." if len(failed) > 4 else ""))
    out.sort(key=lambda s: s.T)
    repaired = [s for s in out if s.info.get("arbfree_refit")]
    costly = [s for s in repaired
              if s.info.get("rmse_volpts", 0) - (s.info.get("rmse_unconstrained") or 0) > 1.0]
    for s in costly:
        warnings.append(f"{s.label}: removing static arbitrage from the SVI fit cost "
                        f"{s.info['rmse_volpts'] - s.info['rmse_unconstrained']:.1f} vol pts of fit quality.")
    off = []
    for s in out:
        sv, mk, hs = (s.metrics.get(x, math.nan) for x in ("atm_iv_svi", "atm_iv_mkt", "atm_half_spread"))
        # tolerance 0.02 vol pt: a fit held AT the band edge (fit_svi pins exactly, the repair softly) is fine
        if all(isinstance(x, float) and math.isfinite(x) for x in (sv, mk, hs)) and abs(sv - mk) > hs + ATM_WARN_TOL:
            off.append((s.label, abs(sv - mk)))
    if off:
        warnings.append(f"The SVI curve's ATM sits outside the quoted ATM bid/ask on {len(off)} expiry slice(s) "
                        f"({', '.join(x[0] for x in off[:4])}{' ...' if len(off) > 4 else ''}; by up to "
                        f"{100 * max(x[1] for x in off):.1f} vol pts): the published ATM, RR and BF there are read "
                        f"off the quotes, so the smile's fitted line misses them slightly.")
    for s in out:
        if s.info.get("rmse_volpts", 0) > POOR_FIT_VOLPTS:
            n_in, n = s.info.get("n_in_spread", 0), len(s.rows)
            if n and n_in >= 0.8 * n:
                warnings.append(f"{s.label}: SVI fit RMSE to mid {s.info['rmse_volpts']:.1f} vol pts, but the quotes "
                                f"are wide (median bid/ask {s.info.get('median_spread_volpts', math.nan):.0f} vol pts) "
                                f"and the fit stays inside bid/ask on {n_in} of {n}; the smile is loosely pinned.")
            else:
                warnings.append(f"{s.label}: SVI fit RMSE {s.info['rmse_volpts']:.1f} vol pts, inside bid/ask on only "
                                f"{n_in} of {n} quotes — the smile has a shape SVI cannot follow (e.g. an earnings "
                                f"W-shape); read it with care.")
    return out


# ----------------------------------------------------------------------------
# across slices: static arbitrage and grids
# ----------------------------------------------------------------------------
def calendar_flags(slices: list[Slice], warnings: list[str] | None = None) -> None:
    """Calendar-spread check between consecutive slices (in place: ``arb.calendar_ok``
    and ``arb.calendar_min_dw`` on the LATER slice).

    Total variance must not fall with T at fixed k. Checked on the k-range both
    slices actually have quotes for (beyond it the comparison is extrapolation),
    with a tolerance of one fit-RMSE of the shorter slice expressed in total
    variance, 2 sigma T (rmse/100), so fitting noise is not reported as
    arbitrage. The raw minimum difference is reported either way.
    """
    for a, b in zip(slices[:-1], slices[1:]):
        lo, hi = max(a.k_lo, b.k_lo), min(a.k_hi, b.k_hi)
        if not hi > lo:
            lo, hi = -0.02, 0.02
        grid = np.linspace(lo, hi, 41)
        res = calendar_check([(a.T, a.params), (b.T, b.params)], grid)
        if not res:
            continue
        r = res[0]
        tol = 2.0 * a.atm_iv * a.T * max(float(a.info.get("rmse_volpts", 0.0)), 0.25) / 100.0
        ok = bool(r["min_diff"] >= -tol)
        b.arb["calendar_ok"] = ok
        b.arb["calendar_min_dw"] = r["min_diff"]
        if not ok and warnings is not None:
            warnings.append(f"Calendar check: fitted total variance falls from {a.label} to {b.label} by "
                            f"{-r['min_diff']:.2e} near k={r['k_at_min']:+.2f} (beyond fit noise; check the bid/ask "
                            f"before reading it as a tradable calendar arbitrage).")


def surface_grids(slices: list[Slice], params: Params = PARAMS) -> dict:
    """Moneyness and delta grids for the 3-D surface (DESIGN.md §5.5).

    Rows = expiries with days >= ``surface_min_days``. Moneyness grid: k in
    +-min(1.5, k_grid_sigmas * atm * sqrt(T)) of the LONGEST slice, ``m = e^k``
    (K/F). Each row is null outside its data-supported range
    (:func:`valid_k_range`), so short expiries are not shown far out in the
    wings where SVI only extrapolates. Delta grid: call forward deltas
    (0.75 call == 25d put), solved on each fitted smile.
    """
    S = [s for s in slices if s.days >= params.surface_min_days]
    if not S:
        return {"moneyness": None, "delta": None}
    lng = S[-1]
    half = min(1.5, params.k_grid_sigmas * lng.atm_iv * math.sqrt(lng.T))
    half = max(half, 0.05)
    kg = np.linspace(-half, half, params.k_grid_n)
    m_rows = []
    for s in S:
        v = np.asarray(s.iv(kg), dtype=float)
        lo, hi = s.k_valid if all(math.isfinite(x) for x in s.k_valid) else (s.k_lo, s.k_hi)
        mask = (kg < lo) | (kg > hi)
        m_rows.append(np.where(mask, np.nan, v))
    d_rows = []
    for s in S:
        row = []
        for d in params.delta_grid:
            kk = delta_to_k(d, s.T, s.params, "C")
            row.append(float(s.iv(kk)) if math.isfinite(kk) else math.nan)
        d_rows.append(row)
    days = [s.days for s in S]
    return {
        "moneyness": {"k": kg.tolist(), "m": np.exp(kg).tolist(), "days": days,
                      "expiry": [s.label for s in S], "iv": [r.tolist() for r in m_rows]},
        "delta": {"delta": list(params.delta_grid), "days": days, "expiry": [s.label for s in S],
                  "iv": d_rows},
    }


# ----------------------------------------------------------------------------
# JSON records
# ----------------------------------------------------------------------------
def _quote_record(r: dict, sl: Slice, ratio: float) -> dict:
    """One quote for JSON; delta / vega from the FITTED vol at that strike."""
    T, F, df = sl.T, sl.F, sl.df
    sf = float(sl.iv(r["k"]))
    if math.isfinite(sf) and sf > 0:
        v = sf * math.sqrt(T)
        d1 = -r["k"] / v + 0.5 * v
        delta = float(ndtr(d1)) - (0.0 if r["cp"] == "C" else 1.0)
        vega = df * F * _INV_SQRT_2PI * math.exp(-0.5 * d1 * d1) * math.sqrt(T) / 100.0
    else:
        delta = vega = math.nan
    rec = {"K": r["K"], "K_hl": r["K"] * ratio, "k": r["k"], "cp": r["cp"], "bid": r["bid"], "ask": r["ask"],
           "bid_iv": r["bid_iv"], "mid_iv": r["mid_iv"], "ask_iv": r["ask_iv"], "venue_iv": r["venue_iv"],
           "delta": delta, "vega": vega, "oi": r["oi"], "volume": r["volume"]}
    if r.get("outlier"):
        rec["outlier"] = True
    return rec


def slice_record(sl: Slice, ratio: float) -> dict:
    """The per-expiry JSON object of DESIGN.md §7 (term/event fields filled later)."""
    m = sl.metrics
    span = max(sl.k_hi - sl.k_lo, 1e-3)
    kf = np.linspace(sl.k_lo - 0.1 * span, sl.k_hi + 0.1 * span, FIT_POINTS)
    Kf = sl.F * np.exp(kf)
    fit = {"k": kf.tolist(), "K": Kf.tolist(), "K_hl": (Kf * ratio).tolist(),
           "iv": np.asarray(sl.iv(kf), dtype=float).tolist(),
           "delta": np.asarray(k_to_delta(kf, sl.T, sl.params, "C"), dtype=float).tolist()}
    dens = None
    if sl.density is not None and np.all(np.isfinite(sl.density["K"])):
        dens = {"K": sl.density["K"].tolist(), "K_hl": (sl.density["K"] * ratio).tolist(),
                "pdf": sl.density["pdf"].tolist(), "cdf": sl.density["cdf"].tolist(),
                "mass": sl.density["mass"], "tail_lo": sl.density["tail_lo"], "tail_hi": sl.density["tail_hi"]}
    return {
        "expiry": sl.label,
        "expiry_ts": sl.expiry.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "T": sl.T, "days": sl.days,
        "forward": sl.F, "forward_hl": sl.F * ratio, "df": sl.df, "r_implied": sl.r_implied,
        "fwd_method": sl.fwd_method,
        "atm_iv": m["atm_iv"], "rr25": m["rr25"], "bf25": m["bf25"], "rr10": m["rr10"], "bf10": m["bf10"],
        "atm_iv_svi": m.get("atm_iv_svi"), "atm_iv_mkt": m.get("atm_iv_mkt"),
        "atm_half_spread": m.get("atm_half_spread"), "pillar_source": m.get("pillar_source"),
        "skew_slope": m["skew_slope"], "straddle": m["straddle"], "implied_move_pct": m["implied_move_pct"],
        "sd_move_pct": m["sd_move"],
        "fwd_vol": None, "event": False,
        "r_pcp": sl.fwd_info.get("r_pcp"),
        "fit_rmse_volpts": sl.info.get("rmse_volpts"), "n_quotes": len(sl.rows),
        "n_in_spread": sl.info.get("n_in_spread"), "median_spread_volpts": sl.info.get("median_spread_volpts"),
        "fit_method": sl.info.get("method"), "arbfree_refit": bool(sl.info.get("arbfree_refit")),
        "fit_rmse_unconstrained": sl.info.get("rmse_unconstrained"),
        "n_outliers": len(sl.info.get("outliers") or []),
        "venue_atm_iv": sl.venue_atm_iv,
        "k_valid": [sl.k_valid[0], sl.k_valid[1]],
        "svi": sl.params.to_dict(),
        "arb": dict(sl.arb),
        "quotes": [_quote_record(r, sl, ratio) for r in sl.rows],
        "fit": fit,
        "density": dens,
    }


def cross_quotes(cross: OptionChain, expiry: datetime, ratio_cross: float,
                 params: Params = PARAMS) -> list[dict]:
    """Cross-venue overlay rows for one expiry (same settlement instant), in the HL frame.

    OTM w.r.t. the cross venue's own forward; ``iv`` = mid IV from its bid/ask
    when two-sided and valid, else the venue mark IV (``src: 'mark'``).
    ``K_hl = K * ratio_cross`` with ratio_cross = HL mid / cross-venue spot.
    """
    qs = [q for q in cross.quotes if q.expiry == expiry]
    if not qs:
        return []
    T = year_frac(cross.as_of, expiry)
    F = cross.forwards.get(expiry) or cross.spot
    if not (T > 0 and F and F > 0):
        return []
    out = []
    for q in sorted(qs, key=lambda q: q.strike):
        K = q.strike
        if q.cp != ("P" if K < F else "C"):
            continue
        iv, src, biv, aiv = math.nan, "mid", math.nan, math.nan
        if _two_sided(q):
            mid = 0.5 * (q.bid + q.ask)
            if (q.ask - q.bid) / mid <= params.max_rel_spread:
                iv = implied_vol_black76(mid, F, K, T, q.cp, 1.0)
                biv = implied_vol_black76(q.bid, F, K, T, q.cp, 1.0)
                aiv = implied_vol_black76(q.ask, F, K, T, q.cp, 1.0)
        if not (math.isfinite(iv) and params.iv_floor <= iv <= params.iv_cap):
            if q.venue_iv and params.iv_floor <= q.venue_iv <= params.iv_cap:
                iv, src = q.venue_iv, "mark"
            else:
                continue
        out.append({"venue": cross.venue, "K": K, "K_hl": K * ratio_cross, "k": math.log(K / F), "cp": q.cp,
                    "iv": iv, "bid_iv": biv, "ask_iv": aiv, "src": src})
    return out


def svi_total_variance(sl: Slice, k=0.0) -> float:
    return float(svi_w(k, sl.params))
