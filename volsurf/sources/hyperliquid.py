"""Hyperliquid perps: snapshots (metaAndAssetCtxs) and OHLC candles.

Public ``POST https://api.hyperliquid.xyz/info`` with a JSON body; no keys.

Facts this module relies on (verified 2026-12-13, see DESIGN.md §3):

* ``{"type": "metaAndAssetCtxs"}`` returns ``[meta, ctxs]`` where
  ``meta["universe"][i]`` aligns with ``ctxs[i]``. Numbers are strings.
  Builder-deployed (HIP-3) perps live on their own dex and need
  ``"dex": "xyz"``; their names come back prefixed (``"xyz:MU"``).
  Delisted coins stay in the universe with ``isDelisted: true`` and a null
  ``midPx`` — they are skipped here.
* Funding (``funding``) is paid **hourly**; it is stored as-is (decimal per
  hour). Annualize downstream with ``* 24 * 365``.
* ``candleSnapshot`` returns candles whose open time ``t`` lies in
  ``[startTime, endTime]`` (both inclusive), at most 5000 rows per request,
  and Hyperliquid only *retains the most recent ~5000 candles per interval*
  (1m ≈ 3.5 days, 5m ≈ 17 days, 15m ≈ 52 days, 1h ≈ 208 days, 1d ≈ 13 years).
  Older windows come back empty, not as an error. The in-progress candle is
  included (its close is the latest trade).
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from ..http import HttpError, post_json
from ..types import Candle, PerpSnapshot
from . import num, utc_now

log = logging.getLogger("volsurf.sources.hyperliquid")

INFO_URL = "https://api.hyperliquid.xyz/info"

INTERVAL_MS: dict[str, int] = {
    "1m": 60_000, "3m": 180_000, "5m": 300_000, "15m": 900_000, "30m": 1_800_000,
    "1h": 3_600_000, "2h": 7_200_000, "4h": 14_400_000, "8h": 28_800_000,
    "12h": 43_200_000, "1d": 86_400_000, "3d": 259_200_000, "1w": 604_800_000,
}
MAX_CANDLES_PER_REQUEST = 5000
# price_at() tries these in order (finest first).
PRICE_AT_INTERVALS: tuple[str, ...] = ("1m", "5m", "15m", "1h")


# ----------------------------------------------------------------------------
# perps snapshot
# ----------------------------------------------------------------------------

def dex_of(symbol: str) -> str:
    """'xyz:MU' -> 'xyz'; 'BTC' -> '' (main dex)."""
    return symbol.split(":", 1)[0] if ":" in symbol else ""


def parse_meta_and_ctxs(raw, dex: str = "", as_of: datetime | None = None) -> dict[str, PerpSnapshot]:
    """``[meta, ctxs]`` -> ``{coin name as Hyperliquid returns it: PerpSnapshot}``.

    Units: prices in USD (USDC); ``funding_hourly`` decimal per hour;
    ``open_interest`` in coins; ``day_ntl_vlm`` 24h notional USD.
    Delisted coins are skipped; a malformed entry is skipped (logged), never
    fatal. A response whose shape is wrong raises ``ValueError``.
    """
    if not (isinstance(raw, (list, tuple)) and len(raw) == 2 and isinstance(raw[0], dict)
            and isinstance(raw[1], list)):
        raise ValueError("unexpected metaAndAssetCtxs shape (want [meta, ctxs])")
    meta, ctxs = raw
    universe = meta.get("universe")
    if not isinstance(universe, list):
        raise ValueError("metaAndAssetCtxs: meta.universe missing")
    if len(universe) != len(ctxs):
        # Alignment is positional; a length mismatch means we cannot trust any pairing.
        raise ValueError(f"metaAndAssetCtxs: universe ({len(universe)}) and ctxs ({len(ctxs)}) differ")
    if as_of is None:
        as_of = utc_now()
    elif as_of.tzinfo is None:
        as_of = as_of.replace(tzinfo=timezone.utc)

    out: dict[str, PerpSnapshot] = {}
    for u, c in zip(universe, ctxs):
        try:
            name = u["name"]
            if u.get("isDelisted"):
                continue
            impact = c.get("impactPxs") or [None, None]
            if not isinstance(impact, (list, tuple)) or len(impact) != 2:
                impact = [None, None]
            out[name] = PerpSnapshot(
                symbol=name,
                dex=dex,
                as_of=as_of,
                mid=num(c.get("midPx")),
                mark=num(c.get("markPx")),
                oracle=num(c.get("oraclePx")),
                funding_hourly=num(c.get("funding")),
                open_interest=num(c.get("openInterest")),
                day_ntl_vlm=num(c.get("dayNtlVlm")),
                prev_day_px=num(c.get("prevDayPx")),
                premium=num(c.get("premium")),
                impact_bid=num(impact[0]),
                impact_ask=num(impact[1]),
                max_leverage=num(u.get("maxLeverage")),
            )
        except (KeyError, TypeError, AttributeError) as exc:
            log.warning("skipping malformed metaAndAssetCtxs entry: %s", exc)
    return out


def fetch_meta_and_ctxs(dex: str = ""):
    body: dict = {"type": "metaAndAssetCtxs"}
    if dex:
        body["dex"] = dex
    return post_json(INFO_URL, body)


def fetch_perps(dex: str = "") -> dict[str, PerpSnapshot]:
    """One ``metaAndAssetCtxs`` call for ``dex`` ('' = main, 'xyz' = HIP-3 builder perps).

    Keys are coin names exactly as Hyperliquid returns them: 'BTC', 'xyz:MU'.
    ``as_of`` is the local UTC clock right after the response arrived.
    """
    raw = fetch_meta_and_ctxs(dex)
    return parse_meta_and_ctxs(raw, dex=dex, as_of=utc_now())


def fetch_perp(symbol: str) -> PerpSnapshot:
    """Convenience: snapshot of one coin (dex inferred from the 'xyz:' prefix)."""
    perps = fetch_perps(dex_of(symbol))
    if symbol not in perps:
        raise KeyError(f"{symbol} not listed (or delisted) on Hyperliquid dex {dex_of(symbol) or 'main'!r}")
    return perps[symbol]


# ----------------------------------------------------------------------------
# candles
# ----------------------------------------------------------------------------

def parse_candles(raw) -> list[Candle]:
    """candleSnapshot rows ``{t,T,o,h,l,c,v,n}`` (strings) -> sorted, de-duplicated Candles.

    Rows with missing/non-numeric fields are dropped.
    """
    if not isinstance(raw, list):
        raise ValueError("unexpected candleSnapshot shape (want a list)")
    out: dict[int, Candle] = {}
    for r in raw:
        try:
            o, h, lo, c = num(r["o"]), num(r["h"]), num(r["l"]), num(r["c"])
            if None in (o, h, lo, c):
                continue
            t = int(r["t"])
            out[t] = Candle(t=t, T=int(r["T"]), o=o, h=h, l=lo, c=c,
                            v=num(r.get("v")) or 0.0, n=int(r.get("n") or 0))
        except (KeyError, TypeError, ValueError):
            continue
    return [out[t] for t in sorted(out)]


def _candle_request(coin: str, interval: str, start_ms: int, end_ms: int):
    return post_json(INFO_URL, {"type": "candleSnapshot",
                                "req": {"coin": coin, "interval": interval,
                                        "startTime": int(start_ms), "endTime": int(end_ms)}})


def fetch_candles(coin: str, interval: str, start_ms: int, end_ms: int, *,
                  max_rows: int = MAX_CANDLES_PER_REQUEST) -> list[Candle]:
    """Candles of ``coin`` with open time in ``[start_ms, end_ms]`` (ms since epoch, UTC).

    Paginates forward in chunks of ``max_rows - 1`` intervals, so no single
    request can hit the per-request row cap (whether the venue would return
    the first or the last N rows of a too-wide window does not matter).
    Windows older than Hyperliquid's retention simply yield no rows.
    Sequential requests only (rate-limit etiquette). Raises ``HttpError`` if
    a request fails.
    """
    if interval not in INTERVAL_MS:
        raise ValueError(f"unsupported interval {interval!r}; use one of {sorted(INTERVAL_MS)}")
    start_ms, end_ms = int(start_ms), int(end_ms)
    if end_ms < start_ms:
        return []
    iv = INTERVAL_MS[interval]
    span = max(1, max_rows - 1) * iv          # inclusive window -> at most max_rows open times
    rows: list = []
    s = start_ms
    while s <= end_ms:
        e = min(end_ms, s + span - 1)
        raw = _candle_request(coin, interval, s, e)
        if isinstance(raw, list):
            rows.extend(raw)
        s = e + 1
    return [c for c in parse_candles(rows) if start_ms <= c.t <= end_ms]


def candle_at(candles: list[Candle], ts_ms: int) -> Candle | None:
    """The candle whose close best represents the price *at* ``ts_ms``.

    A candle ``[t, T]`` (T = t + interval - 1 ms) "contains" ts when
    ``t <= ts <= T + 1``; the earliest such candle wins. So for a ts exactly on
    a boundary (e.g. the 16:00:00 ET equity close) we take the candle that
    *ends* at ts — its close is the last trade before ts, no look-ahead —
    rather than the one that starts there.
    """
    best = None
    for c in candles:
        if c.t <= ts_ms <= c.T + 1 and (best is None or c.T < best.T):
            best = c
    return best


def price_at(coin: str, ts: datetime, *, intervals: tuple[str, ...] = PRICE_AT_INTERVALS) -> tuple[float | None, str]:
    """Hyperliquid trade price of ``coin`` at instant ``ts`` (tz-aware; naive = UTC).

    Close of the candle containing ``ts`` (see :func:`candle_at`), using 1m
    candles and falling back to 5m, 15m, 1h when the finer interval has no
    candle there (outside its retention window, or no trades in that bucket).
    Returns ``(price, interval_used)``, or ``(None, 'none')``. Never raises.
    An HTTP failure (after the HTTP layer's own retries; an unknown coin is
    an HTTP 500 at Hyperliquid) ends the search with ``(None, 'none')`` —
    a coarser interval would not fix it and would only add latency.
    The price error is at most one bucket of drift (≤1 min with 1m candles).
    """
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    ts_ms = int(round(ts.timestamp() * 1000))
    for interval in intervals:
        iv = INTERVAL_MS[interval]
        try:
            candles = fetch_candles(coin, interval, ts_ms - iv, ts_ms + iv)
        except (HttpError, ValueError) as exc:
            log.warning("price_at %s %s: %s", coin, interval, exc)
            return None, "none"
        c = candle_at(candles, ts_ms)
        if c is not None:
            return c.c, interval
    return None, "none"
