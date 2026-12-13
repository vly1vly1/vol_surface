"""Bybit options (cross-check only): USDT-settled linear options, e.g. HYPE.

Public ``GET https://api.bybit.com/v5/market/tickers?category=option&baseCoin=HYPE``.

Facts this module relies on (verified 2026-12-13, see DESIGN.md §3):

* Response ``{"retCode": 0, "result": {"category": "option", "list": [...]}, "time": ms}``.
* ``symbol`` = ``HYPE-29JAN27-45-P-USDT`` (base-expiry-strike-type-settleCoin;
  older books omit the settle coin). Expiry 08:00 UTC.
* Numbers are strings. Premiums in USDT per 1 coin (linear). ``markIv``,
  ``bid1Iv``, ``ask1Iv`` are **decimals**; 0 means "none". ``underlyingPrice``
  is the per-expiry forward and ``indexPrice`` the spot index.
* Convention (checked on a live snapshot): ``markPrice == Black76(underlyingPrice,
  K, T, markIv, r=0)`` with T = (expiry - time)/365d (median 0.007 vol-pt);
  ``vega`` is per 1 vol point.
"""

from __future__ import annotations

import statistics
from collections import Counter, defaultdict
from datetime import datetime

from ..http import get_json
from ..types import OptionChain, OptionQuote
from . import SourceError, median_or_none, num, pos, utc_from_ms, utc_now
from .deribit import parse_expiry, parse_strike   # same DDMMMYY + 08:00 UTC convention

VENUE = "bybit"
URL_TEMPLATE = "https://api.bybit.com/v5/market/tickers?category=option&baseCoin={base}"


def parse_symbol(symbol: str) -> tuple[str, datetime, float, str]:
    """'HYPE-29JAN27-45-P-USDT' -> ('HYPE', 2027-01-29 08:00Z, 45.0, 'P')."""
    parts = symbol.split("-")
    if len(parts) not in (4, 5):
        raise ValueError(f"not a Bybit option symbol: {symbol!r}")
    base, exp, strike, cp = parts[:4]
    cp = cp.upper()
    if cp not in ("C", "P"):
        raise ValueError(f"bad option type in {symbol!r}")
    return base.upper(), parse_expiry(exp), parse_strike(strike), cp


def parse_bybit(raw, base: str = "HYPE") -> OptionChain:
    """Bybit option tickers -> :class:`OptionChain` (USD per coin, decimal vols, UTC).

    ``as_of`` = response ``time``; ``spot`` = median ``indexPrice``;
    ``forwards[expiry]`` = median ``underlyingPrice``. Rows of another base
    coin, malformed rows and expired rows are skipped and counted.
    """
    if not isinstance(raw, dict):
        raise ValueError("unexpected Bybit payload")
    if raw.get("retCode", 0) != 0:
        raise SourceError(f"bybit error {raw.get('retCode')}: {raw.get('retMsg')}")
    base = base.upper()
    rows = (raw.get("result") or {}).get("list") or []
    as_of = utc_from_ms(raw["time"]) if num(raw.get("time")) else utc_now()

    quotes: list[OptionQuote] = []
    fwd_by_exp: dict[datetime, list[float]] = defaultdict(list)
    index_px: list[float] = []
    skipped: Counter = Counter()
    for r in rows:
        try:
            sym_base, expiry, strike, cp = parse_symbol(str(r["symbol"]))
        except (KeyError, ValueError, TypeError):
            skipped["bad_symbol"] += 1
            continue
        if sym_base != base:
            skipped["other_base"] += 1
            continue
        if expiry <= as_of:
            skipped["expired"] += 1
            continue
        fwd = pos(r.get("underlyingPrice"))
        quotes.append(OptionQuote(
            venue=VENUE,
            symbol=r["symbol"],
            underlying=base,
            expiry=expiry,
            strike=strike,
            cp=cp,
            bid=pos(r.get("bid1Price")),
            ask=pos(r.get("ask1Price")),
            mark=pos(r.get("markPrice")),
            venue_iv=pos(r.get("markIv")),
            venue_bid_iv=pos(r.get("bid1Iv")),
            venue_ask_iv=pos(r.get("ask1Iv")),
            underlying_px=fwd,
            open_interest=num(r.get("openInterest")),
            volume=num(r.get("volume24h")),
            bid_size=num(r.get("bid1Size")),
            ask_size=num(r.get("ask1Size")),
            venue_delta=num(r.get("delta")),
            venue_gamma=num(r.get("gamma")),
            venue_vega=num(r.get("vega")),      # per 1 vol point
            venue_theta=num(r.get("theta")),    # per day
        ))
        if fwd is not None:
            fwd_by_exp[expiry].append(fwd)
        ix = pos(r.get("indexPrice"))
        if ix is not None:
            index_px.append(ix)

    quotes.sort(key=lambda q: (q.expiry, q.strike, q.cp))
    return OptionChain(
        venue=VENUE, underlying=base, as_of=as_of, spot=median_or_none(index_px), quotes=quotes,
        settlement="linear", exercise="european",
        forwards={e: float(statistics.median(v)) for e, v in sorted(fwd_by_exp.items())},
        meta={"n_raw": len(rows), "n_quotes": len(quotes), "n_skipped": dict(skipped),
              "premium_units_raw": "USDT"},
    )


def fetch_chain(base: str = "HYPE") -> OptionChain:
    """Live Bybit option chain for ``base``. Raises on HTTP failure or an empty chain."""
    base = base.upper()
    url = URL_TEMPLATE.format(base=base)
    chain = parse_bybit(get_json(url), base)
    if not chain.quotes:
        raise SourceError(f"bybit: no live {base} options")
    chain.meta["source_url"] = url
    return chain
