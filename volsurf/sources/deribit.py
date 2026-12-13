"""Deribit option chains: inverse (coin-margined) BTC/ETH and USDC-linear alts.

Public ``GET https://www.deribit.com/api/v2/public/...``; no keys.

Facts this module relies on (verified 2026-12-13, see DESIGN.md §3):

* ``get_book_summary_by_currency?currency=BTC&kind=option`` (also ``ETH``,
  ``USDC``) returns ``{"result": [row, ...]}``. The USDC book holds every
  linear alt (BTC_USDC, ETH_USDC, SOL_USDC, HYPE_USDC, XRP_USDC, ...): filter
  by instrument-name prefix.
* Instrument names ``BTC-18DEC26-50000-C`` / ``BTC-1JAN27-...`` (1- or 2-digit
  day) / ``XRP_USDC-25DEC26-2d5-C`` (``d`` is the decimal point: 2.5).
  Expiry instant: **08:00 UTC** on that date.
* Row prices: inverse books quote premiums in **coin** (BTC per 1 BTC
  notional); USDC books in USDC per 1 unit. ``mark_iv`` is in **percent**.
  ``underlying_price`` is the per-expiry forward (future or synthetic) the mark
  was computed from.
* Pricing convention (re-verified in tests/test_sources.py on the fixture):
  ``mark_price * (F if inverse else 1) == Black76(F=underlying_price, K, T,
  mark_iv/100, r=0)`` with ``T = (expiry - creation_timestamp) / 365d``.
  Residuals are ~0.03 vol-pt median, explained by ``underlying_price`` taking 2-3
  slightly different values within one expiry (snapshot jitter).
  Hence the USD conversion for inverse rows: ``usd = coin_price * underlying_price``
  (the row's own forward), exactly Deribit's convention.
* ``get_index_price?index_name=...`` for spot. Index names verified to exist:
  ``btc_usd, eth_usd`` (inverse books settle on these) and ``hype_usdc,
  sol_usdc, btc_usdc, eth_usdc, xrp_usdc, avax_usdc, trx_usdc`` (USDC-linear
  books settle on the ``<coin>_usdc`` index; the rows'
  ``estimated_delivery_price`` matches it). ``hype_usd``/``sol_usd`` also
  exist but are not the settlement index of the USDC options.
"""

from __future__ import annotations

import logging
import statistics
from collections import Counter, defaultdict
from datetime import datetime, timezone

from ..http import HttpError, get_json
from ..types import OptionChain, OptionQuote
from . import SourceError, median_or_none, num, pos, utc_from_ms, utc_now

log = logging.getLogger("volsurf.sources.deribit")

BASE_URL = "https://www.deribit.com/api/v2/public/"
VENUE = "deribit"

# Book currencies whose options are coin-margined (premium quoted in the coin).
INVERSE_CURRENCIES = frozenset({"BTC", "ETH"})

# base coin -> settlement index name (verified live 2026-12-13).
INDEX_NAMES: dict[tuple[str, str], str] = {
    ("BTC", "inverse"): "btc_usd",
    ("ETH", "inverse"): "eth_usd",
    ("BTC", "linear"): "btc_usdc",
    ("ETH", "linear"): "eth_usdc",
    ("HYPE", "linear"): "hype_usdc",
    ("SOL", "linear"): "sol_usdc",
    ("XRP", "linear"): "xrp_usdc",
    ("AVAX", "linear"): "avax_usdc",
    ("TRX", "linear"): "trx_usdc",
}

_MONTHS = {m: i + 1 for i, m in enumerate(
    ("JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"))}

EXPIRY_HOUR_UTC = 8


def settlement_for(currency: str) -> str:
    return "inverse" if currency.upper() in INVERSE_CURRENCIES else "linear"


def index_name_for(base: str, settlement: str) -> str:
    base = base.upper()
    return INDEX_NAMES.get((base, settlement),
                           f"{base.lower()}_usd" if settlement == "inverse" else f"{base.lower()}_usdc")


def parse_expiry(code: str) -> datetime:
    """'18DEC26' / '1JAN27' -> 08:00 UTC on that date (tz-aware)."""
    code = code.strip().upper()
    if len(code) < 6:
        raise ValueError(f"bad Deribit expiry code {code!r}")
    day, mon, yy = code[:-5], code[-5:-2], code[-2:]
    if not day.isdigit() or mon not in _MONTHS or not yy.isdigit():
        raise ValueError(f"bad Deribit expiry code {code!r}")
    return datetime(2000 + int(yy), _MONTHS[mon], int(day), EXPIRY_HOUR_UTC, tzinfo=timezone.utc)


def parse_strike(s: str) -> float:
    """'50000' -> 50000.0; '2d5' -> 2.5 ('d' is Deribit's decimal point)."""
    v = float(s.strip().lower().replace("d", "."))
    if not v > 0:
        raise ValueError(f"bad strike {s!r}")
    return v


def parse_instrument(name: str) -> tuple[str, datetime, float, str]:
    """'HYPE_USDC-25DEC26-98-C' -> ('HYPE_USDC', 2026-12-25 08:00Z, 98.0, 'C')."""
    parts = name.split("-")
    if len(parts) != 4:
        raise ValueError(f"not an option instrument: {name!r}")
    root, exp, strike, cp = parts
    cp = cp.upper()
    if cp not in ("C", "P"):
        raise ValueError(f"bad option type in {name!r}")
    return root, parse_expiry(exp), parse_strike(strike), cp


def parse_book_summary(rows, prefix: str, base: str, settlement: str, spot: float | None) -> OptionChain:
    """Book-summary rows -> :class:`OptionChain` in USD per 1 coin, decimal vols.

    ``rows`` may be the ``result`` list or the whole JSON-RPC response.
    Only instruments starting with ``prefix`` ('BTC-', 'HYPE_USDC-') are kept.
    Inverse rows are converted with the row's own ``underlying_price``; an
    inverse row without one is dropped (cannot be converted). Expired rows
    (expiry <= as_of) are dropped. ``as_of`` = max ``creation_timestamp``.
    ``forwards[expiry]`` = median ``underlying_price`` over the expiry's rows.
    A malformed row is skipped and counted in ``meta['n_skipped']``.
    """
    if isinstance(rows, dict):
        if rows.get("error"):
            raise SourceError(f"deribit error payload: {rows.get('error')}")
        rows = rows.get("result", [])
    if not isinstance(rows, list):
        raise ValueError("unexpected Deribit book-summary shape")
    if settlement not in ("inverse", "linear"):
        raise ValueError(f"settlement must be 'inverse' or 'linear', not {settlement!r}")
    inverse = settlement == "inverse"

    mine = [r for r in rows if isinstance(r, dict) and str(r.get("instrument_name", "")).startswith(prefix)]
    stamps = [num(r.get("creation_timestamp")) for r in mine]
    stamps = [s for s in stamps if s is not None]
    as_of = utc_from_ms(max(stamps)) if stamps else utc_now()

    quotes: list[OptionQuote] = []
    fwd_by_exp: dict[datetime, list[float]] = defaultdict(list)
    skipped: Counter = Counter()
    for r in mine:
        name = r["instrument_name"]
        try:
            _root, expiry, strike, cp = parse_instrument(name)
        except ValueError:
            skipped["bad_name"] += 1
            continue
        if expiry <= as_of:
            skipped["expired"] += 1
            continue
        fwd = pos(r.get("underlying_price"))
        if inverse and fwd is None:
            skipped["no_underlying_px"] += 1
            continue
        conv = fwd if inverse else 1.0
        bid, ask, mark = pos(r.get("bid_price")), pos(r.get("ask_price")), pos(r.get("mark_price"))
        iv = pos(r.get("mark_iv"))
        quotes.append(OptionQuote(
            venue=VENUE,
            symbol=name,
            underlying=base,
            expiry=expiry,
            strike=strike,
            cp=cp,
            bid=bid * conv if bid is not None else None,
            ask=ask * conv if ask is not None else None,
            mark=mark * conv if mark is not None else None,
            venue_iv=iv / 100.0 if iv is not None else None,
            underlying_px=fwd,
            open_interest=num(r.get("open_interest")),
            volume=num(r.get("volume")),
        ))
        if fwd is not None:
            fwd_by_exp[expiry].append(fwd)

    quotes.sort(key=lambda q: (q.expiry, q.strike, q.cp))
    forwards = {e: float(statistics.median(v)) for e, v in sorted(fwd_by_exp.items())}
    chain = OptionChain(
        venue=VENUE, underlying=base, as_of=as_of, spot=spot, quotes=quotes,
        settlement=settlement, exercise="european", forwards=forwards,
        meta={
            "prefix": prefix,
            "n_raw": len(mine),
            "n_quotes": len(quotes),
            "n_skipped": dict(skipped),
            # Deribit's own estimate of the settlement index, a spot fallback.
            "estimated_delivery_price": median_or_none(num(r.get("estimated_delivery_price")) for r in mine),
            "premium_units_raw": "coin" if inverse else "USDC",
        },
    )
    return chain


def fetch_index_price(index_name: str) -> float:
    raw = get_json(BASE_URL + f"get_index_price?index_name={index_name}")
    px = pos((raw or {}).get("result", {}).get("index_price")) if isinstance(raw, dict) else None
    if px is None:
        raise SourceError(f"deribit: no index_price for {index_name}")
    return px


def fetch_chain(currency: str, prefix: str, base: str) -> OptionChain:
    """Live chain: ``currency`` book ('BTC'|'ETH'|'USDC'), ``prefix`` filter, ``base`` coin.

    ``settlement`` = 'inverse' for coin books, 'linear' for USDC. ``spot`` is
    the settlement index (``get_index_price``); if that call fails the median
    ``estimated_delivery_price`` of the rows is used and flagged in
    ``meta['spot_source']``. Raises ``SourceError`` if no instrument matches.
    """
    currency = currency.upper()
    settlement = settlement_for(currency)
    url = BASE_URL + f"get_book_summary_by_currency?currency={currency}&kind=option"
    chain = parse_book_summary(get_json(url), prefix, base.upper(), settlement, None)
    if not chain.quotes:
        raise SourceError(f"deribit: no live {prefix}* options in the {currency} book")
    index_name = index_name_for(base, settlement)
    spot_source = f"index:{index_name}"
    try:
        chain.spot = fetch_index_price(index_name)
    except (HttpError, SourceError) as exc:
        log.warning("deribit index %s unavailable (%s); using estimated_delivery_price", index_name, exc)
        chain.spot, spot_source = chain.meta.get("estimated_delivery_price"), "estimated_delivery_price"
    chain.meta.update({"currency": currency, "index_name": index_name, "spot_source": spot_source,
                       "source_url": url})
    return chain
