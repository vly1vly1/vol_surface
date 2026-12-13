"""Market-data adapters. Every adapter returns the normalized records of
:mod:`volsurf.types` and honours its UNIT CONTRACT (USD premiums per 1 unit of
the venue underlying, USD strikes in the venue frame, decimal vols, tz-aware
UTC datetimes, exact settlement instants).

Layout of each adapter module
-----------------------------
* a pure ``parse_*`` function: raw JSON (as the venue returns it) -> records.
  No network, no clock (the clock is passed in) => unit-testable from fixtures.
* a ``fetch_*`` function: one or a few public GET/POST calls through
  :mod:`volsurf.http`, then the parser.

Venues (all public, unauthenticated, read-only — DESIGN.md §3):
``hyperliquid`` (perps + candles), ``deribit`` (crypto options),
``cboe`` (US listed options, 15-min delayed), ``bybit`` (HYPE options cross-check).

This module also holds the tiny numeric helpers the adapters share and a
dispatcher, :func:`fetch_chain_for`, that maps an :class:`AssetSpec` to the
right adapter call. Submodules are imported lazily so importing
``volsurf.sources`` never touches the network or heavy modules.
"""

from __future__ import annotations

import math
import statistics
from datetime import datetime, timezone

__all__ = ["fetch_chain_for", "fetch_cross_check", "fetch_venue_chain", "SourceError"]


class SourceError(RuntimeError):
    """A venue answered, but not with usable data (empty chain, error payload...)."""


# ----------------------------------------------------------------------------
# shared helpers (kept here so every adapter parses numbers the same way)
# ----------------------------------------------------------------------------

def num(x) -> float | None:
    """Parse a venue number (float, int or numeric string) -> finite float, else None.

    Venues send numbers as strings (Hyperliquid, Bybit), JSON numbers (Deribit,
    CBOE), ``None``/``""`` for missing, and occasionally "NaN".
    """
    if x is None or isinstance(x, bool):
        return None
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def pos(x) -> float | None:
    """Like :func:`num`, but values <= 0 become None.

    Used for quantities where 0 is the venue's way of saying "no value":
    bid/ask of 0 (no quote), IV of 0 (not computed), price of 0.
    """
    v = num(x)
    return v if v is not None and v > 0.0 else None


def utc_from_ms(ms) -> datetime:
    """Epoch milliseconds -> tz-aware UTC datetime."""
    return datetime.fromtimestamp(float(ms) / 1000.0, tz=timezone.utc)


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def median_or_none(values) -> float | None:
    vals = [v for v in values if v is not None and math.isfinite(v)]
    return float(statistics.median(vals)) if vals else None


# ----------------------------------------------------------------------------
# dispatcher
# ----------------------------------------------------------------------------

def fetch_venue_chain(venue: str, symbol: str, *, deribit_currency: str | None = None,
                      deribit_prefix: str | None = None):
    """Fetch one option chain from ``venue`` for ``symbol``.

    * ``deribit``: ``symbol`` is the base coin ('BTC', 'HYPE'); currency/prefix
      default to the inverse book for BTC/ETH and the USDC-linear book otherwise.
    * ``cboe``: ``symbol`` is the ticker ('MU', 'GLD').
    * ``bybit``: ``symbol`` is the base coin ('HYPE').
    """
    venue = venue.lower()
    if venue == "deribit":
        from . import deribit
        base = symbol.upper()
        cur = deribit_currency or (base if base in deribit.INVERSE_CURRENCIES else "USDC")
        prefix = deribit_prefix or (f"{base}-" if cur == base else f"{base}_{cur}-")
        return deribit.fetch_chain(cur, prefix, base)
    if venue == "cboe":
        from . import cboe
        return cboe.fetch_chain(symbol)
    if venue == "bybit":
        from . import bybit
        return bybit.fetch_chain(symbol)
    raise ValueError(f"unknown options venue {venue!r}")


def fetch_chain_for(spec):
    """Primary options chain for an :class:`volsurf.config.AssetSpec`."""
    return fetch_venue_chain(spec.venue, spec.venue_symbol,
                             deribit_currency=spec.deribit_currency,
                             deribit_prefix=spec.deribit_prefix)


def fetch_cross_check(venue: str, symbol: str):
    """Secondary chain for an overlay, e.g. ``('bybit', 'HYPE')`` from ``spec.cross_checks``."""
    return fetch_venue_chain(venue, symbol)
