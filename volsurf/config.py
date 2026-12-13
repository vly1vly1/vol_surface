"""The universe, and every tunable knob, in one place.

Each asset pairs a Hyperliquid perpetual (the 24/7 price reference) with the
deepest listed-options market for the same exposure. Hyperliquid itself lists
no options, so vol must come from elsewhere:

* crypto  -> Deribit (BTC/ETH inverse; HYPE/SOL USDC-linear)
* stocks  -> CBOE delayed chains for the stock itself
* proxies -> CBOE chains on an ETF that holds the asset (GLD for gold, SPY for
  the S&P 500 ...). Implied vol is scale-invariant (an ETF is a constant
  multiple of what it holds, so log-returns — and hence vol — are identical);
  only STRIKES need mapping, via a ratio measured at the same instant.

Add a name by appending an AssetSpec. Nothing else needs to change.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class AssetSpec:
    id: str                    # short id, used for file names: docs/data/<id>.json
    name: str                  # display name
    asset_class: str           # 'crypto' | 'equity' | 'commodity' | 'index'
    hl_symbol: str             # Hyperliquid coin name, e.g. 'BTC', 'xyz:MU'
    hl_dex: str                # '' for the main dex, 'xyz' for HIP-3 builder perps
    venue: str                 # options venue: 'deribit' | 'cboe'
    venue_symbol: str          # 'BTC' / 'HYPE' (deribit base) or 'MU' / 'GLD' (cboe ticker)
    deribit_currency: str | None = None   # book-summary currency: 'BTC', 'ETH' or 'USDC'
    deribit_prefix: str | None = None     # instrument prefix: 'BTC-' or 'HYPE_USDC-'
    proxy: bool = False        # True when the venue underlying is an ETF proxy (ratio != ~1)
    cross_checks: tuple = ()   # ((venue, symbol), ...) secondary IV sources for overlay
    blurb: str = ""            # one line for the UI
    caveats: tuple = ()        # known modelling caveats shown in the UI


UNIVERSE: tuple[AssetSpec, ...] = (
    # ---------------- crypto: Deribit, 24/7, European, cash-settled ----------------
    AssetSpec("BTC", "Bitcoin", "crypto", "BTC", "", "deribit", "BTC",
              deribit_currency="BTC", deribit_prefix="BTC-",
              blurb="Deribit BTC options (coin-margined, the deepest crypto vol market).",
              caveats=("Inverse options: premiums converted to USD at the per-expiry forward.",)),
    AssetSpec("ETH", "Ether", "crypto", "ETH", "", "deribit", "ETH",
              deribit_currency="ETH", deribit_prefix="ETH-",
              blurb="Deribit ETH options (coin-margined).",
              caveats=("Inverse options: premiums converted to USD at the per-expiry forward.",)),
    AssetSpec("HYPE", "Hyperliquid", "crypto", "HYPE", "", "deribit", "HYPE",
              deribit_currency="USDC", deribit_prefix="HYPE_USDC-",
              cross_checks=(("bybit", "HYPE"),),
              blurb="Deribit HYPE USDC-linear options; Bybit HYPE options as a cross-check.",
              caveats=("Younger, thinner market: wider bid/ask, fewer strikes — fits are less certain.",)),
    AssetSpec("SOL", "Solana", "crypto", "SOL", "", "deribit", "SOL",
              deribit_currency="USDC", deribit_prefix="SOL_USDC-",
              blurb="Deribit SOL USDC-linear options."),
    # ---------------- commodities via ETF proxies (CBOE) ----------------
    AssetSpec("GOLD", "Gold", "commodity", "xyz:GOLD", "xyz", "cboe", "GLD", proxy=True,
              blurb="GLD options mapped to Hyperliquid xyz:GOLD via a same-instant price ratio.",
              caveats=("GLD options are American-style; only OTM quotes are used, so the early-exercise premium is small.",)),
    AssetSpec("SILVER", "Silver", "commodity", "xyz:SILVER", "xyz", "cboe", "SLV", proxy=True,
              blurb="SLV options mapped to Hyperliquid xyz:SILVER."),
    AssetSpec("CL", "WTI Crude", "commodity", "xyz:CL", "xyz", "cboe", "USO", proxy=True,
              blurb="USO options mapped to Hyperliquid xyz:CL.",
              caveats=("USO rolls futures, so it is NOT a constant multiple of front-month WTI: the ratio drifts and the vol is an approximation.",)),
    # ---------------- equity indices via ETF proxies ----------------
    AssetSpec("SP500", "S&P 500", "index", "xyz:SP500", "xyz", "cboe", "SPY", proxy=True,
              blurb="SPY options mapped to Hyperliquid xyz:SP500."),
    AssetSpec("NDX", "Nasdaq-100", "index", "xyz:XYZ100", "xyz", "cboe", "QQQ", proxy=True,
              blurb="QQQ options mapped to Hyperliquid xyz:XYZ100."),
    # ---------------- single stocks (CBOE, the stock's own chain) ----------------
    AssetSpec("MU", "Micron", "equity", "xyz:MU", "xyz", "cboe", "MU",
              blurb="Micron listed options vs the 24/7 Hyperliquid xyz:MU perp."),
    AssetSpec("SNDK", "SanDisk", "equity", "xyz:SNDK", "xyz", "cboe", "SNDK",
              blurb="SanDisk listed options vs the 24/7 Hyperliquid xyz:SNDK perp."),
    AssetSpec("NVDA", "NVIDIA", "equity", "xyz:NVDA", "xyz", "cboe", "NVDA",
              blurb="NVIDIA listed options vs Hyperliquid xyz:NVDA."),
    AssetSpec("TSLA", "Tesla", "equity", "xyz:TSLA", "xyz", "cboe", "TSLA",
              blurb="Tesla listed options vs Hyperliquid xyz:TSLA."),
    AssetSpec("COIN", "Coinbase", "equity", "xyz:COIN", "xyz", "cboe", "COIN",
              blurb="Coinbase listed options vs Hyperliquid xyz:COIN."),
    AssetSpec("MSTR", "Strategy (MicroStrategy)", "equity", "xyz:MSTR", "xyz", "cboe", "MSTR",
              blurb="MSTR listed options vs Hyperliquid xyz:MSTR — a levered-BTC equity."),
)

UNIVERSE_BY_ID = {a.id: a for a in UNIVERSE}


@dataclass(frozen=True)
class Params:
    # --- expiry selection ---
    min_days: float = 0.25              # drop expiries closer than this (calendar days)
    max_years: float = 1.1              # drop expiries further than this
    max_expiries: int = 16              # per asset, after the filters (keep nearest + spread out)
    surface_min_days: float = 2.0       # 3-D surface grid starts at the first expiry >= this
    min_quotes_per_slice: int = 5       # OTM, two-sided, filtered quotes needed to fit a slice

    # --- quote filters ---
    max_rel_spread: float = 0.60        # (ask-bid)/mid above this -> drop
    min_mid_usd: float = 0.01           # premiums below this are tick noise -> drop
    max_abs_k_sigmas: float = 4.5       # drop |ln(K/F)| > this * atm_vol * sqrt(T)
    iv_floor: float = 0.01              # IV solver garbage filter (decimal)
    iv_cap: float = 6.0

    # --- rates ---
    rate_fallback: float = 0.04         # flat USD rate if put-call parity cannot pin one (assumption; shown in UI)

    # --- surface grid ---
    k_grid_n: int = 41                  # log-moneyness grid points for the 3-D surface
    k_grid_sigmas: float = 2.5          # grid half-width in units of 1y-normalised ATM vol * sqrt(T_max)
    delta_grid: tuple = (0.05, 0.10, 0.15, 0.20, 0.25, 0.30, 0.35, 0.40, 0.45, 0.50,
                         0.55, 0.60, 0.65, 0.70, 0.75, 0.80, 0.85, 0.90, 0.95)  # call deltas
    density_points: int = 121

    # --- realized vol ---
    rv_windows_days: tuple = (7, 10, 30, 60, 90)
    rv_history_days: int = 365          # daily candles requested from Hyperliquid
    # Hyperliquid perps (xyz: equities included) trade 24/7, so their daily
    # candles are CALENDAR days; implied vols here use ACT/365 calendar time.
    # Annualise realized vol with 365 for every asset so IV and RV are
    # comparable (DESIGN.md §6 explains the weekend caveat for equities).
    annualization_days: int = 365

    # --- probabilities table, as % moves from the HL price ---
    prob_levels_pct: tuple = (-30, -20, -15, -10, -5, 5, 10, 15, 20, 30)

    # --- output ---
    history_max_points: int = 24 * 120  # per asset, hourly-ish points kept in history.json


PARAMS = Params()

# Hyperliquid funding = premium term + clamp(interest - premium, +-0.05 %/h), so
# whenever the perp trades close to its oracle the hourly rate sits EXACTLY at
# the dex's fixed interest baseline: a floor that says nothing about crowding.
# Hourly decimals per dex ('' = main, 'xyz' = HIP-3 builder dex); observed live
# 2026-12-13: main 0.00125 %/h (= 0.01 %/8h, 10.95 %/yr), xyz half of that
# (5.475 %/yr). A dex not listed here has no known baseline (null in the JSON).
HL_FUNDING_BASELINE_HOURLY: dict[str, float] = {"": 0.0000125, "xyz": 0.00000625}
# funding within this many annualized decimals of the baseline (0.5 bp/yr) counts as "at the baseline"
HL_FUNDING_BASELINE_TOL_ANN = 0.00005

# Network etiquette. Generic, anonymous User-Agents only — never put personal
# details (names, emails, handles) in request headers.
USER_AGENT = "vol-surface-research/0.1 (read-only)"
BROWSER_USER_AGENT = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")
HTTP_TIMEOUT_S = 25.0
