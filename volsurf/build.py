"""Build the dashboard data: fetch -> surfaces -> analytics -> JSON (DESIGN.md §7, §10).

    .venv/bin/python -m volsurf.build --out docs/data [--only BTC,MU]
        [--fallback-url URL] [--history-url URL] [--no-history]

* Every venue chain is fetched ONCE per build even when several assets share
  it (the Deribit USDC book serves HYPE and SOL); Hyperliquid perps once per
  dex. Hyperliquid requests are spaced out and kept under a rate-limit weight
  budget (:class:`Fetcher`; a full build weighs ~1k of the venue's 1200/min).
* Per-asset isolation: any failure -> reuse the previous snapshot (``--fallback-url``
  if given, else the existing local ``<out>/<ID>.json``) with status "stale"
  (its original as_of is kept), else status "error" with the (redacted) message.
* History: ``--history-url`` (the deployed history.json) seeds history.json.
  A 404 starts fresh (first deploy); any other failure aborts the build
  (exit code 2) so a transient outage can never deploy a wiped history.
* Exit codes: 0 ok (some assets may be stale/error), 1 every requested asset
  errored, 2 the deployed history could not be read.
* Output JSON is compact, NaN/inf-free (mapped to null) and rounded: prices
  and generic numbers to 6 significant figures, vols / probabilities to 5
  decimals (:func:`sanitize`).

Public endpoints only; no keys, no environment lookups (DESIGN.md §1). Logs
carry asset ids and counts, never full URLs with query strings.
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import pathlib
import re
import sys
import time
from collections import deque
from datetime import date, datetime, timedelta, timezone

import numpy as np

from . import __version__, analytics, narrative, realized, surface
from .config import HL_FUNDING_BASELINE_HOURLY, PARAMS, UNIVERSE, UNIVERSE_BY_ID, AssetSpec, Params
from .http import HttpError, get_json
from .sources import SourceError
from .sources import bybit, cboe, deribit
from .sources import hyperliquid as hl
from .types import Candle, OptionChain, PerpSnapshot

log = logging.getLogger("volsurf.build")

DAY_MS = 86_400_000
HL_MIN_GAP_S = 0.6          # spacing between Hyperliquid requests made by the build
# Hyperliquid rate limit: 1200 weight / minute / IP, shared by every client on the IP.
# Every /info request we make weighs 20; candleSnapshot adds 1 per 60 rows returned
# (a 366-day 1d window weighs ~27). The Fetcher keeps the trailing-60-s total under
# HL_WEIGHT_BUDGET, leaving headroom for another client (a second build, `pytest --live`).
HL_WEIGHT_LIMIT = 1200
HL_WEIGHT_BUDGET = 900
HL_WEIGHT_WINDOW_S = 60.0
HL_BASE_WEIGHT = 20
HL_ROWS_PER_WEIGHT = 60
HOURLY_RV_DAYS = 8          # 1h candles fetched: realized.hourly_7d uses the last 7 days (+1 of slack)
HISTORY_REPLACE_MIN = 45.0  # history: replace the last point if newer than this (minutes)
HISTORY_RETRIES = 5         # attempts at the deployed history.json (backoff 0.75 s, 1.5 s, 3 s, 6 s between them)
HISTORY_DEADLINE_S = 150.0  # overall budget for those attempts (http's default, 2.5 x timeout, fits ~2 timeouts)
STALE_SESSION_H = 12.0      # a CBOE chain this much older than its peers is a session behind


def iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ============================================================================
# JSON sanitizer
# ============================================================================
#: keys whose values (and everything nested below them) are vols, probabilities,
#: returns or rates -> rounded to 5 decimals. Everything else: 6 significant figures.
VOL_KEYS = frozenset({
    "iv", "bid_iv", "mid_iv", "ask_iv", "venue_iv", "atm_iv", "venue_atm_iv", "rr25", "bf25", "rr10", "bf10",
    "iv25c", "iv25p", "fwd_vol", "implied_move_pct", "sd_move_pct", "move_pct", "cdf", "p_above", "p_below",
    "p_touch_approx", "atm30", "rr25_30", "bf25_30", "rv30", "vrp30", "front_move_pct", "front_move", "chg24h",
    "funding_ann", "iv30_venue", "atm30_venue_marks", "cc", "estimators_30d", "hourly_7d", "cone", "carry",
    "r_implied", "delta", "sigma_front", "fwd_vol_ratio", "weekend_move_pct", "mass", "tail_lo", "tail_hi",
    "funding_baseline_ann", "atm_iv_svi", "atm_iv_mkt", "atm_half_spread", "move7_pct", "move7",
})


def _et(dt: datetime) -> str:
    """Human-readable US-market time for messages: 'Thu 10 Dec 16:00 ET'."""
    from zoneinfo import ZoneInfo
    loc = dt.astimezone(ZoneInfo("America/New_York"))
    return f"{loc:%a} {loc.day} {loc:%b %H:%M} ET"


def _sig(x: float, sig: int = 6) -> float:
    r = float(f"{x:.{sig}g}")
    return 0.0 if r == 0 else r


def sanitize(obj, vol: bool = False):
    """Recursively convert to plain JSON types: numpy -> python, nan/inf -> None,
    datetimes -> ISO-8601 Z, floats rounded (5 decimals under a VOL_KEYS key,
    else 6 significant figures). Ints, bools and strings pass unchanged."""
    if obj is None or isinstance(obj, (str, bool)):
        return obj
    if isinstance(obj, np.generic):
        obj = obj.item()
        if obj is None or isinstance(obj, (str, bool)):
            return obj
    if isinstance(obj, int):
        return obj
    if isinstance(obj, float):
        if not math.isfinite(obj):
            return None
        if vol:
            r = round(obj, 5)
            return 0.0 if r == 0 else r
        return _sig(obj)
    if isinstance(obj, dict):
        return {str(k): sanitize(v, vol or k in VOL_KEYS) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [sanitize(v, vol) for v in obj]
    if isinstance(obj, np.ndarray):
        return sanitize(obj.tolist(), vol)
    if isinstance(obj, datetime):
        return iso(obj)
    if isinstance(obj, date):
        return obj.isoformat()
    raise TypeError(f"cannot serialize {type(obj).__name__}")


def dumps(obj) -> str:
    """Compact, strict JSON (no NaN) of a sanitized object."""
    return json.dumps(sanitize(obj), separators=(",", ":"), allow_nan=False, ensure_ascii=False)


# Absolute filesystem paths in exception text (never URLs: a '/' right after a host
# name, ':' or another '/' is not matched), Windows drive paths and e-mail-like tokens.
_PATH_RE = re.compile(r"(?<![\w:/.\-])/(?:[\w.\-]+/)+[\w.\-]*")
_WINPATH_RE = re.compile(r"\b[A-Za-z]:\\[^\s'\"]*")
_EMAIL_RE = re.compile(r"\b[\w.%+\-]+@[\w\-]+(?:\.[\w\-]+)+\b")


def redact(msg: str, limit: int = 300) -> str:
    """Make exception text safe to publish (manifest ``message``, ``STALE:`` warnings):
    local paths -> '<path>', e-mail-like tokens -> '<redacted>', query strings dropped,
    capped at ``limit`` characters. Public endpoint URLs (scheme://host/path) are kept."""
    s = re.sub(r"(https?://[^\s?'\"]+)\?[^\s'\"]*", r"\1", str(msg))
    s = _WINPATH_RE.sub("<path>", s)
    s = _PATH_RE.sub("<path>", s)
    s = _EMAIL_RE.sub("<redacted>", s)
    return s if len(s) <= limit else s[: limit - 1] + "…"


def _write(path: pathlib.Path, obj) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(dumps(obj), encoding="utf-8")
    tmp.replace(path)


# ============================================================================
# the per-asset payload (pure: no network)
# ============================================================================
def _caveats(spec: AssetSpec, chain: OptionChain, ratio: float) -> list[str]:
    cav = list(spec.caveats)
    if chain.venue == "cboe":
        if not any("american" in str(c).lower() for c in cav):   # the spec may already say it
            cav.append("Listed US options are American-style: only out-of-the-money quotes are used, priced as "
                       "European Black-76 on the put-call-parity forward (the early-exercise premium of OTM "
                       "options is small).")
        cav.append("CBOE quotes are 15-minute delayed and frozen at the last US close; Hyperliquid trades 24/7, so "
                   "the two disagree off-hours (see the weekend block).")
        if spec.proxy:
            cav.append(f"{spec.venue_symbol} is a proxy: strikes are mapped to the Hyperliquid frame with the price "
                       f"ratio measured at the venue close ({ratio:.4f}). Implied vol is unchanged by the mapping.")
        cav.append("Realized vol uses the 24/7 perp's calendar-day candles (sqrt(365)); quiet weekends dilute it "
                   "relative to a trading-day convention.")
    else:
        cav.append("Deribit expiries settle at 08:00 UTC; forwards are Deribit's per-expiry underlying prices and "
                   "rates are zero (the venue's convention).")
    return cav


def build_asset(spec: AssetSpec, chain: OptionChain, perp: PerpSnapshot, *, now: datetime,
                px_at_asof: float | None = None, px_interval: str | None = None,
                daily: list[Candle] | None = None, hourly: list[Candle] | None = None,
                cross_chains: list[OptionChain] | None = None, params: Params = PARAMS,
                warnings: list[str] | None = None) -> dict:
    """Assemble the full ``<ID>.json`` payload (DESIGN.md §7) from already-fetched inputs.

    ``px_at_asof``: Hyperliquid price at ``chain.as_of`` (CBOE: from candles;
    ignored for crypto, where the current HL mid is used). Raises ValueError
    when nothing usable can be built (caller turns that into stale/error).
    Individual analytics blocks degrade to null with a warning.
    """
    warnings = list(warnings or [])
    hl_mid = perp.mid if perp.mid else perp.mark
    if not (hl_mid and hl_mid > 0):
        raise ValueError(f"no Hyperliquid price for {spec.hl_symbol}")
    spot = chain.spot
    if not (spot and spot > 0):
        raise ValueError(f"no venue spot for {spec.venue}:{spec.venue_symbol}")

    # ---- frame mapping (DESIGN.md §5.8) ----
    if chain.venue == "cboe":
        if px_at_asof and px_at_asof > 0:
            ratio, interval = px_at_asof / spot, px_interval or "candle"
        else:
            ratio, interval, px_at_asof = hl_mid / spot, "mid", None
            warnings.append("Hyperliquid price at the venue close was unavailable: the strike ratio uses the "
                            "current HL mid, which includes any off-hours move.")
    else:
        ratio, interval, px_at_asof = hl_mid / spot, "mid", hl_mid
    if not spec.proxy and abs(math.log(ratio)) > 0.05:
        warnings.append(f"HL/venue price ratio {ratio:.4f} is far from 1 for a non-proxy asset.")

    # ---- slices (DESIGN.md §5.2) ----
    slices = surface.build_slices(chain, now, params, warnings)
    if not slices:
        raise ValueError("no expiry slice could be fitted")
    surface.calendar_flags(slices, warnings)
    bad_bf = [s.label for s in slices if not s.arb.get("butterfly_ok")]
    if bad_bf:
        warnings.append(f"SVI butterfly check (Gatheral g < 0) fails on {len(bad_bf)} slice(s): "
                        f"{', '.join(bad_bf[:4])} — the fitted density goes negative in a wing (clipped to 0).")
    bad_v = [s.label for s in slices if not s.arb.get("vertical_ok", True)]
    if bad_v:
        warnings.append(f"SVI call-spread check (cdf outside [0, 1]) fails on {len(bad_v)} slice(s): "
                        f"{', '.join(bad_v[:4])} — the smile is too steep somewhere in its data range.")
    records = [surface.slice_record(s, ratio) for s in slices]

    def guarded(name, fn, default=None):
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001 - one analytics block never kills the asset
            log.warning("%s: %s failed: %s: %s", spec.id, name, type(exc).__name__, exc)
            warnings.append(f"{name} unavailable ({type(exc).__name__}).")
            return default

    term, events = guarded("term structure", lambda: analytics.term_block(slices, records, chain.as_of,
                                                                          chain.venue, spot), (None, []))
    cm30 = guarded("cm30", lambda: analytics.cm30_block(slices), {"atm_iv": None, "rr25": None, "bf25": None})

    # ---- cross-venue overlay (same settlement instant), HL frame ----
    for xc in cross_chains or []:
        if not (xc.spot and xc.spot > 0):
            continue
        rx = hl_mid / xc.spot
        for rec, s in zip(records, slices):
            rows = guarded(f"{xc.venue} overlay", lambda s=s: surface.cross_quotes(xc, s.expiry, rx, params), [])
            if rows:
                rec.setdefault("cross", []).extend(rows)

    grids = guarded("surface grids", lambda: surface.surface_grids(slices, params), {"moneyness": None, "delta": None})
    probs = guarded("probabilities", lambda: analytics.probabilities_block(slices, hl_mid, ratio, params), [])
    weekend = guarded("weekend gap", lambda: analytics.weekend_block(chain.venue, chain.as_of, now, spot, hl_mid,
                                                                     px_at_asof, slices[0].atm_iv))
    greeks_atm = guarded("ATM Greeks", lambda: analytics.greeks_atm_block(slices, chain.venue, spot, hl_mid, ratio,
                                                                          now))
    rv = guarded("realized vol", lambda: realized.realized_block(daily, hourly, now, params,
                                                                 split_adjust=spec.asset_class != "crypto"),
                 {"history_days": 0, "cc": {}, "estimators_30d": {}, "hourly_7d": None, "cone": None,
                  "series": None})
    for sp in rv.get("splits") or []:
        warnings.append(f"Hyperliquid price history contains a {sp['ratio']} split on {sp['date']}; earlier prices "
                        f"were split-adjusted for realized vol.")
    rv30 = (rv.get("cc") or {}).get("30d")
    atm30 = cm30.get("atm_iv")
    vrp30 = atm30 - rv30 if (atm30 is not None and rv30 is not None and math.isfinite(atm30)
                             and math.isfinite(rv30)) else None
    if rv.get("history_days", 0) < 31:
        warnings.append(f"Short Hyperliquid price history ({rv.get('history_days', 0)} daily candles): realized "
                        f"vol and the vol cone are incomplete.")

    fh = perp.funding_hourly
    base_h = HL_FUNDING_BASELINE_HOURLY.get(spec.hl_dex)
    venue_iv30 = chain.meta.get("iv30_venue") if chain.venue == "cboe" else None
    marks30 = guarded("venue ATM 30d", lambda: analytics.venue_cm30(slices))
    if chain.venue != "cboe":
        venue_iv30 = marks30
    asset = {
        "id": spec.id, "name": spec.name, "class": spec.asset_class, "status": "ok",
        "generated_at": iso(now), "as_of": iso(chain.as_of),
        "blurb": spec.blurb, "caveats": _caveats(spec, chain, ratio), "warnings": warnings,
        "venue": {"name": chain.venue, "symbol": spec.venue_symbol, "spot": spot,
                  "settlement": chain.settlement, "exercise": chain.exercise, "iv30_venue": venue_iv30,
                  "iv30_venue_source": ("cboe_iv30" if chain.venue == "cboe" else f"{chain.venue}_mark_atm_30d"),
                  "atm30_venue_marks": marks30, "as_of_rule": chain.meta.get("as_of_rule"),
                  "n_quotes_raw": len(chain.quotes)},
        "hl": {"symbol": spec.hl_symbol, "mid": perp.mid, "mark": perp.mark, "oracle": perp.oracle,
               "funding_hourly": fh, "funding_ann": fh * 24 * 365 if fh is not None else None,
               "funding_baseline_ann": base_h * 24 * 365 if base_h is not None else None,
               "open_interest": perp.open_interest, "day_ntl_vlm": perp.day_ntl_vlm,
               "prev_day_px": perp.prev_day_px,
               "chg24h": (hl_mid / perp.prev_day_px - 1.0) if perp.prev_day_px else None,
               "px_at_venue_asof": px_at_asof, "px_interval": interval, "as_of": iso(perp.as_of)},
        "ratio": ratio,
        "weekend": weekend,
        "expiries": records,
        "term": term,
        "cm30": cm30,
        "events": events,
        "surface": grids,
        "probabilities": probs,
        "greeks_atm": greeks_atm,
        "realized": rv,
        "vrp30": vrp30,
    }
    asset["desk_note"] = narrative.desk_note(asset)
    return asset


#: horizon of the constant-maturity implied move on the board (manifest ``move7_pct``)
MOVE_DAYS = 7.0


def _move7(records: list[dict]) -> float | None:
    """Constant 7-day expected absolute move from the per-expiry ATM vols (None if unavailable)."""
    try:
        m = analytics.constant_move(records, MOVE_DAYS)
    except Exception:  # noqa: BLE001
        return None
    return m if math.isfinite(m) else None


def manifest_row(spec: AssetSpec, asset: dict | None, status: str | None = None,
                 message: str | None = None) -> dict:
    """One manifest.json row (DESIGN.md §7) from an asset payload (or an error)."""
    row = {"id": spec.id, "name": spec.name, "class": spec.asset_class, "status": status or "error",
           "hl_symbol": spec.hl_symbol, "venue": spec.venue, "venue_symbol": spec.venue_symbol,
           "as_of": None, "hl_mid": None, "chg24h": None, "funding_ann": None, "funding_baseline_ann": None,
           "atm30": None, "rr25_30": None,
           "bf25_30": None, "rv30": None, "vrp30": None, "front_move_pct": None, "move7_pct": None,
           "n_expiries": 0, "iv30_venue": None, "weekend_move_pct": None, "message": message}
    if not asset:
        return row
    hlb, cm, rv = asset.get("hl") or {}, asset.get("cm30") or {}, asset.get("realized") or {}
    ex = asset.get("expiries") or []
    row.update({
        "status": status or asset.get("status", "ok"), "as_of": asset.get("as_of"),
        "hl_mid": hlb.get("mid") if hlb.get("mid") is not None else hlb.get("mark"),
        "chg24h": hlb.get("chg24h"), "funding_ann": hlb.get("funding_ann"),
        "funding_baseline_ann": hlb.get("funding_baseline_ann"),
        "atm30": cm.get("atm_iv"), "rr25_30": cm.get("rr25"), "bf25_30": cm.get("bf25"),
        "rv30": (rv.get("cc") or {}).get("30d"), "vrp30": asset.get("vrp30"),
        "front_move_pct": ex[0].get("implied_move_pct") if ex else None,
        "move7_pct": _move7(ex), "n_expiries": len(ex),
        "iv30_venue": (asset.get("venue") or {}).get("iv30_venue"),
        "weekend_move_pct": (asset.get("weekend") or {}).get("move_pct"),
        "message": message if message is not None else asset.get("message"),
    })
    return row


# ============================================================================
# history.json
# ============================================================================
def history_point(asset: dict) -> dict:
    hlb, cm, rv = asset.get("hl") or {}, asset.get("cm30") or {}, asset.get("realized") or {}
    ex = asset.get("expiries") or []
    return {"t": asset.get("generated_at"),
            "hl": hlb.get("mid") if hlb.get("mid") is not None else hlb.get("mark"),
            "atm30": cm.get("atm_iv"), "rr25": cm.get("rr25"), "bf25": cm.get("bf25"),
            "rv30": (rv.get("cc") or {}).get("30d"),
            "front_move": ex[0].get("implied_move_pct") if ex else None,
            "move7": _move7(ex)}


def _parse_iso(s) -> datetime | None:
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None


def update_history(history: dict | None, assets: dict[str, dict], params: Params = PARAMS) -> dict:
    """Append one point per freshly built ("ok") asset; replace the last point if it is
    less than 45 minutes older; keep at most ``history_max_points`` per asset."""
    hist = {k: list(v) for k, v in (history or {}).items() if isinstance(v, list)}
    for aid, asset in assets.items():
        if not asset or asset.get("status") != "ok":
            continue
        pt = sanitize(history_point(asset))
        series = [p for p in hist.get(aid, []) if isinstance(p, dict) and p.get("t")]
        if series:
            t_last, t_new = _parse_iso(series[-1]["t"]), _parse_iso(pt["t"])
            if t_last and t_new and (t_new - t_last).total_seconds() < HISTORY_REPLACE_MIN * 60:
                series = series[:-1]
        series.append(pt)
        hist[aid] = series[-params.history_max_points:]
    return hist


# ============================================================================
# fetch layer (network; every venue chain once per build)
# ============================================================================
def hl_candle_weight(n_rows: int, n_requests: int = 1) -> int:
    """Hyperliquid rate-limit weight of candleSnapshot request(s): 20 each, plus 1 per
    60 rows returned (rounded up, to stay on the safe side of the venue's rounding)."""
    return HL_BASE_WEIGHT * max(1, n_requests) + -(-max(0, int(n_rows)) // HL_ROWS_PER_WEIGHT)


class Fetcher:
    """Caches every network result of one build: HL perps per dex, Deribit books
    per currency, index prices, CBOE/Bybit chains. A failure is cached too
    (re-raised for every asset that needs it) so a dead venue is hit once.

    Hyperliquid requests are spaced ``HL_MIN_GAP_S`` apart AND kept under a
    weight budget: before each request the estimated weight is reserved, and
    if the trailing ``HL_WEIGHT_WINDOW_S`` seconds already hold more than
    ``HL_WEIGHT_BUDGET`` the fetcher sleeps until enough of it ages out; after
    the response the reservation is corrected to the actual weight (rows
    returned). ``clock`` / ``sleep`` are injectable for tests."""

    def __init__(self, *, clock=time.monotonic, sleep=time.sleep, weight_budget: int = HL_WEIGHT_BUDGET) -> None:
        self._cache: dict[tuple, object] = {}
        self._clock, self._sleep = clock, sleep
        self._budget = int(weight_budget)
        self._last_hl = -math.inf
        self._hl_log: deque[list] = deque()      # [request start (clock s), weight]
        self.hl_requests = 0
        self.hl_weight_total = 0
        self.hl_throttled_s = 0.0

    def _memo(self, key: tuple, fn):
        if key not in self._cache:
            try:
                self._cache[key] = fn()
            except Exception as exc:  # noqa: BLE001 - cached and re-raised per asset
                self._cache[key] = exc
        val = self._cache[key]
        if isinstance(val, Exception):
            raise val
        return val

    def hl_weight_in_window(self) -> int:
        now = self._clock()
        while self._hl_log and self._hl_log[0][0] <= now - HL_WEIGHT_WINDOW_S:
            self._hl_log.popleft()
        return sum(w for _, w in self._hl_log)

    def _hl_reserve(self, est_weight: int) -> list:
        """Wait for the request spacing and for weight budget, then book ``est_weight``."""
        est = min(int(est_weight), self._budget)
        while True:
            used = self.hl_weight_in_window()
            now = self._clock()
            wait = HL_MIN_GAP_S - (now - self._last_hl)
            if used + est > self._budget and self._hl_log:
                # sleep until the oldest booked request leaves the window
                wait = max(wait, self._hl_log[0][0] + HL_WEIGHT_WINDOW_S - now + 0.01)
            if wait <= 1e-4:          # (a sub-0.1 ms remainder is float noise, not a reason to spin)
                break
            if used + est > self._budget:
                self.hl_throttled_s += wait
            self._sleep(wait)
        entry = [self._clock(), int(est_weight)]
        self._last_hl = entry[0]
        self._hl_log.append(entry)
        self.hl_requests += 1
        return entry

    def _hl_settle(self, entry: list, weight: int) -> None:
        """Book the actual weight, time-stamped at the response (the venue counts the
        request on arrival, somewhere in between; the later stamp ages out later = safe).
        Requests are sequential, so the log stays ordered."""
        self.hl_weight_total += int(weight)
        entry[0] = max(entry[0], self._clock())
        entry[1] = int(weight)

    # ---- Hyperliquid ----
    def perps(self, dex: str) -> dict[str, PerpSnapshot]:
        def go():
            entry = self._hl_reserve(HL_BASE_WEIGHT)
            try:
                return hl.fetch_perps(dex)
            finally:
                self._hl_settle(entry, HL_BASE_WEIGHT)
        return self._memo(("hl_perps", dex), go)

    def perp(self, spec: AssetSpec) -> PerpSnapshot:
        perps = self.perps(spec.hl_dex)
        if spec.hl_symbol not in perps:
            raise SourceError(f"{spec.hl_symbol} not listed on Hyperliquid dex {spec.hl_dex or 'main'!r}")
        return perps[spec.hl_symbol]

    def candles(self, coin: str, interval: str, start_ms: int, end_ms: int) -> list[Candle]:
        iv = hl.INTERVAL_MS.get(interval)
        if iv is None or end_ms < start_ms:
            return hl.fetch_candles(coin, interval, start_ms, end_ms)   # raises / [] without a request
        n_rows = int(end_ms - start_ms) // iv + 1
        n_req = -(-n_rows // (hl.MAX_CANDLES_PER_REQUEST - 1))
        entry = self._hl_reserve(hl_candle_weight(n_rows, n_req))
        try:
            out = hl.fetch_candles(coin, interval, start_ms, end_ms)
        except Exception:
            self._hl_settle(entry, HL_BASE_WEIGHT * n_req)
            raise
        self._hl_settle(entry, hl_candle_weight(len(out), n_req))
        return out

    def price_at(self, coin: str, ts: datetime) -> tuple[float | None, str]:
        """``hyperliquid.price_at`` with every fallback interval routed through
        :meth:`candles` (spacing + weight budget): close of the candle containing
        ``ts``, 1m first, then 5m, 15m, 1h. ``(None, 'none')`` on failure."""
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        ts_ms = int(round(ts.timestamp() * 1000))
        for interval in hl.PRICE_AT_INTERVALS:
            iv = hl.INTERVAL_MS[interval]
            try:
                rows = self.candles(coin, interval, ts_ms - iv, ts_ms + iv)
            except (HttpError, ValueError) as exc:
                log.warning("price_at %s %s: %s", coin, interval, type(exc).__name__)
                return None, "none"
            c = hl.candle_at(rows, ts_ms)
            if c is not None:
                return c.c, interval
        return None, "none"

    # ---- options venues ----
    def _deribit_book(self, currency: str):
        url = deribit.BASE_URL + f"get_book_summary_by_currency?currency={currency}&kind=option"
        return self._memo(("deribit_book", currency), lambda: get_json(url))

    def _deribit_index(self, name: str) -> float:
        return self._memo(("deribit_index", name), lambda: deribit.fetch_index_price(name))

    def deribit_chain(self, base: str, currency: str | None, prefix: str | None) -> OptionChain:
        base = base.upper()
        cur = (currency or (base if base in deribit.INVERSE_CURRENCIES else "USDC")).upper()
        pre = prefix or (f"{base}-" if cur == base else f"{base}_{cur}-")
        settlement = deribit.settlement_for(cur)
        chain = deribit.parse_book_summary(self._deribit_book(cur), pre, base, settlement, None)
        if not chain.quotes:
            raise SourceError(f"deribit: no live {pre}* options in the {cur} book")
        index_name = deribit.index_name_for(base, settlement)
        try:
            chain.spot = self._deribit_index(index_name)
            src = f"index:{index_name}"
        except (HttpError, SourceError) as exc:
            log.warning("deribit index %s unavailable (%s); using estimated_delivery_price", index_name, exc)
            chain.spot, src = chain.meta.get("estimated_delivery_price"), "estimated_delivery_price"
        chain.meta.update({"currency": cur, "index_name": index_name, "spot_source": src})
        return chain

    def chain(self, venue: str, symbol: str, *, currency: str | None = None,
              prefix: str | None = None) -> OptionChain:
        venue = venue.lower()
        if venue == "deribit":
            return self._memo(("chain", venue, symbol, currency, prefix),
                              lambda: self.deribit_chain(symbol, currency, prefix))
        if venue == "cboe":
            return self._memo(("chain", venue, symbol), lambda: cboe.fetch_chain(symbol))
        if venue == "bybit":
            return self._memo(("chain", venue, symbol), lambda: bybit.fetch_chain(symbol))
        raise ValueError(f"unknown venue {venue!r}")

    def chain_for(self, spec: AssetSpec) -> OptionChain:
        return self.chain(spec.venue, spec.venue_symbol, currency=spec.deribit_currency,
                          prefix=spec.deribit_prefix)


def fetch_inputs(spec: AssetSpec, fx: Fetcher, now: datetime, params: Params = PARAMS,
                 peer_as_of: datetime | None = None) -> dict:
    """Everything :func:`build_asset` needs for one asset, from the network (via ``fx``)."""
    warnings: list[str] = []
    perp = fx.perp(spec)
    chain = fx.chain_for(spec)
    if chain.venue == "cboe" and peer_as_of and (peer_as_of - chain.as_of).total_seconds() > STALE_SESSION_H * 3600:
        warnings.append(f"The CBOE feed for {spec.venue_symbol} is a session behind its peers (quotes as of "
                        f"{_et(chain.as_of)} vs {_et(peer_as_of)}); its surface describes that earlier close.")
    px, interval = None, None
    if chain.venue == "cboe":
        try:
            px, interval = fx.price_at(spec.hl_symbol, chain.as_of)
        except Exception as exc:  # noqa: BLE001
            log.warning("%s: price_at failed: %s", spec.id, exc)
    now_ms = int(now.timestamp() * 1000)
    daily = hourly = None
    try:
        daily = fx.candles(spec.hl_symbol, "1d", now_ms - (params.rv_history_days + 1) * DAY_MS, now_ms)
    except Exception as exc:  # noqa: BLE001
        warnings.append(f"Hyperliquid daily candles unavailable ({type(exc).__name__}).")
    try:
        hourly = fx.candles(spec.hl_symbol, "1h", now_ms - HOURLY_RV_DAYS * DAY_MS, now_ms)
    except Exception as exc:  # noqa: BLE001
        warnings.append(f"Hyperliquid hourly candles unavailable ({type(exc).__name__}).")
    cross = []
    for venue, sym in spec.cross_checks:
        try:
            cross.append(fx.chain(venue, sym))
        except Exception as exc:  # noqa: BLE001
            warnings.append(f"Cross-check {venue}:{sym} unavailable ({type(exc).__name__}).")
    return {"chain": chain, "perp": perp, "px_at_asof": px, "px_interval": interval, "daily": daily,
            "hourly": hourly, "cross_chains": cross, "warnings": warnings}


# ============================================================================
# fallback
# ============================================================================
def _usable_snapshot(data, asset_id: str) -> bool:
    if not isinstance(data, dict) or data.get("id") != asset_id or not data.get("expiries"):
        return False
    if data.get("status") not in ("ok", "stale"):
        return False
    # never present synthetic UI-development data as a real (stale) snapshot
    return not any(isinstance(w, str) and w.upper().startswith("MOCK") for w in data.get("warnings") or [])


def _cache_bust(url: str, now: datetime | None) -> str:
    """``url?t=<epoch s>``: GitHub Pages serves files with ``max-age=600``, so a run
    soon after a deploy could otherwise read a cached, older copy (Pages ignores
    the query string; caches key on it)."""
    if now is None:
        return url
    return f"{url}{'&' if '?' in url else '?'}t={int(now.timestamp())}"


def _http_status(exc: BaseException) -> int | None:
    """HTTP status behind an :class:`HttpError` (``volsurf.http`` raises it ``from``
    urllib's HTTPError, which carries ``code``), else None (network, timeout, non-JSON)."""
    code = getattr(exc.__cause__, "code", None)
    if isinstance(code, int):
        return code
    m = re.match(r"HTTP (\d{3}) for ", str(exc))
    return int(m.group(1)) if m else None


def load_fallback(asset_id: str, out_dir: pathlib.Path, fallback_url: str | None,
                  now: datetime | None = None) -> dict | None:
    """Previous snapshot of an asset: ``<fallback_url>/<ID>.json`` if a URL is given,
    else the local ``<out_dir>/<ID>.json``. None if missing or unusable."""
    data = None
    if fallback_url:
        try:
            data = get_json(_cache_bust(fallback_url.rstrip("/") + f"/{asset_id}.json", now), retries=2)
        except Exception as exc:  # noqa: BLE001
            log.warning("%s: fallback download failed: %s", asset_id, type(exc).__name__)
    else:
        p = out_dir / f"{asset_id}.json"
        if p.is_file():
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                data = None
    return data if _usable_snapshot(data, asset_id) else None


class HistoryUnavailable(RuntimeError):
    """The deployed history.json could not be read for a reason other than "it does not
    exist yet" (HTTP 404). Writing a fresh history would then wipe the accumulated one
    on the next deploy, so the build must stop instead (``main`` exits 2)."""


def load_history(history_url: str | None, path: pathlib.Path, now: datetime | None = None,
                 *, allow_local: bool = True) -> dict:
    """The seed that this build's history point is appended to.

    * ``history_url`` given (CI: the deployed copy): HTTP 404 -> ``{}`` (the first
      deploy starts fresh). ANY other failure — connection error, timeout, 5xx or 429
      after ``HISTORY_RETRIES`` attempts, a non-JSON body, JSON that is not an object
      — raises :class:`HistoryUnavailable`. The local file is never consulted then:
      on a CI checkout it does not exist, and silently starting from it (or from
      nothing) would deploy a one-point history over months of points.
    * no URL: the local file (``allow_local``), else ``{}``; an unreadable local file
      also gives ``{}`` (a local dev build may reset its own history).
    """
    if history_url:
        url = _cache_bust(history_url, now)
        name = history_url.split("?")[0].rsplit("/", 1)[-1] or "history"
        try:
            data = get_json(url, retries=HISTORY_RETRIES, deadline=HISTORY_DEADLINE_S)
        except Exception as exc:  # noqa: BLE001 - classified below
            if _http_status(exc) == 404:
                log.warning("deployed %s not found (HTTP 404): starting a fresh history", name)
                return {}
            raise HistoryUnavailable(f"could not read the deployed {name} ({type(exc).__name__}"
                                     f"{', HTTP ' + str(_http_status(exc)) if _http_status(exc) else ''}); "
                                     f"refusing to overwrite the accumulated history") from exc
        if not isinstance(data, dict):
            raise HistoryUnavailable(f"the deployed {name} is not a JSON object; refusing to overwrite it")
        return data
    if allow_local and path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}
    return {}


# ============================================================================
# orchestration
# ============================================================================
def run(out_dir: pathlib.Path, only: list[str] | None = None, fallback_url: str | None = None,
        history_url: str | None = None, no_history: bool = False, params: Params = PARAMS,
        fetcher: Fetcher | None = None, now: datetime | None = None) -> int:
    """Build every asset (or ``only``), write ``<ID>.json``, manifest.json and history.json.
    Returns the number of assets that ended in status "error". Raises
    :class:`HistoryUnavailable` (before writing anything) when ``history_url`` is
    given and cannot be read for any reason other than HTTP 404."""
    t0 = time.monotonic()
    now = now or datetime.now(timezone.utc)
    out_dir.mkdir(parents=True, exist_ok=True)
    fx = fetcher or Fetcher()
    specs = [s for s in UNIVERSE if not only or s.id in only]
    unknown = sorted(set(only or []) - set(UNIVERSE_BY_ID))
    if unknown:
        log.warning("unknown asset ids ignored: %s", ", ".join(unknown))

    mpath = out_dir / "manifest.json"
    old_manifest, prev_is_mock = None, False
    if mpath.is_file():
        try:
            old_manifest = json.loads(mpath.read_text(encoding="utf-8"))
            prev_is_mock = str((old_manifest.get("build") or {}).get("version", "")).endswith("-mock")
        except (OSError, ValueError, AttributeError):
            old_manifest = None

    # History seed FIRST: if the deployed copy cannot be read this raises
    # HistoryUnavailable before any output is written (and before ~1 minute of
    # network work), so CI stops ahead of the deploy and the deployed history survives.
    # Synthetic local history (scripts/mock_data.py) is never extended.
    hist_seed = None if no_history else load_history(history_url, out_dir / "history.json", now,
                                                     allow_local=not prev_is_mock)

    # CBOE peers' as_of, to flag a ticker whose CDN file lags a session
    peer = None
    for s in specs:
        if s.venue == "cboe":
            try:
                a = fx.chain_for(s).as_of
                peer = a if peer is None or a > peer else peer
            except Exception:  # noqa: BLE001 - handled per asset below
                pass

    built: dict[str, dict] = {}
    rows: dict[str, dict] = {}
    for spec in specs:
        ts = time.monotonic()
        try:
            inp = fetch_inputs(spec, fx, now, params, peer_as_of=peer)
            asset = build_asset(spec, inp["chain"], inp["perp"], now=now, px_at_asof=inp["px_at_asof"],
                                px_interval=inp["px_interval"], daily=inp["daily"], hourly=inp["hourly"],
                                cross_chains=inp["cross_chains"], params=params, warnings=inp["warnings"])
            asset = sanitize(asset)
            _write(out_dir / f"{spec.id}.json", asset)
            built[spec.id] = asset
            rows[spec.id] = manifest_row(spec, asset, "ok")
            log.info("%-6s ok    %2d expiries  atm30=%s  rr25=%s  (%.1fs)", spec.id, len(asset["expiries"]),
                     asset["cm30"].get("atm_iv"), asset["cm30"].get("rr25"), time.monotonic() - ts)
        except Exception as exc:  # noqa: BLE001 - per-asset isolation
            msg = redact(f"{type(exc).__name__}: {exc}")
            log.warning("%-6s live build failed: %s", spec.id, msg)
            prev = load_fallback(spec.id, out_dir, fallback_url, now)
            if prev is not None:
                prev["status"] = "stale"
                prev["message"] = f"Live build failed ({msg}); showing the previous snapshot as of {prev.get('as_of')}."
                ws = [w for w in prev.get("warnings") or [] if not str(w).startswith("STALE:")]
                prev["warnings"] = [f"STALE: {prev['message']}"] + ws
                prev = sanitize(prev)
                _write(out_dir / f"{spec.id}.json", prev)
                rows[spec.id] = manifest_row(spec, prev, "stale", prev["message"])
                log.info("%-6s stale (reused snapshot as of %s)", spec.id, prev.get("as_of"))
            else:
                rows[spec.id] = manifest_row(spec, None, "error", msg)
                log.info("%-6s error", spec.id)

    # keep rows of assets not rebuilt in a partial (--only) run
    if only and old_manifest and not prev_is_mock:
        try:
            for r in old_manifest.get("assets") or []:
                if isinstance(r, dict) and r.get("id") in UNIVERSE_BY_ID and r["id"] not in rows:
                    rows[r["id"]] = r
        except (AttributeError, TypeError):
            pass
    ordered = [rows[s.id] for s in UNIVERSE if s.id in rows]
    manifest = {
        "generated_at": iso(now),
        "build": {"version": __version__, "duration_s": round(time.monotonic() - t0, 1)},
        "assets": ordered,
        "errors": [{"id": r["id"], "message": r.get("message")} for r in ordered if r.get("status") == "error"],
    }
    _write(mpath, manifest)

    if hist_seed is not None:
        _write(out_dir / "history.json", update_history(hist_seed, built, params))
    if isinstance(fx, Fetcher) and fx.hl_requests:
        log.info("Hyperliquid: %d requests, weight %d (limit %d/min; budget %d per %.0fs, throttled %.1fs)",
                 fx.hl_requests, fx.hl_weight_total, HL_WEIGHT_LIMIT, HL_WEIGHT_BUDGET, HL_WEIGHT_WINDOW_S,
                 fx.hl_throttled_s)
    n_err = sum(1 for r in ordered if r.get("status") == "error" and r["id"] in {s.id for s in specs})
    log.info("build done in %.1fs: %d ok, %d stale, %d error", time.monotonic() - t0,
             sum(1 for s in specs if rows.get(s.id, {}).get("status") == "ok"),
             sum(1 for s in specs if rows.get(s.id, {}).get("status") == "stale"), n_err)
    return n_err


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m volsurf.build", description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", default="docs/data", help="output directory (default docs/data)")
    ap.add_argument("--only", default=None, help="comma-separated asset ids, e.g. BTC,MU")
    ap.add_argument("--fallback-url", default=None, help="base URL of the deployed data/ folder (stale fallback)")
    ap.add_argument("--history-url", default=None, help="URL of the deployed history.json (seed)")
    ap.add_argument("--no-history", action="store_true", help="do not update history.json")
    ap.add_argument("--quiet", action="store_true", help="log warnings only")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.WARNING if args.quiet else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    only = [s.strip().upper() for s in args.only.split(",") if s.strip()] if args.only else None
    try:
        n_err = run(pathlib.Path(args.out), only=only, fallback_url=args.fallback_url,
                    history_url=args.history_url, no_history=args.no_history)
    except HistoryUnavailable as exc:
        # exit 2: CI stops before deploy-pages, so the deployed history.json survives
        log.error("%s", exc)
        return 2
    # A partially failed build still publishes (stale/error assets are shown as such):
    # exit 1 only if every requested asset errored; 2 if the deployed history was unreadable.
    n_req = len([s for s in UNIVERSE if not only or s.id in only])
    return 1 if n_req and n_err == n_req else 0


if __name__ == "__main__":
    sys.exit(main())
