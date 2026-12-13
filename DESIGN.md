# vol_surface — design contract

What the options market is pricing for names you can trade on Hyperliquid:
implied-volatility surfaces, skew, term structure, risk-neutral densities,
realized-vs-implied, and the full set of Greeks — built like a vol desk would,
published as a static site on GitHub Pages and refreshed by a scheduled
GitHub Action.

This file is the contract between modules. If you change an interface or the
JSON schema, change it here first.

---

## §1 Hard rules (security & privacy) — non-negotiable

1. **No environment-variable reads, anywhere.** No access to the process
   environment (the `os` module's environ mapping or getenv, `.env` loader
   libraries, Node's process env), no reading `.env*` files — in Python, JS or
   CI scripts we write. `tests/test_no_secrets.py` greps the tree and fails on
   any of these (so do not even *name* those APIs literally in code/docs).
2. **No keys, wallets, signing, or private endpoints.** Every data source is a
   public, unauthenticated, read-only market-data endpoint (§3).
3. **No personal data** in code, headers, commits, or the site. User-Agents are
   the generic strings in `volsurf/config.py`. No names, emails, handles,
   wallet addresses or local paths in any output file.
4. **Never read files outside this repo** at runtime (in particular nothing
   from sibling projects). Sibling projects were consulted for *conventions*
   only.
5. Generated data lives in `docs/data/` and is gitignored; CI rebuilds it.

## §2 Layout and ownership

```
volsurf/
  __init__.py, types.py, config.py      # shared contract (owner: lead)
  http.py                               # tiny stdlib HTTP helper: GET/POST JSON, retries, UA
  core/
    black.py      # pricing, implied vol, Greeks (generalized BSM with carry b)
    svi.py        # raw-SVI per-slice calibration, arbitrage checks, density
    forward.py    # implied forward & discount factor from put-call parity
    interp.py     # total-variance interpolation across expiries, delta<->strike
  sources/
    hyperliquid.py  # perps snapshot (main + xyz dex), candles
    deribit.py      # option chains (inverse BTC/ETH, linear USDC alts)
    cboe.py         # US listed chains (delayed)
    bybit.py        # HYPE cross-check
  surface.py        # per-asset pipeline: chain -> filtered quotes -> IVs -> fits -> grids
  realized.py       # realized-vol estimators, vol cone
  analytics.py      # term structure, skew metrics, events, probabilities, weekend gap
  narrative.py      # auto-generated "desk note" (plain-English what-is-priced)
  build.py          # orchestrates everything, writes docs/data/*.json (CLI: python -m volsurf.build)
scripts/            # thin wrappers / one-offs
tests/              # pytest; fixtures are small trimmed real snapshots
docs/               # GitHub Pages site (static; no build step)
  index.html        # dashboard
  learn.html        # the teaching guide (vol surfaces + every Greek, interactive)
  assets/app.js, assets/greeks.js, assets/style.css
  data/             # generated JSON (gitignored)
.github/workflows/refresh.yml   # cron build + Pages deploy
```

Python: stdlib + numpy + scipy only. JS: vanilla ES2020 + Plotly.js (pinned CDN)
+ KaTeX (pinned CDN) for formulas. No bundler, no npm install for the site.

## §3 Data sources (all public, verified 2026-12-13)

### Hyperliquid — `POST https://api.hyperliquid.xyz/info`, JSON body
* `{"type":"metaAndAssetCtxs"}` → `[meta, ctxs]`; `meta.universe[i].name`
  aligns with `ctxs[i]` (`midPx, markPx, oraclePx, funding, openInterest,
  dayNtlVlm, prevDayPx, premium, impactPxs`). **Builder (HIP-3) perps need
  `"dex":"xyz"`** — they are absent from the default dex. Names come back
  prefixed: `xyz:MU`.
* `{"type":"candleSnapshot","req":{"coin":"xyz:MU","interval":"1d","startTime":ms,"endTime":ms}}`
  → list of `{t,T,o,h,l,c,v,n}` (strings). Intervals: 1m 5m 15m 1h 4h 1d.
  Max ~5000 candles per request, and only the most recent ~5000 candles per
  interval are retained (1m ≈ 3.5 days, 5m ≈ 17 days, 1h ≈ 208 days); older
  windows return `[]`. `price_at` therefore falls back 1m → 5m → 15m → 1h.
* Funding is **hourly**. Annualize: `f_ann = funding_hourly * 24 * 365`.
* Rate limit: 1200 weight/min/IP, shared by every client on the IP. Every
  `/info` request we make weighs 20, and `candleSnapshot` adds 1 per 60 rows
  returned (a 366-row 1d window ≈ 26, a 720-row 1h window ≈ 32). ⚠ Corrected
  (review): a full build is ~45 requests weighing ~1.0k (was 1124 with 30 days
  of 1h candles), not "~50 calls — fine"; see the build as-built notes for the
  weight budget. Keep requests sequential.

### Deribit — `GET https://www.deribit.com/api/v2/public/...`
* `get_book_summary_by_currency?currency=BTC&kind=option` (also `ETH`, `USDC`).
  USDC returns every linear alt (BTC, SOL, ETH, HYPE, XRP, TRX, AVAX) —
  filter by `instrument_name` prefix (`HYPE_USDC-`, `SOL_USDC-`).
* Instrument names: `BTC-18DEC26-50000-C`, `HYPE_USDC-25DEC26-98-C`; a strike
  may contain `d` as the decimal point (`XRP_USDC-..-2d5-C` = 2.5).
* Per row: `bid_price, ask_price, mark_price, mark_iv (percent),
  underlying_price (the per-expiry forward), underlying_index, open_interest,
  volume, creation_timestamp (ms)`.
* **Verified pricing convention** (re-verified 2026-12-13 in `tests/test_sources.py`:
  median rel. error 4e-4 BTC / 9e-4 HYPE, ≈0.03 vol-pt; the residual is a uniform
  0.5–1.7 bp per-expiry offset of `underlying_price` vs the forward used for the
  mark — after refitting it >80% of rows match to 1e-3):
  inverse: `mark_price_coin = Black76(F=underlying_price, K, T, mark_iv, r=0) / F`;
  linear USDC: `mark_price_usdc = Black76(F, K, T, mark_iv, r=0)`.
  T = (expiry − creation_timestamp)/(365·86400), **expiry 08:00 UTC**.
  So for inverse rows: `usd = coin_price * underlying_price`.
* `get_index_price?index_name=btc_usd` (`eth_usd`, `hype_usdc`, `sol_usdc`) for spot
  (all verified; USDC-linear options settle on the `<coin>_usdc` index).

### CBOE delayed quotes — `GET https://cdn.cboe.com/api/global/delayed_quotes/options/{TICKER}.json`
* **Needs** a browser User-Agent (`config.BROWSER_USER_AGENT`) **and**
  `Referer: https://www.cboe.com/` + `Origin: https://www.cboe.com`, and must
  follow the redirect to `cdn-api.cboe.com`; otherwise 403.
* `data` has the underlying (`current_price, close, bid, ask, iv30,
  last_trade_time` in America/New_York local time, e.g. `2026-12-11T15:59:59`)
  and `options`: list of `{option: "MU270319P01220000", bid, ask, bid_size,
  ask_size, iv, open_interest, volume, delta, gamma, vega, theta, rho, theo,
  last_trade_price, ...}`.
* OCC symbol: `ROOT` + `YYMMDD` + `C|P` + strike×1000 zero-padded to 8 digits.
  Root may differ from the ticker (e.g. weeklies/adjusted roots) — parse from
  the RIGHT: last 15 chars are `YYMMDDCSSSSSSSS`.
* Expiry instant: **16:00 America/New_York** on the date (use `zoneinfo`).
  Includes already-expired same-day rows → drop T ≤ 0.
* The feed also carries non-vanilla roots, e.g. `B1MU`/`B1SPY` ($1 binary
  contracts: C+P theo = 1.00, zero OI) → keep only `root == ticker` by default.
* `iv` is a decimal; `vega` is per vol point, `theta` per calendar day; 0 means
  "none" for bid/ask/iv/theo. `current_price` keeps moving after the close
  (extended hours), `close` is the regular-session close.
* **as_of / spot** for a CBOE chain, from the underlying's `last_trade_time`
  (ET local): time-of-day ≥ 15:59 → session closed: `spot = close`, `as_of =`
  that date 16:00 ET; < 09:30 → pre-market: option quotes are the previous
  session's: `spot = close`, `as_of` = previous session 16:00 ET; otherwise
  intraday: `spot = current_price`, `as_of = last_trade_time`. Over a weekend
  this is Friday 16:00 ET; all option T are measured from it. A ticker's CDN
  file can lag a session (USO did on 2026-12-13) — as_of then says so.
* Equity options are **American**. We use OTM quotes only (puts K<F, calls
  K≥F), for which the early-exercise premium is small, and price them as
  European Black-76 on the implied forward. State this caveat in the UI.

### Bybit (cross-check only) — `GET https://api.bybit.com/v5/market/tickers?category=option&baseCoin=HYPE`
* Rows have `symbol` (`HYPE-29JAN27-45-P-USDT`), `bid1Price, ask1Price,
  markPrice, markIv, bid1Iv, ask1Iv, underlyingPrice, openInterest, delta,
  gamma, vega, theta`. Linear, expiry 08:00 UTC, IVs are decimals.

### Adapter API (`volsurf/sources/`) — all return `volsurf/types.py` records
```python
sources.fetch_chain_for(spec) -> OptionChain             # dispatch on spec.venue (deribit|cboe)
sources.fetch_cross_check(venue, symbol) -> OptionChain  # e.g. ('bybit', 'HYPE') from spec.cross_checks
hyperliquid.fetch_perps(dex="") -> dict[str, PerpSnapshot]   # keys as HL returns them: 'BTC', 'xyz:MU'
hyperliquid.fetch_candles(coin, interval, start_ms, end_ms) -> list[Candle]   # open time in [start, end]
hyperliquid.price_at(coin, ts) -> (price | None, interval_used | 'none')      # close of the candle containing ts
deribit.fetch_chain(currency, prefix, base); cboe.fetch_chain(ticker); bybit.fetch_chain(base)
```
Parsers (`parse_meta_and_ctxs`, `parse_candles`, `parse_book_summary`,
`parse_cboe`, `parse_bybit`) are pure. Fetchers raise `HttpError` /
`SourceError` (empty chain, error payload); the caller degrades.
`python -m volsurf.sources.smoke` checks every asset live.

### Sources and HTTP — as built (review fixes; additive)
* **`http.py` failure budget.** `retries` = attempts; backoff sleeps (0.75,
  1.5, 3 s …, ≤ 10 s) only *between* attempts, never after the last. Each
  request has an overall `deadline` (keyword on `get_json`/`post_json`,
  default `DEADLINE_FACTOR` 2.5 × `timeout`): no attempt or sleep starts past
  it and each attempt's socket timeout is clipped to the time left (a tarpit
  now costs 62.5 s per request at the 25 s timeout, was 111 s). Per-host
  circuit breaker: after `HOST_FAIL_LIMIT` = 2 consecutive requests to one
  host give up (connection errors, timeouts, retryable statuses), further
  requests to it raise `HttpError("skipped …")` at once for `HOST_COOLDOWN_S`
  = 600 s; a success or any definite answer (e.g. 404) resets it;
  `http.reset_host_state()` clears it. `http.client` errors (IncompleteRead,
  resets, TLS) are retried and end as `HttpError` instead of escaping raw.
* **gzip.** Requests send `Accept-Encoding: gzip` (callers may override) and
  `_request` decodes `gzip`/`deflate` with a 256 MB decoded-size cap; corrupt,
  truncated or unknown encodings raise `HttpError`. Verified live 2026-12-13:
  CBOE USO 2.47 MB → 330 kB on the wire (also through the `cdn-api` redirect);
  Deribit and Bybit compress too; Hyperliquid answers uncompressed.
* **CBOE** `fetch_chain` uses `cboe.TIMEOUT_S` = 15 s. **NYSE early closes**
  (`cboe.is_early_close(d)`: the Friday after Thanksgiving, 24 Dec and 3 Jul
  when Monday–Thursday; 2025-07-03, 2025-11-28, 2025-12-24, 2026-11-27,
  2026-12-24, 2027-11-26, 2028-07-03, 2028-11-24): `cboe.session_close(d)` is
  13:00 ET, so `expiry_instant` is 13:00 ET (Christmas-week weeklies expire Thu
  24 Dec 2026 at 18:00Z, not 21:00Z), and in `as_of_and_spot` the "closed"
  threshold is 12:59 on that day and a pre-market `as_of` after it is the
  13:00 close. Event time (`analytics.trading_years`) counts such a session
  as 3.5 of 6.5 h: it uses `cboe.session_close(d)` (done in the docs/frontend
  review pass).

## §4 Quant core interfaces (`volsurf/core/`)

All functions are pure and vectorize over numpy arrays where noted.

### `black.py` — generalized Black-Scholes-Merton with cost of carry `b`
Haug's formulation; one engine covers every case:
`b = r` (no dividends), `b = r − q`, `b = 0` (Black-76 on a forward/future;
crypto with r = 0 too). For pricing off a forward use `S = F, b = 0`, and
discount with `r` (Deribit: r = 0).

```python
def d1_d2(S, K, T, sigma, b) -> tuple
def price(S, K, T, sigma, r, b, cp) -> float|ndarray          # cp: 'C'/'P' or +1/-1
def black76(F, K, T, sigma, cp, df=1.0) -> float|ndarray       # = df * undiscounted Black
def implied_vol(price, S, K, T, r, b, cp, *, lo=1e-4, hi=10.0, tol=1e-10) -> float  # nan if no solution
def implied_vol_black76(price, F, K, T, cp, df=1.0) -> float   # convenience wrapper
def implied_vol_vec(prices, F, K, T, cp, df=1.0) -> ndarray    # loop is fine; robust > fast
def greeks(S, K, T, sigma, r, b, cp) -> dict
def strike_from_delta(delta, F, T, sigma, cp, df=1.0) -> float # forward (undiscounted) delta
def inverse_delta(F, K, T, sigma, cp) -> float                 # coin-margined (Deribit) delta, see learn page
```
IV solver: bracket on [lo, hi] and solve with Brent (scipy.optimize.brentq) on
price; reject prices outside no-arbitrage bounds (intrinsic ≤ p ≤ upper bound)
→ `nan`. Must round-trip price→IV→price to 1e-8 relative for 0.05 ≤ σ ≤ 3,
1 day ≤ T ≤ 3y, 0.3 ≤ K/F ≤ 3.

`greeks()` returns **all** of, in these units (document in the docstring):

| key | definition | unit returned |
|---|---|---|
| `price` | option value | USD |
| `delta` | ∂V/∂S | per $1 |
| `gamma` | ∂²V/∂S² | per $1 per $1 |
| `vega` | ∂V/∂σ | USD per 1.00 vol (÷100 for per vol-point) |
| `theta` | ∂V/∂t (calendar time, i.e. −∂V/∂T) | USD per year (÷365 per day) |
| `rho` | ∂V/∂r (b moves with r, i.e. b=r−q) | USD per 1.00 rate |
| `vanna` | ∂²V/∂S∂σ = ∂Δ/∂σ | per $1 per 1.00 vol |
| `volga` | ∂²V/∂σ² (vomma) | USD per vol² |
| `charm` | ∂Δ/∂t (= −∂Δ/∂T) | per year |
| `veta` | ∂vega/∂t | per year |
| `speed` | ∂Γ/∂S | per $1³ |
| `zomma` | ∂Γ/∂σ | per vol |
| `color` | ∂Γ/∂t | per year |
| `ultima` | ∂volga/∂σ | per vol³ |
| `dual_delta` | ∂V/∂K | |
| `dual_gamma` | ∂²V/∂K² | (this times 1/df is the risk-neutral density) |
| `elasticity` | Δ·S/V (lambda, leverage) | |
| `d1`, `d2`, `prob_itm` | N(d2) for calls / N(−d2) for puts (risk-neutral, b-forward) | |

Tests verify every Greek against central finite differences of `price`, and
put-call parity, on a grid that includes b=0, b=r, b=r−q.

### `svi.py` — raw SVI per expiry slice
Total implied variance `w(k) = a + b(ρ(k−m) + sqrt((k−m)² + s²))`,
`k = ln(K/F)`, `w = σ²T`.

```python
@dataclass
class SVIParams: a: float; b: float; rho: float; m: float; sigma: float
def svi_w(k, p) -> ndarray                    # total variance
def svi_iv(k, T, p) -> ndarray                # implied vol = sqrt(w/T)
def fit_svi(k, iv, T, weights=None) -> tuple[SVIParams, dict]   # dict: rmse_volpts, n, success, method
def g_function(k, p) -> ndarray               # Gatheral's butterfly density factor; >= 0 means no butterfly arb
def butterfly_check(p, k_range) -> dict       # {"ok": bool, "min_g": float, "k_at_min": float}
def calendar_check(params_by_T: list[tuple[float, SVIParams]], k_grid) -> list[dict]  # w(k,T2) >= w(k,T1)
def density_from_svi(p, T, F, df=1.0, n=121, k_range=None) -> dict  # {"K","pdf","cdf"} via Breeden–Litzenberger on SVI call prices
```
Fit method: **Zeller–Mrazek quasi-explicit** (outer 2-D search over (m, s),
inner constrained linear least squares for (a, d, c)) or SLSQP, with
constraints `b ≥ 0`, `|ρ| < 1`, `s > 0`, `a + b·s·sqrt(1−ρ²) ≥ 0` and the Lee
wing bound `b(1+|ρ|) ≤ 2`. Weights: by default inversely proportional to the
bid-ask spread in vol (clipped), so tight quotes dominate. Must recover known
params from synthetic noisy data (test). Must never throw on ≥5 points — return
the best fit with `success=False` rather than raise. The density must integrate
to ≈1 (test, tolerance 2%) and the cdf must be monotone.

### `forward.py` — implied forward & discount factor (CBOE equity chains)
```python
def implied_forward(strikes, call_mids, put_mids, T, spot, *, call_spreads=None, put_spreads=None,
                    rate_fallback=0.04) -> dict   # {"F","df","r_implied","method","n_pairs"}
```
Put-call parity `C − P = df·(F − K)`: weighted LS of (C−P) on K over the
strikes nearest the money with both sides quoted → slope = −df, intercept =
df·F. Use ~6–12 strikes closest to where C≈P. If df is implausible (outside
`[exp(−0.15T), exp(0.03T)]`) or <3 pairs, fix `df = exp(−r·T)` with
`r = rate_fallback` and solve for F only; record `method`.

### `interp.py`
```python
def total_variance_interp(T_target, Ts, w_at_k) -> float   # linear in total variance at fixed k (calendar-arb-safe if inputs are)
def constant_maturity(T_target, slices, k=0.0) -> float      # e.g. 30-day ATM vol
def delta_to_k(delta, T, slice_params, cp='C') -> float      # solve k for a given forward delta on the fitted smile (fixed point)
```

### Quant core — as built (additive details; nothing above is changed)
* **black**: also exports `cp_sign(cp)` (→ ±1.0, arrays ok) and `GREEK_KEYS`
  (the exact key tuple of `greeks()`). `implied_vol_black76` also takes
  keyword-only `lo, hi, tol`. Degenerate inputs never raise: `T ≤ 0` →
  intrinsic, `σ ≤ 0` → discounted forward intrinsic, `S,K ≤ 0` → nan; in
  `greeks()` only `price, delta, dual_delta, prob_itm` survive degeneracy (step
  functions), the rest are nan. IV is solved on the log of the OTM-equivalent
  undiscounted price (ITM converted by parity), Brent + guarded Newton polish:
  OTM premiums round-trip to ~1e-9 relative down to 1e-300; an ITM price whose
  time value is below ~1e-10 of the price is numerically pure intrinsic → nan.
  `rho` is the b=r−q rate sensitivity (b moves with r); for a Black-76 option
  on a fixed future the rate sensitivity would be −T·V instead.
* **svi**: `fit_svi(k, iv, T, weights=None, *, robust=True)`; info keys
  `rmse_volpts, n, success, method, message, objective (weighted MSE, vol-pts²),
  outliers` (indices into the INPUT arrays dropped by the iterated robust pass:
  |resid − median| > max(6·robust sd, 3 vol pts, 5% of median IV), ≤10% of
  points, ≤3 refits). Rho is bounded at |ρ| ≤ 0.999. Helpers:
  `SVIParams.to_dict()`, `as_svi_params(p)` (accepts SVIParams / dict / 5-seq),
  `svi_w_derivs(k, p) -> (w, w', w'')`. `butterfly_check(p, k_range=(-1.5, 1.5))`
  also accepts an explicit k array; `min_g` is `-inf` if w ≤ 0 somewhere
  (JSON writers must map non-finite → null). `calendar_check` returns one dict
  per consecutive pair after sorting by T: `{"i1","i2" (indices into the input
  list), "T1","T2","ok","min_diff" (min w2−w1),"k_at_min","n_violations"}`.
  `density_from_svi` uses the analytic Breeden–Litzenberger second derivative
  (Gatheral–Jacquier: pdf = g(k)·n(d2)/(K·sqrt(w)), cdf = N(−d2) + n(d2)·w'/(2√w));
  `df` cancels. Default grid: n points uniform in k from d2 = +6 to d2 = −6
  (adaptive). Returns ndarrays `K, pdf, cdf, k` plus `mass, mean, tail_lo,
  tail_hi, neg_mass, clipped` (negative pdf from butterfly arbitrage is clipped
  to 0 and reported; the cdf is then the integral of the clipped pdf).
* **forward**: extra keys `n_trimmed, resid_rmse`; `method` ∈ `"pcp"`,
  `"pcp_fixed_rate"`, `"spot_carry"` (no usable pairs: F = spot·e^{rT}),
  `"failed"` (nan). Uses the 12 strikes nearest the C−P zero crossing, LS
  weights 1/(spread_C+spread_P)² (spread floored at 10% of the median), one
  trimming pass at 3.5 robust sd. Keyword `fixed_rate=None`: when given, the
  regression is skipped, df = exp(−fixed_rate·T) and F = weighted median of
  K + (C−P)/df over those strikes (`method="pcp_fixed_rate"`). Reason: on
  American chains the early-exercise premium of ITM puts biases the regression
  df upward (live GLD/SPY long-dated df up to 1.03, i.e. negative rates; MU
  r = 9.5 % / −1.4 %), which shifts F. The pipeline uses it for CBOE.
* **interp**: slices are lists of `(T, SVIParams)` or dicts `{"T", "svi"}`;
  malformed slices are skipped. Flat-vol extrapolation outside the expiry
  range. Extra helpers: `k_to_delta(k, T, p, cp='C')` and
  `constant_maturity_delta(T_target, slices, delta, cp='C')` (vol at a fixed
  forward delta, interpolated in total variance — for cm30 rr25/bf25). Put
  deltas: negative values, or a positive magnitude with cp='P'.
* **ATM / pillar accuracy (review fix, additive).** Raw SVI is a 5-parameter
  curve. On tight, dense chains it cannot follow the smile across the money:
  on 2026-12-13 SPY/QQQ were fitted below the quoted ATM bid on most near-ATM
  quotes, and the SVI ATM was ~0.5 vol pt under a model-free read of the mids
  (NVDA 0.6, MU 0.4, BTC 0.2). Its 25Δ butterfly was ~0.4 vol pt too high:
  about twice the market's on SPY, where the market BF25 is about 0.3. That
  is a shape limit: even an exactly pinned ATM leaves BF25 0.3 too high,
  because the error moves to the shoulders. The core therefore offers:
  * `svi.market_atm(k, iv, bid_iv=None, ask_iv=None, *, n_near=6)` →
    `{"iv","half_spread","se","band","n","method","bracketed"}`: the
    model-free ATM vol. It is a weighted local quadratic through the quotes
    nearest k = 0 (weights 1/spread² × tricube), guarded by the linear
    interpolation of the two bracketing quotes. `se` is its standard error
    (≥ 5 quotes). `band` = iv ± half the bid/ask width at k = 0 (None without
    bid/ask or when one side of the forward has no quote).
  * `fit_svi(..., atm_band=(iv_lo, iv_hi))`: a hard constraint on σ_SVI(0).
    It is exact in the quasi-explicit inner solve, because w(0) is linear in
    (a, u, v): if the free optimum lies outside the band, the constrained
    optimum sits on the violated edge, so a is eliminated. The SLSQP polish
    carries the band as two inequalities. Extra info keys: `atm_band`,
    `atm_pinned` (the band binds; `method` gets `+atm`) and `atm_band_ok`.
    Bad bands are ignored and the `message` says so. Default None (unchanged
    behaviour). `svi.atm_band_violation(p, T, band)` gives the distance outside
    the band in vol, for penalties in other refits (`surface.arbfree_refit`).
  * `interp.market_vol_at_delta(k, iv, T, delta, cp, bid_iv, ask_iv)`: the
    model-free vol at a forward delta. Each quote's delta uses its own vol,
    and the same local estimator runs in delta space. Returns `+ "k"`, and
    `bracketed=False` / `method="nearest"` beyond the last quote.
  * `interp.market_pillars(k, iv, T, bid_iv, ask_iv, *, deltas=(0.25, 0.10),
    svi=None)` → `atm_iv, ivXXc, ivXXp, rrXX, bfXX` (nan if not bracketed) plus
    the sub-dicts. With `svi=` it adds `headline` and `source`. `headline`
    takes each fitted pillar (SVI at k = 0 and at the smile-consistent ±Δ)
    and clamps it into the model-free value ± `interp.pillar_tolerance` =
    min(half-spread, max(2·se, 0.02 vol pt)); rr/bf are rebuilt from those.
    `source` is per pillar `"fit"|"market"`. Tight, smooth quotes overrule
    the curve; on thin, noisy chains the fit stays, since it smooths better.
    Replayed 2026-12-13 build, median (headline − model-free) vs (raw SVI −
    model-free): SPY ATM −0.02 vs −0.44, BF25 +0.02 vs +0.38; QQQ ATM −0.04
    vs −0.45; NVDA ATM −0.19 vs −0.64, BF25 +0.10 vs +0.59; MU ATM −0.20 vs
    −0.40. COIN/MSTR/SNDK/SOL are essentially unchanged.
  * `interp.constant_maturity_vol(T_target, Ts, vols)`: per-slice pillar vols
    interpolated in total variance (flat-vol extrapolation), for cm30 built
    from headline pillars.
  ⚠ Wiring them in was left to the pipeline. Done since (see §5 as built,
  "Headline pillars"): `surface.build_slice` passes
  `atm_band=market_atm(...)["band"]` to `fit_svi` and to `arbfree_refit`, and
  `slice_metrics` publishes `market_pillars(..., svi=p)["headline"]`. The
  `analytics` cm30 interpolates those per-slice values with
  `constant_maturity_vol`.

## §5 Per-asset pipeline (`surface.py` + `analytics.py`)

1. Fetch: HL perp snapshot (`spec.hl_symbol`), options chain (`spec.venue`).
2. For each expiry with `min_days ≤ days ≤ max_years·365` (cap `max_expiries`,
   preferring the nearest ones plus the standard monthlies further out):
   * **Forward**: Deribit → `underlying_price` of that expiry; CBOE →
     `forward.implied_forward`. Record `df` (Deribit: 1.0).
   * **Quotes**: OTM only (K<F puts, K≥F calls), two-sided, mid ≥
     `min_mid_usd`, rel. spread ≤ `max_rel_spread`, mid within no-arb bounds.
     Compute `bid_iv, mid_iv, ask_iv` with `implied_vol_black76(price, F, K, T,
     cp, df)`. Drop rows where mid_iv is nan or outside `[iv_floor, iv_cap]`.
     Drop |k| > `max_abs_k_sigmas · atm_guess · sqrt(T)`.
   * **Fit** SVI on (k, mid_iv), weights ∝ 1/max(ask_iv−bid_iv, 0.005).
   * **Per-slice metrics** (from the fitted smile, forward deltas):
     `atm_iv` (k=0), `rr25 = σ(25Δ call) − σ(25Δ put)`, `bf25 = ½(σ25c+σ25p) − σatm`,
     `rr10`, `bf10`, `skew_slope = dσ/dk at k=0`, `straddle` (ATM forward
     straddle price = call + put at K = F, USD, = 2·df·F·(2N(σ√T/2)−1); ⚠
     corrected in review: the original formula priced ONE leg, half the
     straddle), `implied_move_pct` (= straddle/(df·F) ≈ 0.8·σ√T, the market's
     expected absolute move to expiry), `fit_rmse_volpts`, butterfly
     diagnostics.
3. **Term structure**: `fwd_vol` between consecutive expiries
   `sqrt((w2−w1)/(T2−T1))` (nan + flag if w2<w1 → calendar arbitrage).
   **Event detection**: a forward vol > 1.5× the median of its neighbours flags
   an event window (e.g. MU earnings mid-Dec); report the implied event move
   `sqrt(max(0, (w2−w1) − σ_base²(T2−T1)))` with σ_base = median forward vol
   of the non-flagged windows, as a % 1-sd move.
4. **Constant-maturity 30d**: ATM iv, rr25, bf25 interpolated in total variance.
5. **Surface grids** (expiries with days ≥ `surface_min_days`):
   * moneyness grid: k ∈ symmetric range covering ±`k_grid_sigmas`·σatm·√T at
     the longest expiry (clipped to [−1.5, 1.5]); iv matrix rows = expiries.
     Store `moneyness = exp(k)` too (K/F) for plotting.
   * delta grid: `delta_grid` call deltas (0.05…0.95; 0.75Δ call ≡ 25Δ put),
     iv matrix rows = expiries.
6. **Risk-neutral density** per expiry from the SVI slice (Breeden–Litzenberger),
   K axis in both venue and HL frames.
7. **Probabilities**: for `prob_levels_pct` moves from the HL price, P(S_T > L)
   and P(S_T < L) at each expiry (from the cdf), plus the 1-sd range
   `F·exp(±σatm√T)` and a "touch" approximation `≈ 2·P(finish beyond)` (label it
   an approximation).
8. **Frame mapping**: `ratio = HL price at venue as_of / venue spot at as_of`.
   The HL price at the venue as_of comes from the HL 1-minute (or 5-minute)
   candle containing `as_of` (fallback: current mid, flagged). For crypto,
   as_of ≈ now and ratio ≈ HL mid / Deribit index (basis, tiny). Every strike
   gets `K_hl = K·ratio`.
9. **Weekend / off-hours gap** (CBOE assets): `hl_now / hl_at_venue_close − 1`,
   and its z-score vs the front ATM vol: `ln(hl_now/hl_close) / (σ_front·sqrt(Δt/365d))`.
   This is what Hyperliquid's 24/7 market is pricing while the options market
   is shut. Note that calendar-time σ overstates weekend variance.
10. **Carry**: HL funding annualized vs options-implied carry (crypto:
    `ln(F/S)/T` per expiry; equities: `r_implied`). Shown in the term chart.
11. **Greeks**: per quote store `delta` (forward delta from the fitted vol) and
    `vega` (per vol point); plus `greeks_atm` = full `greeks()` dict for the
    ATM call & put at the ~30d expiry (spot = HL frame).
12. **Realized** (§6) and **VRP** = `cm30.atm_iv − rv.cc_30d`.
13. **Narrative** (§8): bullet sentences built from the numbers.

Every stage must degrade, not crash: a failed slice is skipped with a warning;
a failed asset produces `status: "error"` in the manifest with the message,
and the build continues.

## §6 Realized vol (`realized.py`)

From HL daily candles (calendar days; HL trades 24/7) and hourly candles (last
30 days; ⚠ as built: the last 8 days, `build.HOURLY_RV_DAYS`, since only the
7-day hourly RV uses them and each 60 rows cost rate-limit weight). Annualize daily with √365, hourly with √(24·365).
* close-to-close for windows 7/10/30/60/90d,
* Parkinson, Garman–Klass, Rogers–Satchell, Yang–Zhang (30d),
* hourly close-to-close 7d,
* rolling 30d close-to-close series over the whole history (for the chart),
* vol cone: for windows (7,10,30,60,90) the min/25%/50%/75%/max of the
  rolling RV over history, plus the current value.
Caveat (show in UI): xyz equity perps trade on weekends with little volume,
so √365 calendar RV is the right comparison with ACT/365 IV but weekend days
dilute it; listing history may be short (record `history_days`).

## §7 JSON schema (the frontend's only input)

Numbers are plain JSON numbers (vols as decimals), `null` when unavailable.
Timestamps ISO-8601 UTC with `Z`. Keep files compact (no indentation; round
floats sensibly: prices 6 sig figs, vols 5 decimals).

### `docs/data/manifest.json`
```json
{
  "generated_at": "2026-12-13T14:00:00Z",
  "build": {"version": "0.1.0", "duration_s": 42.1},
  "assets": [
    {"id": "BTC", "name": "Bitcoin", "class": "crypto", "status": "ok",
     "hl_symbol": "BTC", "venue": "deribit", "venue_symbol": "BTC",
     "as_of": "2026-12-13T13:51:37Z", "hl_mid": 47924.5, "chg24h": -0.012,
     "funding_ann": 0.076, "atm30": 0.52, "rr25_30": -0.041, "bf25_30": 0.012,
     "rv30": 0.47, "vrp30": 0.05, "front_move_pct": 0.031, "n_expiries": 12,
     "message": null}
  ],
  "errors": [{"id": "XYZ", "message": "..."}]
}
```
`status`: `"ok" | "stale" | "error"` (stale = reused previous snapshot).

### `docs/data/<ID>.json`
```json
{
  "id": "MU", "name": "Micron", "class": "equity", "status": "ok",
  "generated_at": "...Z", "as_of": "...Z",
  "blurb": "...", "caveats": ["..."], "warnings": ["..."],
  "venue": {"name": "cboe", "symbol": "MU", "spot": 756.75, "settlement": "equity",
            "exercise": "american", "iv30_venue": 0.787},
  "hl": {"symbol": "xyz:MU", "mid": 771.29, "mark": 771.32, "oracle": 770.66,
         "funding_hourly": 0.0000282, "funding_ann": 0.247, "open_interest": 177764.4,
         "day_ntl_vlm": 8005251, "prev_day_px": 760.1, "chg24h": 0.0147,
         "px_at_venue_asof": 757.1},
  "ratio": 1.0005,                       // HL frame / venue frame (K_hl = K * ratio)
  "weekend": {"active": true, "venue_close": 756.75, "hl_now": 771.29,
              "move_pct": 0.0187, "z": 0.92, "hours": 46.0},   // null for crypto
  "expiries": [
    {"expiry": "2026-12-18", "expiry_ts": "2026-12-18T21:00:00Z", "T": 0.0192, "days": 7.0,
     "forward": 757.0, "forward_hl": 757.4, "df": 0.9992, "r_implied": 0.041, "fwd_method": "pcp",
     "atm_iv": 0.95, "rr25": -0.02, "bf25": 0.03, "rr10": -0.04, "bf10": 0.09,
     "skew_slope": -0.25, "straddle": 75.1, "implied_move_pct": 0.099,
     "fwd_vol": 1.2, "event": true, "fit_rmse_volpts": 0.8, "n_quotes": 48,
     "svi": {"a": 0.01, "b": 0.05, "rho": -0.3, "m": 0.01, "sigma": 0.1},
     "arb": {"butterfly_ok": true, "min_g": 0.12, "calendar_ok": true},
     "quotes": [ {"K": 700, "K_hl": 700.4, "k": -0.078, "cp": "P", "bid": 30.1, "ask": 31.0,
                  "bid_iv": 0.93, "mid_iv": 0.94, "ask_iv": 0.95, "venue_iv": 0.94,
                  "delta": -0.31, "vega": 0.52, "oi": 1200, "volume": 340} ],
     "fit": {"k": [...], "K": [...], "K_hl": [...], "iv": [...], "delta": [...]},   // 61 pts
     "density": {"K": [...], "K_hl": [...], "pdf": [...], "cdf": [...]},
     "cross": [ {"venue": "bybit", "K": 60, "K_hl": 60.1, "cp": "C", "iv": 0.95} ]   // optional overlay
    }
  ],
  "term": {"days": [...], "T": [...], "atm_iv": [...], "fwd_vol": [...], "rr25": [...], "bf25": [...],
           "implied_move_pct": [...], "carry": [...], "event": [...]},
  "cm30": {"atm_iv": 0.79, "rr25": -0.03, "bf25": 0.02},
  "events": [{"from": "2026-12-16", "to": "2026-12-18", "fwd_vol": 1.6, "implied_move_pct": 0.085}],
  "surface": {
     "moneyness": {"k": [...], "m": [...], "days": [...], "iv": [[...], ...]},   // rows = days
     "delta":     {"delta": [...], "days": [...], "iv": [[...], ...]}
  },
  "probabilities": [ {"expiry": "2026-12-18", "days": 7.0, "range1sd_hl": [700.1, 840.2],
      "levels": [ {"pct": -10, "level_hl": 694.2, "p_above": 0.86, "p_below": 0.14, "p_touch_approx": 0.28} ] } ],
  "greeks_atm": {"expiry": "2027-01-15", "days": 33.0, "S": 771.29, "K": 770.0, "sigma": 0.79, "r": 0.04, "b": 0.04,
                 "call": { "price": ..., "delta": ..., "gamma": ..., "vega": ..., "theta": ..., "rho": ...,
                           "vanna": ..., "volga": ..., "charm": ..., "veta": ..., "speed": ..., "zomma": ...,
                           "color": ..., "ultima": ..., "dual_delta": ..., "dual_gamma": ..., "elasticity": ... },
                 "put": { ... } },
  "realized": {"history_days": 200, "cc": {"7d": 0.6, "10d": ..., "30d": ..., "60d": ..., "90d": ...},
               "estimators_30d": {"close_close": ..., "parkinson": ..., "garman_klass": ...,
                                  "rogers_satchell": ..., "yang_zhang": ...},
               "hourly_7d": 0.55,
               "cone": {"windows": [7,10,30,60,90], "min": [...], "p25": [...], "p50": [...],
                        "p75": [...], "max": [...], "current": [...]},
               "series": {"t": ["2026-06-01", ...], "close": [...], "rv30": [...]}},
  "vrp30": 0.05,
  "desk_note": ["Options price a ±9.9% move in MU by Fri 18 Dec ...", "..."]
}
```

### `docs/data/history.json`
`{"<ID>": [{"t": "...Z", "hl": 771.3, "atm30": 0.79, "rr25": -0.03, "bf25": 0.02, "rv30": 0.6, "front_move": 0.099}, ...]}` —
one point appended per build (replace the last if <45 min apart), capped at
`history_max_points`. CI seeds it from the currently deployed site
(`--history-url`), so history survives across deploys without commits.
⚠ As built (review): only an HTTP 404 starts a fresh history (first deploy).
Any other failure to read the deployed copy (network, timeout, 5xx/429 after 5
attempts, non-JSON, not an object) aborts the build with exit code 2 before
anything is written, so CI stops ahead of deploy-pages and the deployed history
survives a transient outage.

## §8 Narrative (desk note)

3–7 sentences per asset, all derived from the data, e.g.:
* expected move: "Options price a ±X% (1-sd) move by <front/weekly expiry>;
  ±Y% by the ~30d expiry."
* skew: "25Δ risk reversal −Z vol pts: puts over calls — the market pays up for
  downside protection" (or calls over puts = upside chase / squeeze demand).
* term: contango vs backwardation (front ATM vs 3m ATM) and what it signals;
  event kinks ("a vol spike into 18 Dec — consistent with earnings; implied
  event move ±E%").
* VRP: implied vs realized (rich/cheap).
* HL context: funding (annualized) and, for CBOE names, the weekend move vs the
  options-implied range.
Neutral, explanatory tone. No trade recommendations — explain what is priced.

As built (review): **funding** is read against the dex's fixed baseline
(`hl.funding_baseline_ann`): within 0.5 bp/yr of it the note says "the venue's
fixed baseline interest rate with no premium on top, so it says nothing about
crowding"; otherwise it gives the points above (longs pay a premium; perp above
its oracle) or below (short demand; perp below its oracle) the baseline.
**Term shape** (`narrative.term_shape`): front vs ~90d ATM is "roughly flat"
unless the gap exceeds max(2 vol pts, 5 % of the back vol); only then
"inverted … near-term stress or a scheduled event is priced" or "contango".

### Pipeline, JSON and build — as built (additive; deviations marked ⚠)
Modules: `surface.py` (expiry selection, per-slice forward/quotes/fit/repair/
metrics/density, grids, records), `analytics.py` (term, events, cm30,
probabilities, weekend, greeks), `realized.py`, `narrative.py`, `build.py`
(pure `build_asset(...)` assembler + `Fetcher` network layer + `run()` / CLI).

* **Expiry selection** (`surface.select_expiries`): eligible = settles after
  now, `min_days ≤ days ≤ max_years·365`, ≥ 2·`min_quotes_per_slice` two-sided
  quotes. Priority tiers: first two + furthest; weeklies ≤ 45 d and quarterly
  monthlies; other monthlies; dailies ≤ 45 d; the rest. Monthly = third Friday
  ±1 day (CBOE, holiday-shifted Thursday) / last Friday (crypto). Slices are
  built in priority order until `max_expiries` fit, so a failed slice is
  back-filled.
* ⚠ **CBOE forward**: `implied_forward(..., fixed_rate=rate_fallback)` (df at
  4 %), see §4 as built; the free-regression rate is kept as diagnostic
  `r_pcp`. `|ln F/S| > 0.10 + 0.20·T` → spot-carry fallback with a warning.
  Crypto: `fwd_method = "venue"`, df = 1, `r_implied = null`.
* **Quote filter** additions: wing quotes whose mid is not strictly below
  the previous (nearer-the-money) kept quote are dropped — tick-floor runs
  such as SPY calls all 0.02×0.03 otherwise invert into an artificial IV
  upturn and fake call-spread arbitrage.
* **Static arbitrage** (`surface.arb_check`): butterfly (Gatheral g ≥ 0) AND
  vertical spreads (0 ≤ cdf ≤ 1) on the slice's data-supported range
  `k_valid` (`valid_k_range`: quoted range ± 1 local sd, at least ± 3 sd,
  never beyond ± 6 sd or |k| > 5). If either fails, or SVI σ is a degenerate
  kink, `arbfree_refit` refits SVI under g ≥ 1e-4, 0 ≤ cdf ≤ 1,
  b(1+|ρ|) ≤ 1.98 and min-variance ≥ 0 (quadratic-penalty continuation with
  bounded L-BFGS-B, several starts). A repair is rejected if it costs more
  than max(1.5, rmse) vol pts; `fit_method` gets `+arbfree`,
  `arbfree_refit: true`. Live 2026-12-13: 62 of 206 slices repaired, median
  cost 0.02 vol pt (max 0.18), 0 slices left with arbitrage.
* **Density** (`surface.slice_density`): `density_points` points uniform in k
  over `k_valid`. The cdf is the exact SVI Breeden–Litzenberger cdf; the pdf
  is the cdf increment per cell divided by its USD width. Integrating
  the pdf gives exactly `mass`. `tail_lo` / `tail_hi` are the masses
  beyond the grid, and `mass + tail_lo + tail_hi = 1`. pdf is per venue-frame
  USD. ⚠ `neg_mass` is not emitted (arbitrage-free by construction).
* **Metrics**: ⚠ `straddle = C + P` at K = F `= 2·df·F·(2N(σ√T/2) − 1)` and
  `implied_move_pct = straddle / (df·F) = 2·(2N(σ√T/2) − 1) = E|S_T − F|/F`
  ≈ √(2/π)·σ√T ≈ 0.80·σ√T (computed with erf, no cancellation at short T).
  Corrected in review: the first build used `2N(σ√T/2) − 1`, which is one ATM
  call, half the straddle; every `straddle`, `implied_move_pct`,
  `term.implied_move_pct`, manifest `front_move_pct` and history `front_move`
  doubled with the fix (same keys). Extra `sd_move_pct = σ√T` (≈ 1.25 ×
  `implied_move_pct`). `skew_slope = dσ/dk|₀`.
* ⚠ **Headline pillars** (review; changes the values of existing keys, not
  their names): `build_slice` computes `band = svi.market_atm(k, mid, bid,
  ask)["band"]` and fits with `fit_svi(..., atm_band=band)`. `arbfree_refit(...,
  atm_band=band)` adds a fixed-weight soft term `ARB_BAND_W·(100·
  atm_band_violation)²` (`ARB_BAND_W` = 100, not scaled by the continuation
  μ and not part of feasibility, so a band never blocks a repair). Best
  feasible candidates are ranked on fit + band term. `slice_metrics(T, F, df,
  p, rows)` publishes `interp.market_pillars(..., svi=p)["headline"]` as
  `atm_iv, rr25, bf25, rr10, bf10` (and the cm30 inputs `iv25c/iv25p/iv10c/
  iv10p`) whenever the headline ATM is finite. `straddle`, `implied_move_pct`
  and `sd_move_pct` use that published ATM. `skew_slope` and the surface,
  density and smile line stay pure SVI. New per-expiry keys: `atm_iv_svi`
  (SVI at k = 0), `atm_iv_mkt` and `atm_half_spread` (model-free ATM and
  half its bid/ask in vol; null when not bracketed), and `pillar_source`
  (`{atm_iv, iv25c, iv25p, iv10c, iv10p}` → "fit" | "market"; null without
  quotes). `build_slices` warns once per asset when |atm_iv_svi − atm_iv_mkt|
  > atm_half_spread + 0.02 vol pt on any slice (`ATM_WARN_TOL`); the tolerance
  ignores fits pinned exactly on the band edge. Replay of the 2026-12-13
  build: cm30 ATM SP500 0.1918 → 0.1963, NVDA 0.5898 → 0.5992; BF25 SP500
  0.0071 → 0.0036, NVDA 0.0162 → 0.0088; no warnings fired.
* ⚠ **cm30** (review): `analytics.cm30_block` interpolates the per-slice
  headline `atm_iv`, `iv25c`, `iv25p` with `interp.constant_maturity_vol`
  (total variance, flat-vol extrapolation); each pillar falls back to the
  SVI `constant_maturity` / `constant_maturity_delta` if that is nan.
  `analytics.trading_years` ends each session at `cboe.session_close(d)`.
* **Constant 7-day move** (review, additive): `analytics.constant_move(records,
  days)` interpolates the expiries' `atm_iv` in total variance to T = days/365
  (flat vol outside) and returns 2·erf(σ√T/(2√2)) = 2·(2N(σ√T/2) − 1); nan if
  unavailable. `build.MOVE_DAYS` = 7. Manifest row `move7_pct`, history point
  `move7`. `front_move_pct` / `front_move` are unchanged (first expiry).
* **Term** (`analytics.term_block`): `fwd_vol` in calendar time. Events are
  detected in US trading-session time for CBOE names (`trading_years`, NYSE
  holidays 2025–2028) and calendar time for crypto. A window is flagged when
  its forward vol > 1.5× the median of its neighbours AND > 1.25× the base
  forward vol; the second test stops one depressed slice from creating a
  false event. ⚠ `carry = ln(F/S)/T` for every venue (CBOE: r − q as
  priced, not `r_implied`), `null` under 7 days (close-time noise).
* **Probabilities**: from the exact SVI cdf at k = ln(L/ratio/F), clipped and
  made monotone across levels.
* ⚠ **greeks_atm**: the expiry nearest 30 d. CBOE: S = HL mid, r =
  `r_implied`, b = ln(F/S_venue)/T (the market carry r − q). Crypto: S =
  F·ratio, r = b = 0. K = listed strike nearest the forward (HL frame);
  σ = smile vol at K; T = time from now. Also `units`, `keys`, `K_venue`, `T`.
* **Realized**: zero-mean estimators, √365. ⚠ Equity perps are
  split-adjusted (`realized.detect_splits`; SNDK 10:1 on 2026-11-20 had made
  rv30 791 %); `splits` lists them and a warning is added. Also
  `annualization_days`.
* **Extra JSON keys** (all additive). Per expiry: `sd_move_pct, r_pcp,
  fit_method, arbfree_refit, fit_rmse_unconstrained (null unless repaired),
  n_outliers, n_in_spread, median_spread_volpts,
  venue_atm_iv, k_valid, fwd_var_negative, carry, density.{mass, tail_lo,
  tail_hi}, arb.{vertical_ok, k_at_min_g, calendar_min_dw}`, quote `outlier`
  (only when true), cross `{k, bid_iv, ask_iv, src}`. `term.{expiry,
  venue_atm_iv}`. `cm30.{iv25c, iv25p, extrapolated}`. `surface.*.expiry`.
  `venue.{iv30_venue_source, atm30_venue_marks, as_of_rule, n_quotes_raw}`.
  `hl.{px_interval, as_of, funding_baseline_ann}` (⚠ review: the dex's fixed
  funding interest baseline, annualized — main 0.1095, xyz 0.05475, from
  `config.HL_FUNDING_BASELINE_HOURLY`; null for an unknown dex). `weekend.{hl_at_close, sigma_front}`.
  `probabilities[].forward_hl`. `events[].{fwd_vol_ratio, clock}`. Manifest
  rows: `iv30_venue, weekend_move_pct`, ⚠ (review) `move7_pct` (constant
  7-day expected move, see "Constant 7-day move") and `funding_baseline_ann`
  (= `hl.funding_baseline_ann`). Per expiry ⚠ (review): `atm_iv_svi,
  atm_iv_mkt, atm_half_spread, pillar_source` (see "Headline pillars").
  History points ⚠ (review): `move7`. ⚠ The moneyness grid is `null`
  outside each row's `k_valid`.
* **Build**: `python -m volsurf.build --out docs/data [--only BTC,MU]
  [--fallback-url URL] [--history-url URL] [--no-history] [--quiet]`.
  * Each venue book is fetched once per build; the Deribit USDC book is
    shared by HYPE and SOL. Hyperliquid requests are spaced 0.6 s apart.
  * ⚠ (review) Hyperliquid weight budget: `Fetcher` books each request's
    estimated weight (20 + ⌈rows/60⌉ for candles) and sleeps whenever the
    trailing 60 s would exceed `HL_WEIGHT_BUDGET` = 900 of the venue's
    1200/min, leaving room for a second client. `Fetcher.price_at` runs the
    1m → 5m → 15m → 1h fallback itself through the spaced, budgeted
    `candles()`. Hourly candles: 8 days (was 30). The log ends with
    "Hyperliquid: N requests, weight W".
  * ⚠ (review) History seed: fetched FIRST, from `--history-url` with
    `?t=<epoch>` cache-busting (Pages serves `max-age=600`), 5 attempts within
    150 s. HTTP 404 → fresh; any other failure → `HistoryUnavailable`, exit 2,
    nothing written (§7 history). Fallback snapshots are cache-busted too.
  * ⚠ (review) Exception text that reaches the JSON (manifest `message`,
    `STALE:` warnings) goes through `build.redact`: absolute local paths →
    `<path>`, e-mail-like tokens → `<redacted>`, query strings dropped,
    300-character cap; public endpoint URLs are kept.
  * Per-asset isolation: on failure, reuse `<fallback-url>/<ID>.json` or the
    local file → `status: "stale"`, keeping its `as_of`, with a `STALE:` first
    warning. Synthetic `MOCK` files are never reused. Otherwise
    `status: "error"`.
  * `--only` runs keep the other manifest rows. A CBOE ticker a session
    behind its peers gets a warning.
  * JSON sanitizer: nan/inf → null; vols/probabilities 5 decimals (`VOL_KEYS`
    in build.py); everything else 6 significant figures.
  * Exit code 1 only if every requested asset errored; 2 if the deployed
    history could not be read (see above); else 0.

## §9 Frontend (docs/)

* `index.html`: overview grid of all assets (cards: HL price, 24h, ATM30,
  RR25, BF25, VRP, funding, status badge, as-of age) → click opens the asset
  view: desk note; 3-D surface (moneyness|delta toggle); smile per expiry
  (bid/ask IV error bars, mid points, SVI fit, venue IV, cross-venue overlay;
  x-axis strike-HL | strike-venue | log-moneyness | delta); term structure
  (ATM, forward vol, RR25, BF25, implied move, events); risk-neutral density +
  probabilities table; realized vs implied (RV series, cone, current IV);
  Greeks explorer (pick expiry/strike from the live surface → all Greeks,
  plus Greek-vs-spot curves and a spot×vol P&L heatmap for a chosen
  structure: long call/put, straddle, strangle, risk reversal, butterfly,
  calendar); history sparklines from `history.json`.
* `learn.html`: the teaching guide — IV, smile/skew/term structure, how to
  read a surface, SVI & arbitrage, risk-neutral density, every Greek (formula
  via KaTeX, intuition, trader's rule of thumb, an interactive chart driven by
  `greeks.js`), theta–gamma trade-off (Θ ≈ −½ΓS²σ²), vega/vanna/volga and
  skew risk, charm & weekend decay, VRP, perps vs options (funding vs
  forward), the xyz weekend gap, coin-margined (inverse) delta, glossary.
* `assets/greeks.js`: the JS twin of `core/black.py` (same names, same units),
  usable both in the browser (global `Greeks`) and in node (`module.exports`)
  so tests can cross-check it against Python.
* Mobile-friendly; dark theme; colors per the dataviz skill; every chart has
  axis titles with units; hover shows exact values; as-of timestamps visible.
* Robust to missing fields (`null`) and to `status != "ok"` assets.

### Frontend and JS twin — as built (additive)
* **greeks.js ↔ black.py parity** (`tests/test_js_parity.py`, runs node): price
  and every `GREEK_KEYS` entry agree to 1e-6 relative on a grid of b = 0, b = r,
  b = r − q, calls/puts, 2 days–2.5 years; IVs to 1e-8. To get there greeks.js
  now uses Cody's erfc for N(x) (full relative precision in the tail), the same
  IV algorithm as black.py (ITM → OTM by parity, Brent on log price, Newton
  polish), elasticity = NaN when price ≤ 1e-12·max(S, K), and
  `strikeFromDelta(delta, F, T, sigma, cp, df)` takes the FORWARD
  (undiscounted) delta exactly like `strike_from_delta`: `df` is ignored and a
  positive put delta is read as its magnitude. Degenerate inputs (T ≤ 0 or
  σ ≤ 0) still differ by design: greeks.js returns 0 for the higher-order
  Greeks, black.py returns nan; price/delta/dual_delta/prob_itm agree.
* **3-D surface, moneyness view**: a parametric "fan". Row i spans
  k ∈ ±2.5·σ_ATM,i·√T_i (∩ `k_valid`, which is ≥ ±3 sd for every slice), evaluated
  on that slice's SVI. Rows widen smoothly with maturity: no extrapolated wings,
  no fins between rows with different quoted ranges. Unticking the window shows
  the pipeline's common-k `surface.moneyness` grid (null outside `k_valid`).
  The delta view uses `surface.delta` as is. Both show an ATM term-structure line.
  ⚠ Corrected in review: "no extrapolated wings" was wrong. `k_valid` is a
  data-supported range (quoted range ± 1 local sd, at least ± 3 sd), not the
  quoted range. In the 2026-12-13 build 108 of 198 fan rows reached past the
  lowest or highest quoted strike (97 on the call side, 58 on the put side),
  and 42 of 198 delta rows past the quoted deltas. Now:
  * **Delta is the default view.** Its camera sits higher (eye z ≈ 1.3) so a
    front event ridge does not hide the back rows. On phones the x title is
    dropped and the colorbar title sits beside the bar.
  * In moneyness a range control offers ±2.5 sd (default), "Quoted strikes"
    (each row clipped to its min/max quoted k) and "Data range" (the common
    grid).
  * Both views draw two dashed lines through every row's lowest and highest
    quoted strike (call-equivalent delta in the delta view). The subtitle and
    the guide now say that outside them the surface is SVI extrapolation.
* **Lazy drawing** (review): asset-page charts are queued per section by an
  IntersectionObserver (rootMargin 900 px) and drawn one per task
  (`setTimeout` 0 after a paint), so the header and desk note paint first.
  A deep link (`#/asset/ID/section`) stays aligned while the charts above it
  draw, until the user scrolls or for up to 4 s. Measured on MU: longest
  main-thread task 1058 → 307 ms (native CPU) and 2654 → 858 ms (4×
  throttle). What remains is mostly the Plotly bundle parse and the first
  WebGL init.
* **Board** (review): the "Front move" column became "Move 7d" (manifest
  `move7_pct`). Funding cells show the rate over its gap to
  `funding_baseline_ann` ("baseline" within 0.005 pts, "+X over", "X under").
  Sortable headers are `<button>`s inside `th[aria-sort]` and keep focus
  after a re-sort. The page head shows "built N ago" (also on phones). A
  banner appears when `manifest.generated_at` is more than `STALE_HOURS` = 3
  hours old.
* **Asset head** (review): the front move uses the first expiry ≥ 2 days out
  (the desk-note rule; `frontExpiry`). It is labelled "by Wed 16 Dec (2.6d)",
  plus "from the close" when the venue quotes are more than 2 h older than the
  build. A "Move 7d" KPI was added. The Funding KPI reads against the baseline.
* **Smile stats**: published ATM, "SVI ATM", "Market ATM ± half-spread" and
  "Pillars from" (`pillar_source`: quotes | SVI | mixed per ATM/25Δ/10Δ).
  The "?" texts for ATM/RR/BF say the values are read off the quotes where
  quotes bracket the pillar and come from SVI elsewhere. The funding "?"
  states the fixed baselines.
* **Density** has an HL / venue price-axis toggle (venue: x = `density.K`,
  levels ÷ `ratio`).
* **Colour code** site-wide: implied = series 1 (blue), realized = series 2
  (orange); the price path is neutral ink.
* **Greeks explorer**: T = (`expiry_ts` − `generated_at`)/365 d (fallback
  `T − (generated_at − as_of)`), i.e. from the build time, when S (the HL mid)
  was taken, as `greeks_atm` does. Expiries already past at build time are
  not offered. σ is the smile vol at K, held fixed as days pass (sticky
  strike), and the inputs line says so.
* `--text-tertiary` is #8a939e (dark) / #646b73 (light), ≥ 4.6:1 on bg and
  surface-1/2/3. `--text-secondary` was raised to keep the hierarchy.
* Pure helpers are exposed as `window.VSApp` for
  `tests/js/test_app_helpers.mjs` (run by CI and by `tests/test_js_app.py`).

## §10 CI / deploy

`.github/workflows/refresh.yml`: on push to main, hourly cron (minute 23),
and manual dispatch → setup-python → `pip install -r requirements.txt` →
`python -m pytest -q` → `python -m volsurf.build --out docs/data
--fallback-url https://<user>.github.io/vol_surface/data/ --history-url ...`
→ upload `docs/` → `actions/deploy-pages`. No secrets, no env reads in our
code. `--fallback-url`: when an asset's live fetch fails, reuse the deployed
copy (status "stale"). Locally, the fallback is the existing `docs/data` file.

As built: the deployed base URL is `actions/configure-pages`' `base_url` output
(handles custom domains). ⚠ (review) If that output is empty, the run fails
with an error. The former `|| format('https://{0}.github.io/{1}', ...)` guess
is gone: it was wrong for custom domains and for `<owner>.github.io`
repositories, and its 404 would have wiped the history. After the build,
`python scripts/check_build.py docs/data` gates the deploy. It fails if ZERO
assets are `ok`, if an ok/stale asset has no data file, or if the data are mock
(`build.version` contains "mock"). One failed asset does not block a deploy.
⚠ (review) It also fails if `history.json` is not an object of per-asset
lists, and on any privacy hit: the KEY + PERSONAL patterns of
`tests/test_no_secrets.py` (kept identical by a test) are run over every file
in the data folder and reported as `file:line` only; a manifest message that
matches is withheld from the (public) CI log. `tests/test_check_build.py` also
applies those patterns to `tests/fixtures/`, which the repo guard skips.
CI also runs `node tests/js/test_greeks.mjs`. `scripts/mock_data.py` refuses
to overwrite a folder holding a real build unless `--force` is given.

⚠ As built (review), the workflow is three jobs with `permissions: {}` at the
top:
* **build** (`if: github.event.schedule != '47 4 1 * *'`;
  `contents: read`, `pages: read`). Steps: checkout with
  `persist-credentials: false`; `git ls-files --error-unmatch
  tests/test_no_secrets.py` (the guard must be tracked); `pip install --no-deps
  -r requirements.txt` + `pip check` (every package pinned exactly, transitive
  ones included); pytest; `node tests/js/test_greeks.mjs` and
  `test_app_helpers.mjs`; configure-pages; fail if `base_url` is empty; build
  (exit 2 on an unreadable deployed history, which stops the job); check_build;
  upload-pages-artifact.
* **deploy** (`needs: build`; `pages: write`, `id-token: write`, environment
  github-pages). It runs only `actions/deploy-pages`, so third-party packages
  never run with a write token.
* **keepalive** (cron `47 4 1 * *`, `actions: write` only). GitHub disables
  scheduled workflows in a public repo after 60 days without repository
  activity, and these runs commit nothing. This job calls
  `actions.enableWorkflow` for `refresh.yml` via `actions/github-script`. The
  site's "Old data" banner (§9) is the visible backstop.
Hash-pinned requirements (`--require-hashes`) are a possible next step. They
were not generated here (no PyPI access from the fixing session).

## §11 Tests

`pytest -q` must pass offline (fixtures), except tests marked `@pytest.mark.live`
(skipped unless `--live` is passed via a conftest option — never via env vars).
`tests/test_no_secrets.py` scans every tracked text file for env reads, key
material (hex ≥ 40 chars outside known-safe contexts, PEM headers, `sk-`/`ghp_`
style tokens) and personal identifiers.

⚠ As built (review), `tests/test_no_secrets.py`:
* **File list**: `git ls-files -co --exclude-standard -z` (tracked plus
  untracked-not-ignored), or a directory walk outside git. It scans every
  file that decodes as UTF-8, up to 8 MB, fixtures included. The literals it
  hunts for are assembled from fragments, so the guard passes its own scan.
* **Env access**: the environment mapping, its getter and setters, in any
  import, alias, attribute, subscript, getattr, module-dict or vars() form;
  the path and user lookups that read the environment behind the scenes; the
  default urllib opener and HTTP libraries that honour proxy variables;
  loaders of dot-env files and literal paths to them; the Node, Deno and Vite
  equivalents;
  plus a Python AST pass. For `.yml/.yaml/.sh/.bash` files it also flags shell
  variable expansion, the print-environment command, secrets/env contexts and
  `env:` blocks. (The names themselves are not written here: the guard scans
  this file too.)
* **Keys**: PEM and PGP private-key blocks; the usual API-token prefixes
  (OpenAI/Stripe-style, GitHub classic and fine-grained, Slack, AWS access
  keys, Google API keys), JWTs and Telegram bot tokens; long hex (≥ 40, with
  or without 0x) and base58 (≥ 64) strings; quoted secret/token/key/password
  assignments; wallet recovery word lists (12–24 words).
* **Personal**: e-mail addresses (no-reply and example domains allowed);
  home-directory paths on Linux, macOS and Windows, the root home, the
  session temp and scratchpad folders; IPv4 addresses other than loopback and
  0.0.0.0; GitHub user URLs (not GitHub's own paths), user Pages hosts, raw
  user-content URLs and Telegram handles. (Again described, not spelled out:
  this file is scanned.)
  `scripts/check_build.py` `PRIVACY_PATTERNS` equal KEY + PERSONAL (tested).
* **.gitignore**: in a throwaway `git init` repo, `git check-ignore` must not
  ignore the guard or the sources, and must ignore `.env*`, keys, `.claude/`,
  editor folders and `docs/data/*` (`.gitkeep` excepted).

Also added in review: `tests/test_pillars_wiring.py` (ATM band in the fit and
the repair, published pillars = headline, cm30 from headline, early-close
trading time, `constant_move`, manifest/history `move7`), `tests/test_mock_data.py`
(the mock straddle is call + put; the mock carries the new board keys),
`tests/js/test_app_helpers.mjs` and its pytest wrapper `tests/test_js_app.py`.
