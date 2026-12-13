"""Normalized market-data records shared by every source and the analytics.

THE UNIT CONTRACT (read this before touching a source adapter)
--------------------------------------------------------------
* All premiums (bid/ask/mark) are in **USD per 1 unit of the venue underlying**
  (1 BTC, 1 HYPE, 1 share of MU, 1 share of GLD ...). Inverse (coin-margined)
  Deribit premiums are converted: usd = coin_price * underlying_px (the
  per-expiry forward Deribit reports), which is exactly Deribit's own convention
  (verified: Black76(F,K,T,mark_iv)/F == mark_price to ~1e-4 relative).
* All strikes are in USD, in the **venue** frame (GLD strikes for gold, not
  gold-ounce strikes). Mapping to the Hyperliquid frame is done downstream with
  a measured ratio — never inside an adapter.
* All implied vols are **decimals** (0.55 == 55%). Venues that report percent
  (Deribit mark_iv 62.31) are divided by 100 in the adapter.
* All datetimes are timezone-aware **UTC**.
* `expiry` is the exact settlement instant: Deribit/Bybit/Binance 08:00 UTC;
  US equity/ETF options 16:00 America/New_York on the expiry date (DST-aware).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime


@dataclass(frozen=True)
class OptionQuote:
    venue: str                      # 'deribit' | 'cboe' | 'bybit' | 'binance'
    symbol: str                     # venue instrument id, e.g. 'BTC-18DEC26-50000-C'
    underlying: str                 # venue underlying, e.g. 'BTC', 'HYPE', 'MU', 'GLD'
    expiry: datetime                # tz-aware UTC settlement instant
    strike: float                   # USD, venue frame
    cp: str                         # 'C' or 'P'
    bid: float | None = None        # USD per 1 unit underlying; None if no bid
    ask: float | None = None        # USD per 1 unit underlying; None if no ask
    mark: float | None = None       # venue mark/theo in USD, if published
    venue_iv: float | None = None   # venue mark IV, decimal
    venue_bid_iv: float | None = None
    venue_ask_iv: float | None = None
    underlying_px: float | None = None   # venue's forward/underlying for THIS expiry, if published
    open_interest: float | None = None   # contracts (venue units)
    volume: float | None = None          # contracts traded today / 24h (venue units)
    bid_size: float | None = None
    ask_size: float | None = None
    venue_delta: float | None = None
    venue_gamma: float | None = None
    venue_vega: float | None = None
    venue_theta: float | None = None


@dataclass
class OptionChain:
    venue: str                      # 'deribit' | 'cboe' | 'bybit' | 'binance'
    underlying: str                 # venue underlying symbol ('BTC', 'HYPE', 'GLD', 'MU')
    as_of: datetime                 # UTC instant the quotes are valid for
    spot: float | None              # venue spot/index of the underlying at as_of
    quotes: list[OptionQuote] = field(default_factory=list)
    # 'inverse' (Deribit BTC/ETH), 'linear' (Deribit USDC, Bybit, Binance),
    # 'equity' (US listed, physically settled)
    settlement: str = "linear"
    exercise: str = "european"      # 'european' | 'american'
    # Venue-published forward per expiry (Deribit underlying_price). Keyed by expiry.
    forwards: dict[datetime, float] = field(default_factory=dict)
    meta: dict = field(default_factory=dict)   # free-form: source url, n_raw, venue iv30, ...


@dataclass(frozen=True)
class PerpSnapshot:
    """One Hyperliquid perpetual, from metaAndAssetCtxs."""
    symbol: str                     # 'BTC', 'HYPE', 'xyz:MU'
    dex: str                        # '' (main) or 'xyz'
    as_of: datetime                 # UTC, local clock at fetch time
    mid: float | None
    mark: float | None
    oracle: float | None
    funding_hourly: float | None    # Hyperliquid funding is paid HOURLY; decimal per hour
    open_interest: float | None     # in units of the coin
    day_ntl_vlm: float | None       # 24h notional volume, USD
    prev_day_px: float | None
    premium: float | None
    impact_bid: float | None
    impact_ask: float | None
    max_leverage: float | None


@dataclass(frozen=True)
class Candle:
    t: int          # open time, ms since epoch UTC
    T: int          # close time, ms
    o: float
    h: float
    l: float
    c: float
    v: float        # base volume
    n: int          # trade count
