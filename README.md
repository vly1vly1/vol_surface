# vol_surface: what the options market is pricing, for names you trade on Hyperliquid

Hyperliquid lists perpetual futures on BTC, ETH, HYPE and SOL, and through the
`xyz:` builder dex on gold, silver, crude, the S&P 500, the Nasdaq-100 and US
stocks such as Micron, SanDisk, NVIDIA, Tesla, Coinbase and Strategy. It lists
**no options**. Each of those exposures does have a deep listed-options market
somewhere else, though: Deribit for crypto, and CBOE for US stocks and ETF
proxies (GLD for gold, SLV for silver, USO for crude, SPY and QQQ for the indices).

This project reads those option chains from public endpoints and builds, for
each name, what a volatility desk would look at: the **implied-volatility
surface**, smile and skew, term structure and event kinks, the **risk-neutral
distribution** with probabilities, **realized vs implied** vol, and **all the
Greeks**. Every strike is mapped into Hyperliquid price terms. It publishes the
result as a static dashboard plus an interactive teaching guide on GitHub Pages,
and refreshes it hourly with a scheduled GitHub Action.

**Live site:** this repository's GitHub Pages site — `https://<owner>.github.io/vol_surface/` (linked in the repo's *About* box); the teaching guide is `learn.html` on the same site. Rebuilt hourly by GitHub Actions.

Educational tool, not investment advice. Probabilities are risk-neutral (they
include risk premia) and are not forecasts.

---

## What it teaches

The guide (`learn.html`) and the dashboard are built to be read together. Every
"?" on the dashboard opens a definition and links to the matching section of the
guide. The guide covers:

* **Implied volatility as a price**: why traders quote options in vol, the
  √365 daily-move rule, and the straddle ≈ 0.8·F·σ·√T rule.
* **Realized volatility**: close-to-close, Parkinson, Garman–Klass,
  Rogers–Satchell and Yang–Zhang estimators, and the vol cone.
* **Variance risk premium**: implied minus realized, and why it is usually positive.
* **Smile, skew and term structure**: 25Δ risk reversals and butterflies,
  forward vol, and how a single earnings date shows up as a forward-vol spike.
* **SVI and static arbitrage**: Gatheral's g(k) butterfly condition, call
  spreads, calendar spreads.
* **The risk-neutral density** (Breeden–Litzenberger) and how to read
  "P(below) = 14%".
* **Every Greek**: delta, gamma, vega, theta, rho, vanna, volga, charm, veta,
  speed, zomma, color, ultima, dual delta/gamma, elasticity and P(ITM). Each has
  its formula, intuition, a trader's rule of thumb and a live chart.
* **The trade-offs**: theta vs gamma (Θ ≈ −½ΓS²σ²), gamma scalping, the skew
  risk in vanna and volga, and charm over a weekend.
* **Perps vs options**: funding vs the options-implied forward, the 24/7
  Hyperliquid price vs frozen listed quotes (the weekend gap), and
  coin-margined (inverse) delta.

## A quick tour of the dashboard

* **Board** (`index.html#/`): one row per asset, grouped by class and sortable.
  Columns: ATM 30-day implied vol, 25Δ risk reversal, 25Δ butterfly, the
  variance risk premium, 30-day realized vol, the move priced over a constant
  7 days ("Move 7d", comparable across assets whatever their expiry calendar),
  the Hyperliquid price and 24h change, annualized funding with its gap to the
  venue's fixed baseline, the number of expiries and the data age. Headers sort
  by click or keyboard (each label is a button). The page head shows how old
  the build is, and a banner appears when the data are more than 3 hours old
  (the hourly schedule has stopped). Two summary charts sit above the table:
  implied (blue dot) vs realized (orange ring) and the 30-day skew of every
  name side by side. The same colour code (implied blue, realized orange) is
  used on the asset pages.
* **Asset page** (`#/asset/<ID>`, e.g. `#/asset/MU`):
  * **Header**: Hyperliquid price, venue, options as-of time, the frame ratio,
    funding (and its baseline), KPIs (including the front move, to the first
    expiry at least 2 days out, the same rule as the desk note, and the
    constant 7-day move), caveats and warnings. For US names off-hours, a box shows how
    far the 24/7 perp has moved since the listed options froze, as a z-score
    against front implied vol.
  * **Desk note**: plain-English sentences generated from the numbers (expected
    move, skew, term structure and events, VRP, funding, weekend move).
  * **Surface**: a 3-D SVI surface. It opens in delta: a regular grid from the
    5Δ put (left) to the 5Δ call (right) for every expiry. In moneyness K/F each
    expiry spans ±2.5 standard deviations around its forward. That window is not
    the quoted range: about half the rows reach past the lowest or highest
    quoted strike, where the SVI curve is extrapolated. Dashed lines mark every
    expiry's quoted edges in both views. "Quoted strikes" clips each row to them
    and "Data range" shows the pipeline's common grid. An orange ATM
    term-structure line and an optional quote overlay are included.
  * **Smile**: per-expiry bid-to-ask IV bars with mids, the SVI fit, the venue's
    own IV and the Bybit cross-check for HYPE. The x-axis can be the Hyperliquid
    strike, the venue strike, ln(K/F) or delta. Forward, DF, rate, the published
    ATM next to the SVI ATM and the market ATM (± half its bid/ask), where each
    pillar came from (quotes or SVI), RR/BF, skew slope, straddle, implied move,
    fit RMSE and arbitrage flags are listed below.
  * **Term structure**: ATM and forward vol (with detected event windows), RR25
    and BF25, the implied move to every expiry, and options-implied carry vs
    Hyperliquid funding.
  * **Density**: the risk-neutral density in Hyperliquid price terms (or, with
    a toggle, on the venue's own price axis) against a lognormal with the same
    ATM vol, and a probability table (finish below or
    above ±5…30% levels, plus an approximate touch probability).
  * **Realized**: rolling 30-day realized vs today's implied, the vol cone,
    five estimators and the price path.
  * **Greeks explorer**: pick any expiry and listed strike. T runs from the
    build time (when the Hyperliquid price was taken), not from the last venue
    close, and σ is the smile vol at the strike, held fixed as days pass. It
    shows every Greek
    in trader units (vega per vol point, theta per day), cash Greeks, the
    theta–gamma breakeven, and Greek-vs-spot curves at three horizons. A strategy
    builder covers the long call, put, straddle, 25Δ strangle, 25Δ risk reversal,
    butterfly and calendar: payoff, a spot × vol P&L heatmap and position
    Greeks, with spot, vol and days-forward sliders.
  * **History**: sparklines of the headline numbers, one point per hourly build.
* Charts draw lazily, one per task, as their section nears the viewport, so the
  header and desk note appear at once.
* Every chart has axis units and hover values, and a "show as a table" view where
  it matters. Dark and light themes; works on phones.

## How to read today's board like a vol trader

A worked reading of a build from 13 Dec 2026, a Sunday, with US options frozen
at Friday's close (the numbers change every hour; the method does not):

1. **Level: is vol high or low?** Compare ATM 30d across names, and against
   the name's own vol cone. S&P 500 at 19% and gold at 26% are calm; Strategy
   (99%) and SanDisk (101%) are priced like crypto. BTC at 61% sits below ETH (66%),
   SOL (77%) and HYPE (87%), the usual crypto pecking order.
2. **Implied vs realized (VRP).** Normally implied > realized, because sellers
   of insurance want paying. On this build VRP is negative almost everywhere: BTC
   implied 61% vs 89% realized, NVDA 59% vs 116%. The last 30 days were violent
   and options price calmer days ahead. A negative VRP says the market expects
   mean reversion. For `xyz:` stock perps, part of the gap is quiet weekend days
   diluting calendar-day realized vol.
3. **Skew (25Δ RR).** Negative means puts trade over calls: the market pays for
   downside protection. BTC (about −14) and MSTR (−14.5) show strong put skew; the
   equity indices sit at a typical −7 to −8. Crude (−0.1) and SOL (−0.2) are
   nearly symmetric.
4. **Wings (25Δ BF).** How much both tails cost over ATM. SOL (+4.4) and HYPE
   (+2.9) price fat tails both ways; MU (+0.2) and SNDK (−0.3) are nearly flat.
5. **Term structure and events.** Look for a forward-vol spike. Micron's ATM
   vol jumps from 76% (Wed 16 Dec) to 104% (Fri 18 Dec): forward vol 153% between
   the two, which isolates an earnings-sized move of about ±9.7% (1 sd).
6. **Expected move.** The straddle divided by the discounted forward is the
   market's expected absolute move to expiry. A 1-sd move is about 1.25× larger.
   Compare names on the board's Move 7d column: a front expiry 16 hours away
   (crypto, Monday 08:00 UTC) and one 7 days away are not comparable.
7. **Funding vs carry.** Hyperliquid funding has a built-in floor (about +11%/yr
   on the main dex, about +5.5%/yr on `xyz:` perps). Funding well above it means
   longs are paying up; below it, or negative, shorts are. The board shows the
   gap ("baseline", "+X over", "X under"). It moves hour to hour:
   on one build that day Strategy paid +80% and Coinbase +48%, and an hour later
   both were back at the floor while SanDisk sat at −25%. Compare it with the
   options-implied carry, a few percent, on the Term structure tab.
8. **The weekend gap.** Over a weekend, CBOE quotes are frozen at Friday's close
   while the perp keeps trading. On this build crude's perp is about 5.5% below
   where USO's options last traded (z ≈ −2). The options will reprice to that at the open.

## Run it locally

Requirements: Python 3.12 or newer (CI uses 3.12) and, for the JS tests,
Node.js. No API keys and no accounts.

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt          # numpy, scipy, pytest

# build live data from public endpoints into docs/data/ (about a minute)
.venv/bin/python -m volsurf.build --out docs/data
.venv/bin/python -m volsurf.build --out docs/data --only BTC,MU   # a subset

# serve the static site and open http://localhost:8000
.venv/bin/python -m http.server 8000 --directory docs
```

Tests:

```bash
.venv/bin/python -m pytest -q          # offline, uses trimmed real snapshots in tests/fixtures
.venv/bin/python -m pytest -q --live   # also the tests that hit the public APIs
node tests/js/test_greeks.mjs          # greeks.js vs finite differences, parity, IV round trip
node tests/js/test_app_helpers.mjs     # app.js helpers: implied move, front rule, funding baseline, Greeks T, surface edges
.venv/bin/python scripts/check_build.py docs/data   # is this data folder publishable?
```

`tests/test_js_parity.py` runs node to check that the browser's `greeks.js`
agrees with the Python `volsurf.core.black` on price and every Greek to 1e-6
relative. Without node it is skipped.

For UI work without network access, `scripts/mock_data.py --out <folder>`
writes realistic synthetic data. It refuses to overwrite a real build, and the
UI shows a "Simulated" banner for mock data.

## Data sources

All public, unauthenticated, read-only endpoints (details in `DESIGN.md` §3):

| Source | Used for |
|---|---|
| Hyperliquid `POST api.hyperliquid.xyz/info` | perp mid, mark, oracle, funding, OI, volume (`metaAndAssetCtxs`, main and `xyz` dex); daily, hourly and 1-minute candles |
| Deribit `public/get_book_summary_by_currency` | BTC and ETH (inverse, coin-margined) and HYPE and SOL (USDC-linear) option chains, per-expiry forwards, mark IVs |
| CBOE delayed quotes CDN | US equity and ETF option chains: MU, SNDK, NVDA, TSLA, COIN, MSTR, GLD, SLV, USO, SPY, QQQ |
| Bybit `v5/market/tickers` | HYPE options as an independent cross-check overlay |

## Conventions (how the numbers are made)

* **Two frames.** Options are priced in the venue's own frame (GLD dollars,
  SPY dollars, Deribit BTC). The Hyperliquid frame is the perp you trade.
  `ratio = HL price at the venue's as-of instant ÷ venue spot at that instant`,
  read from the Hyperliquid candle containing the as-of time. Every strike gets
  `K_HL = K × ratio`. Implied vol is scale-invariant: an ETF is a constant
  multiple of what it holds, so its log-returns, and hence its vol, are the
  same. Only strikes and prices need mapping. For GOLD the smile's x-axis shows
  gold prices, not GLD prices.
* **Forwards.** Deribit publishes a forward (`underlying_price`) per expiry,
  and rates are zero by venue convention. For CBOE the forward comes from
  put-call parity, `C − P = DF·(F − K)`, solved over the strikes nearest the
  money at a fixed 4% rate. A free regression of the rate is biased on American
  chains, where early exercise of ITM puts pushed it to implausible values, so
  that rate is kept only as a diagnostic.
* **Implied vol.** Black-76 on the forward, OTM quotes only (puts below the
  forward, calls above), two-sided and spread-filtered. Bid, mid and ask IVs are
  each solved with Brent on the log of the OTM-equivalent price, then a Newton
  polish. Inverse Deribit premiums are converted to USD at the per-expiry forward.
* **SVI per expiry.** Raw SVI, `w(k) = a + b(ρ(k−m) + √((k−m)² + σ²))` with
  `w = σ_imp²·T` and `k = ln(K/F)`. It is fitted with the Zeller–Mrazek
  quasi-explicit method plus SLSQP, weighted by 1/(bid-ask spread in vol), with
  a robust outlier pass. Each slice is checked for butterfly arbitrage
  (Gatheral's g(k) ≥ 0) and call-spread arbitrage (0 ≤ cdf ≤ 1) over its
  data-supported range. A failing slice is refitted under no-arbitrage
  constraints at a typical cost of about 0.02 vol points. Calendar arbitrage
  (total variance falling with maturity) is flagged.
* **Time.** T is ACT/365 calendar time, matching a 24/7 perp. Deribit expiries
  settle at 08:00 UTC. US options settle at 16:00 New York time, or 13:00 on
  NYSE early-close days (the day after Thanksgiving, Christmas Eve, and so on);
  trading-session time counts such a day as 3.5 of 6.5 hours. US option T is
  measured from the chain's as-of time, which over a weekend is Friday's close.
  The ATM Greeks and the Greeks explorer measure T from the build time instead,
  since they pair it with the live Hyperliquid price.
  Forward vol and carry use calendar time. Event detection for US names uses
  trading-session time, so a weekend in a window does not dilute a real event.
* **Headline metrics.** ATM, the 25Δ and the 10Δ vols are read off the quotes
  where quotes bracket the pillar, and from SVI elsewhere: each fitted pillar is
  kept unless it falls outside the model-free value ± a tolerance (the larger
  of two standard errors and 0.02 vol points, capped at half the quoted
  bid/ask); then it is pulled to the edge of that band around the quotes. Raw SVI is a five-parameter curve: on tight,
  dense chains (SPY, QQQ, NVDA, BTC) it sits a few tenths of a vol point under
  the quoted ATM and roughly doubles the 25Δ butterfly. The fit itself is held
  inside the quoted ATM bid/ask where there is one. Each expiry also publishes
  `atm_iv_svi`, `atm_iv_mkt`, `atm_half_spread` and `pillar_source`. RR25 =
  σ(25Δ call) − σ(25Δ put) and BF25 = ½(σ25c + σ25p) − σATM, on forward
  (undiscounted) deltas. "30d" values interpolate those per-expiry pillars in
  total variance to 30 days (flat vol beyond the listed expiries). Straddle =
  2·DF·F·(2N(σ√T/2) − 1) and implied move = straddle / (DF·F) =
  2·(2N(σ√T/2) − 1) ≈ 0.8·σ√T. Move 7d applies the same formula to the ATM
  term structure interpolated in total variance to T = 7/365.
* **Density and probabilities.** The exact SVI Breeden–Litzenberger cdf on each
  slice's data-supported range. Mass beyond it is reported as tails.
  Probabilities are read off that cdf at levels around the Hyperliquid price.
* **Realized vol.** From Hyperliquid daily candles (calendar days, √365) so it is
  comparable with ACT/365 implied vol. Close-to-close is the zero-mean
  √(365/n · Σ r²), the variance-swap convention, not the demeaned n−1 standard
  deviation. Five estimators plus hourly
  close-to-close. Stock perps are split-adjusted (SanDisk's 10:1 split
  otherwise reads as 791% vol).
* **Greeks.** Generalized Black–Scholes–Merton with cost of carry b (b = 0 for
  crypto on the forward; b = ln(F/S)/T, i.e. r − q as priced, for US names).
  Units as in `DESIGN.md` §4: vega per 1.00 vol (÷100 per vol point), theta per
  year (÷365 per day), rho per 1.00 rate with b moving with r. The dashboard
  displays trader units. `docs/assets/greeks.js` is the JS twin of
  `volsurf/core/black.py`, and tests keep the two equal.

## Caveats (read these before trusting a number)

* **American options.** US equity and ETF options are American. Only OTM quotes
  are used, where the early-exercise premium is small, and they are priced as
  European Black-76 on the parity forward. Deep ITM or high-dividend cases
  would need a proper American model.
* **ETF proxies.** GLD, SLV, SPY and QQQ track gold, silver, the S&P 500 and
  the Nasdaq-100 up to fees and dividends, so the ratio is stable and vol carries
  over. **USO rolls crude futures** and is not a constant multiple of front-month
  WTI. The ratio drifts, and the CL vol is an approximation. `xyz:XYZ100` is
  mapped to QQQ.
* **Delayed CBOE data.** Quotes are 15-minute delayed and freeze at the US
  close. A ticker's CDN file can lag its peers by a session; USO did on
  13 Dec 2026, and the page warns when it happens.
* **Weekends and off-hours.** Hyperliquid trades 24/7 and listed options do
  not. Off-hours the surface describes the last close; the weekend box measures
  how far the perp has moved since. Calendar-time vol overstates weekend
  variance, so a weekend z-score understates how unusual a move is.
* **Inverse options.** Deribit BTC/ETH options are coin-margined. Premiums are
  converted to USD at the forward. The hedge in coin is the premium-adjusted
  delta, explained in the guide.
* **Thin markets.** HYPE and SOL list about 6 usable expiries. COIN and MSTR
  expiries can have only a handful of wide quotes; wide bid-ask bars on the
  smile mean the fit is loosely pinned.
* **SVI is a 5-parameter curve.** On very tight index chains (SPY) it cannot
  sit inside every 0.2-vol-point spread; a fit RMSE of 0.3–0.4 vol points is
  normal there.
* **Risk-neutral is not real-world.** Densities and probabilities include risk
  premia; downside tails are fatter than real-world odds.

## Security and privacy stance

* **Public endpoints only, no keys.** The project needs no API keys, tokens,
  wallets or accounts, and never signs or sends orders. CI uses no secrets;
  GitHub's own Pages actions handle their deployment token.
* **No environment-variable reads anywhere**: not in Python, not in JS, not in
  CI scripts. The HTTP client builds its opener with an explicit empty proxy map
  so even urllib's proxy lookup does not consult the environment. Configuration
  lives in `volsurf/config.py`, and live tests are enabled with a `--live` CLI
  flag.
* **No personal data.** Requests use generic, anonymous User-Agent strings. No
  names, e-mails, handles, wallet addresses or local paths appear in code,
  output or the site.
* **Enforced by tests.** `tests/test_no_secrets.py` takes its file list from
  `git ls-files -co --exclude-standard` (or a directory walk outside git) and
  scans every UTF-8 file, test fixtures included. It looks for:
  * environment access in any spelling, including aliased imports, `getattr`,
    `__dict__` and `vars()` forms, Node's `process` module, plus a Python AST
    pass;
  * shell environment use in CI and shell scripts;
  * key material: PEM/PGP blocks, `sk-`/`ghp_`/`github_pat_`/Slack/AWS/Google
    tokens, JWTs, long hex or base58 strings, `key = value` secrets and seed
    phrases;
  * personal identifiers: e-mail addresses, home-directory and temp paths, IP
    addresses, and GitHub, `github.io` or Telegram handles.

  It also checks, in a throwaway repository, that `.gitignore` never hides the
  guard or the sources and does hide local state (`.env*`, keys, `.claude/`,
  editor folders, `docs/data/`). CI fails first if the guard is not tracked,
  then runs the full suite before every deploy. `scripts/check_build.py` runs
  the same key and personal-data patterns over the generated `docs/data` files.
* **Least privilege in CI.** The build job (third-party packages, network
  data) can only read the repository and the Pages settings, and its checkout
  keeps no credentials. Only the deploy job may write Pages and request the
  deployment token. Python dependencies, transitive ones included, are pinned
  exactly in `requirements.txt` and installed with `--no-deps` plus `pip check`.
* **Generated data is not committed.** `docs/data/*` is gitignored and rebuilt
  by CI.

## Project layout

```
volsurf/                    Python package (stdlib + numpy + scipy)
  config.py                 the universe (asset ↔ HL perp ↔ options venue) and every tunable
  types.py                  normalized records: OptionQuote, OptionChain, PerpSnapshot, Candle
  http.py                   tiny stdlib HTTP client (retries, generic UA, no env)
  core/black.py             generalized BSM: price, IV, all Greeks, delta conventions
  core/svi.py               raw SVI fit, arbitrage checks, density
  core/forward.py           put-call-parity forward and discount factor
  core/interp.py            total-variance interpolation, delta <-> strike
  sources/                  hyperliquid, deribit, cboe, bybit adapters (pure parsers + fetchers)
  surface.py                per-expiry pipeline: quotes -> IVs -> SVI -> repair -> metrics -> density
  analytics.py              term structure, events, cm30, probabilities, weekend gap, ATM Greeks
  realized.py               realized-vol estimators, vol cone, split adjustment
  narrative.py              the desk note
  build.py                  orchestration + CLI: python -m volsurf.build
docs/                       the GitHub Pages site (static, no build step)
  index.html, learn.html    dashboard and teaching guide
  assets/                   app.js, learn.js, common.js, greeks.js (JS twin of black.py), style.css
  data/                     generated JSON (gitignored): manifest.json, <ID>.json, history.json
scripts/
  check_build.py            CI gate: zero ok assets, mock data, a malformed history.json or a privacy hit -> no deploy
  mock_data.py              synthetic data for offline UI work
tests/                      pytest (offline fixtures), JS tests, JS<->Python parity, no-secrets scan
.github/workflows/refresh.yml   hourly build + Pages deploy
DESIGN.md                   the contract between modules: interfaces, units, JSON schema
```

## Deploying to GitHub Pages

1. Push the repository to GitHub with `main` as the default branch.
2. In Settings → Pages, set **Source: GitHub Actions**.
3. The workflow `.github/workflows/refresh.yml` runs on every push to `main`,
   hourly at minute 23 and on manual dispatch. The build job runs the tests,
   builds live data and checks the build, then uploads `docs/`; a separate
   deploy job publishes it. `scripts/check_build.py` requires at least one `ok`
   asset and a data file for every ok/stale one, refuses mock data, checks the
   shape of `history.json`, and runs a privacy scan (key material and personal
   data) over every generated file.
4. Each run seeds `history.json` from the deployed site and reuses the deployed
   copy of any asset whose live fetch fails (marked "stale"). History therefore
   accumulates across deploys without committing data. The deployed site's URL
   comes from `actions/configure-pages`; if it returns none, the run fails
   rather than guessing one. A 404 for the deployed history (the first deploy)
   starts a fresh history. Any other failure to read it (network, timeout, 5xx,
   not JSON) makes the build exit 2, so the deploy is skipped and the deployed
   history is kept.
5. GitHub disables scheduled workflows in a public repository after 60 days
   without repository activity, and these runs commit nothing. A monthly
   keepalive job in the same workflow re-enables it through the REST API (its
   only permission is `actions: write`). If the schedule stops anyway, re-enable
   it in the Actions tab. Until then the site shows an "Old data" banner.
