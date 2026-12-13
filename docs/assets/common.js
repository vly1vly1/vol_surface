/*
 * common.js — shared helpers for the dashboard (app.js) and the guide (learn.js).
 * Global: window.VS. Vanilla ES2020, no dependencies besides Plotly at call time.
 */
(function () {
  'use strict';

  /* ------------------------------------------------------------------ theme */
  // Sequential blue ramp (dataviz reference palette, steps 100..700).
  const BLUE = ['#cce3fd', '#b6d5f8', '#9dc8f7', '#84b9f3', '#6aabf1', '#519ced', '#338ced',
                '#257de0', '#2370cd', '#1b64be', '#1757ac', '#0f4a96', '#0e3d7e'];

  function cssVar(name) {
    return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  }

  function isDark() {
    return document.documentElement.getAttribute('data-theme') !== 'light';
  }

  /** Current chart tokens, read from CSS custom properties (so light/dark swap in one place). */
  function theme() {
    const dark = isDark();
    const s = [];
    for (let i = 1; i <= 8; i++) s.push(cssVar('--series-' + i));
    return {
      dark,
      surface: cssVar('--surface-1'),
      surface2: cssVar('--surface-2'),
      page: cssVar('--bg'),
      text1: cssVar('--text-primary'),
      text2: cssVar('--text-secondary'),
      grid: cssVar('--grid'),
      axis: cssVar('--axis'),
      border: cssVar('--border-strong'),
      muted: cssVar('--muted-mark'),
      s,
      good: cssVar('--status-good'),
      warn: cssVar('--status-warning'),
      crit: cssVar('--status-critical'),
      divNeg: cssVar('--div-neg'),
      divMid: cssVar('--div-mid'),
      divPos: cssVar('--div-pos'),
      // Sequential: lightest step = "near zero" recedes toward the surface (flips in dark mode).
      seqScale: (dark ? BLUE.slice().reverse() : BLUE).map((c, i, a) => [i / (a.length - 1), c]),
      divScale: [[0, cssVar('--div-neg')], [0.5, cssVar('--div-mid')], [1, cssVar('--div-pos')]],
    };
  }

  function wash(hex, alpha) {
    const h = hex.replace('#', '');
    const n = parseInt(h.length === 3 ? h.split('').map((c) => c + c).join('') : h, 16);
    return `rgba(${(n >> 16) & 255},${(n >> 8) & 255},${n & 255},${alpha})`;
  }

  function isObj(x) { return x && typeof x === 'object' && !Array.isArray(x); }

  function merge(a, b) {
    const out = Object.assign({}, a);
    for (const k of Object.keys(b || {})) {
      out[k] = isObj(a[k]) && isObj(b[k]) ? merge(a[k], b[k]) : b[k];
    }
    return out;
  }

  const FONT = 'system-ui, -apple-system, "Segoe UI", Roboto, sans-serif';

  function axis(t, extra) {
    return merge({
      gridcolor: t.grid, linecolor: t.axis, zerolinecolor: t.axis, tickcolor: t.axis,
      showline: true, ticks: 'outside', ticklen: 4, automargin: true,
      tickfont: { color: t.text2, size: 11 }, title: { font: { color: t.text2, size: 12 }, standoff: 8 },
      spikecolor: t.text2, spikethickness: 1, spikedash: 'solid', spikemode: 'across',
    }, extra || {});
  }

  /** Plotly layout with the house style; deep-merges `extra`. */
  function layout(extra) {
    const t = theme();
    return merge({
      paper_bgcolor: t.surface, plot_bgcolor: t.surface,
      font: { family: FONT, color: t.text2, size: 12 },
      margin: { l: 56, r: 18, t: 14, b: 46 },
      xaxis: axis(t), yaxis: axis(t),
      hoverlabel: { bgcolor: t.surface2, bordercolor: t.border, font: { family: FONT, color: t.text1, size: 12 }, align: 'left' },
      legend: { orientation: 'h', x: 0, xanchor: 'left', y: 1.0, yanchor: 'bottom', font: { color: t.text2, size: 11 }, bgcolor: 'rgba(0,0,0,0)' },
      hovermode: 'x unified',
      showlegend: true,
      dragmode: false,
    }, extra || {});
  }

  const PLOT_CONFIG = { displayModeBar: false, responsive: true, scrollZoom: false };

  /** Plotly.react with house config; never throws (logs and shows a note instead). */
  function plot(el, traces, lay, cfg) {
    if (!el) return;
    if (typeof Plotly === 'undefined') {
      el.textContent = 'Charts need Plotly.js (CDN blocked or offline).';
      el.classList.add('chart-missing');
      return;
    }
    try {
      Plotly.react(el, traces, lay, Object.assign({}, PLOT_CONFIG, cfg || {}));
    } catch (e) {
      el.textContent = 'Chart failed to render: ' + (e && e.message ? e.message : String(e));
      el.classList.add('chart-missing');
    }
  }

  /** Reference line shape (1.5px dashed, secondary ink) + its label annotation. */
  function refLine(axisId, value, label, opts) {
    const t = theme();
    const o = Object.assign({ orient: 'v', xref: 'x', yref: 'y', pos: 1 }, opts || {});
    const shape = o.orient === 'v'
      ? { type: 'line', xref: o.xref, yref: o.yref === 'y' ? 'paper' : o.yref + ' domain', x0: value, x1: value, y0: 0, y1: 1,
          line: { color: t.text2, width: 1.5, dash: '6px,4px' }, layer: 'below' }
      : { type: 'line', xref: o.xref === 'x' ? 'paper' : o.xref + ' domain', yref: o.yref, x0: 0, x1: 1, y0: value, y1: value,
          line: { color: t.text2, width: 1.5, dash: '6px,4px' }, layer: 'below' };
    const ann = label ? (o.orient === 'v'
      ? { x: value, xref: o.xref, y: o.pos, yref: o.yref === 'y' ? 'paper' : o.yref + ' domain', text: label, showarrow: false,
          xanchor: o.above ? 'center' : (o.anchor || 'left'), yanchor: o.above ? 'bottom' : 'top', xshift: o.above ? 0 : (o.anchor === 'right' ? -4 : 4), font: { size: 11, color: t.text2 }, bgcolor: wash(t.surface, 0.85) }
      : { x: o.pos, xref: o.xref === 'x' ? 'paper' : o.xref + ' domain', y: value, yref: o.yref, text: label, showarrow: false,
          xanchor: 'right', yanchor: 'bottom', font: { size: 11, color: t.text2 }, bgcolor: wash(t.surface, 0.85) }) : null;
    return { shape, ann };
  }

  /* ----------------------------------------------------------------- format */
  const DASH = '—';
  const ok = (x) => typeof x === 'number' && Number.isFinite(x);

  function num(x, d = 2) { return ok(x) ? x.toLocaleString('en-US', { minimumFractionDigits: d, maximumFractionDigits: d }) : DASH; }

  function price(x) {
    if (!ok(x)) return DASH;
    const a = Math.abs(x);
    const d = a >= 10000 ? 0 : a >= 1000 ? 1 : a >= 100 ? 2 : a >= 1 ? 3 : a >= 0.01 ? 4 : 6;
    return x.toLocaleString('en-US', { minimumFractionDigits: Math.min(d, 2), maximumFractionDigits: d });
  }

  function usd(x) { return ok(x) ? (x < 0 ? '-$' : '$') + price(Math.abs(x)) : DASH; }

  /** decimal -> "12.3%" */
  function pct(x, d = 1) { return ok(x) ? (x * 100).toFixed(d) + '%' : DASH; }

  /** decimal -> "+12.3%" */
  function spct(x, d = 1) { return ok(x) ? (x >= 0 ? '+' : '−') + Math.abs(x * 100).toFixed(d) + '%' : DASH; }

  /** decimal vol difference -> "+1.2 vol" */
  function volpts(x, d = 1) { return ok(x) ? (x >= 0 ? '+' : '−') + Math.abs(x * 100).toFixed(d) : DASH; }

  /** compact: 1.2K, 3.4M, 5.6B */
  function compact(x) {
    if (!ok(x)) return DASH;
    const a = Math.abs(x);
    if (a >= 1e9) return (x / 1e9).toFixed(2) + 'B';
    if (a >= 1e6) return (x / 1e6).toFixed(2) + 'M';
    if (a >= 1e3) return (x / 1e3).toFixed(1) + 'K';
    return x.toFixed(a >= 100 ? 0 : 2);
  }

  /** Engineering-ish formatting for Greeks spanning many decades. */
  function sci(x, sig = 4) {
    if (!ok(x)) return DASH;
    if (x === 0) return '0';
    const a = Math.abs(x);
    if (a >= 1e-3 && a < 1e6) return x.toPrecision(sig).replace(/(\.\d*?)0+$/, '$1').replace(/\.$/, '');
    return x.toExponential(sig - 1);
  }

  function parseTime(iso) {
    if (!iso) return null;
    const t = Date.parse(iso);
    return Number.isFinite(t) ? t : null;
  }

  function age(iso, now) {
    const t = parseTime(iso);
    if (t === null) return DASH;
    const s = Math.max(0, ((now || Date.now()) - t) / 1000);
    if (s < 90) return Math.round(s) + 's';
    if (s < 5400) return Math.round(s / 60) + 'm';
    if (s < 172800) return Math.round(s / 3600) + 'h';
    return Math.round(s / 86400) + 'd';
  }

  function utc(iso) {
    const t = parseTime(iso);
    if (t === null) return DASH;
    const d = new Date(t);
    const p = (n) => String(n).padStart(2, '0');
    return `${d.getUTCFullYear()}-${p(d.getUTCMonth() + 1)}-${p(d.getUTCDate())} ${p(d.getUTCHours())}:${p(d.getUTCMinutes())} UTC`;
  }

  function esc(s) {
    return String(s === null || s === undefined ? '' : s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  }

  /* -------------------------------------------------------------------- DOM */
  /**
   * h('div', {class: 'x', onclick: fn}, 'text', child, [more]) — strings become
   * text nodes (never parsed as HTML), so data values are always inert.
   */
  function h(tag, attrs, ...kids) {
    const el = document.createElement(tag);
    if (attrs) {
      for (const [k, v] of Object.entries(attrs)) {
        if (v === null || v === undefined || v === false) continue;
        if (k === 'class') el.className = v;
        else if (k === 'style' && typeof v === 'object') Object.assign(el.style, v);
        else if (k.startsWith('on') && typeof v === 'function') el.addEventListener(k.slice(2), v);
        else if (k === 'dataset') Object.assign(el.dataset, v);
        else if (v === true) el.setAttribute(k, '');
        else el.setAttribute(k, String(v));
      }
    }
    const add = (c) => {
      if (c === null || c === undefined || c === false) return;
      if (Array.isArray(c)) { c.forEach(add); return; }
      el.appendChild(c instanceof Node ? c : document.createTextNode(String(c)));
    };
    kids.forEach(add);
    return el;
  }

  /* ------------------------------------------------------- definitions (?) */
  const L = 'learn.html#';
  const DEFS = {
    hl_price: ['Hyperliquid price', 'Mid price of the Hyperliquid perpetual, which trades 24/7. Every strike is mapped into this frame.', 'perps'],
    chg24h: ['24h change', 'Change of the Hyperliquid perp versus its price 24 hours ago.', 'perps'],
    atm30: ['ATM 30d implied vol', 'The annualized volatility the options market expects over the next 30 days: each expiry’s at-the-money vol, interpolated in total variance to a constant 30-day maturity. Read off the quotes where they bracket the pillar (if the SVI curve strays outside the quoted bid/ask there, the value is pulled back to the quotes); from the SVI fit elsewhere.', 'implied-vol'],
    rr25: ['25Δ risk reversal', 'Implied vol of the 25-delta call minus the 25-delta put. Negative: puts are richer (downside fear). Positive: calls are richer (upside chase). Read off the quotes where they bracket the pillar (if the SVI curve strays outside the quoted bid/ask there, the value is pulled back to the quotes); from the SVI fit elsewhere.', 'skew'],
    bf25: ['25Δ butterfly', 'Average of the 25-delta call and put vols minus ATM vol: how much the wings (tails) cost relative to the center. It measures smile curvature. Read off the quotes where they bracket the pillar (if the SVI curve strays outside the quoted bid/ask there, the value is pulled back to the quotes); from the SVI fit elsewhere.', 'smile'],
    rr10: ['10Δ risk reversal', 'Same as the 25Δ risk reversal but further out in the tails (10-delta options). Read off the quotes where they bracket the pillar (if the SVI curve strays outside the quoted bid/ask there, the value is pulled back to the quotes); from the SVI fit elsewhere.', 'skew'],
    bf10: ['10Δ butterfly', '10-delta wing vol average minus ATM vol: the price of far tails. Read off the quotes where they bracket the pillar (if the SVI curve strays outside the quoted bid/ask there, the value is pulled back to the quotes); from the SVI fit elsewhere.', 'smile'],
    atm: ['ATM implied vol', 'The published at-the-money vol of this expiry (k = 0, strike at the forward). Read off the quotes where they bracket the pillar (if the SVI curve strays outside the quoted bid/ask there, the value is pulled back to the quotes); from the SVI fit elsewhere.', 'implied-vol'],
    atm_svi: ['SVI ATM', 'The SVI curve’s own value at the forward. Raw SVI has five parameters; on tight, dense chains it can sit a few tenths of a vol point under the quoted ATM, which is why the published ATM is read off the quotes there.', 'svi'],
    atm_mkt: ['Market ATM', 'Model-free ATM vol read off the screen: a local fit to the ~6 quoted mid IVs nearest the forward, evaluated at k = 0 (checked against the two strikes either side), ± half the quoted bid/ask IV spread there.', 'implied-vol'],
    pillar_source: ['Where the pillars come from', 'For ATM, 25Δ and 10Δ: “quotes” means the SVI value strayed outside the quoted value ± a small tolerance and was pulled back to it; “SVI” means the fit was used (it agreed with the quotes, or no quotes bracket that pillar).', 'svi'],
    rv30: ['Realized vol 30d', 'Close-to-close realized vol of the Hyperliquid perp over the last 30 days: √(365/n · Σ r²) of daily log returns, zero mean (the variance-swap convention).', 'realized'],
    vrp: ['Variance risk premium (30d)', 'ATM 30d implied vol minus 30d realized vol. Positive: options price more movement than was recently delivered (an insurance premium).', 'vrp'],
    funding: ['Funding (annualized)', 'Hyperliquid funding is paid hourly; ×24×365 gives an annual rate. It includes a fixed interest baseline (≈10.95%/yr on the main dex, ≈5.475%/yr on the xyz equity/commodity dex) that is there even with no demand imbalance: only funding above it (longs pay up) or below it (short demand) says who is crowded. Positive: longs pay shorts.', 'perps'],
    front_move: ['Front implied move', 'ATM straddle ÷ (DF·forward) for the first expiry at least 2 days out: the market’s expected absolute move by then, 2·(2N(σ√T/2) − 1) ≈ 0.8·σ·√T. A 1-sd move is about 1.25× larger.', 'implied-move'],
    move7: ['Implied move, 7 days', 'Expected absolute move over a constant 7 days: the ATM term structure interpolated in total variance to T = 7/365, then 2·(2N(σ√T/2) − 1) ≈ 0.8·σ·√T. Comparable across assets, whatever their expiry calendar.', 'implied-move'],
    status: ['Data status', 'ok: fresh this build. stale: the live fetch failed and the previous snapshot was reused. error: no usable data this build.', 'reading-board'],
    age: ['Data age', 'Time since the option quotes were taken. US listed options freeze at the last close over nights and weekends; crypto options trade 24/7.', 'weekend-gap'],
    iv30_venue: ['Venue IV30', 'The venue’s own 30-day implied-vol index (e.g. CBOE’s IV30), a cross-check on our ATM 30d number.', 'implied-vol'],
    ratio: ['Frame ratio', 'Hyperliquid price ÷ venue spot at the same instant. Strikes map as K_HL = K × ratio; implied vol is unchanged by the mapping.', 'frames'],
    weekend: ['Weekend / off-hours gap', 'How far the 24/7 Hyperliquid perp has moved since the listed options last traded, and how big that is in units of the options’ implied vol (z).', 'weekend-gap'],
    skew_slope: ['Skew slope', 'dσ/dk at the money: vol points per unit of log-moneyness. Negative means vol rises as strikes fall.', 'skew'],
    fwd_vol: ['Forward vol', 'The vol implied between two expiries: sqrt((w2 − w1)/(T2 − T1)) with w = σ²T. A spike flags an event window.', 'term-structure'],
    event: ['Event window', 'Forward vol more than 1.5× its neighbours (and 1.25× the base forward vol): the market prices a jump (earnings, macro) between those expiries. US names are measured in trading-session time.', 'events'],
    carry: ['Options-implied carry', 'ln(F/S)/T from each expiry’s forward: for crypto Deribit’s forward vs its index, for US names the put-call-parity forward vs spot (r − q as priced). Compare with Hyperliquid funding.', 'perps'],
    density: ['Risk-neutral density', 'The probability distribution of the price at expiry implied by option prices (Breeden–Litzenberger): risk-neutral, not a forecast.', 'density'],
    prob_touch: ['Touch probability (≈)', 'Approximation: P(touch) ≈ 2 × P(finish beyond the level). Exact only for driftless Brownian motion; treat it as a rough guide.', 'density'],
    svi: ['SVI fit', 'Raw SVI: total variance w(k) = a + b(ρ(k−m) + √((k−m)² + σ²)). Five parameters per expiry, fit to bid-ask-weighted mid IVs.', 'svi'],
    butterfly_arb: ['Butterfly arbitrage', 'If Gatheral’s g(k) < 0 somewhere, the smile implies a negative probability density: a butterfly spread would cost less than zero.', 'svi'],
    calendar_arb: ['Calendar arbitrage', 'Total variance must not fall with maturity at any strike; otherwise a calendar spread would have negative cost.', 'svi'],
    fit_rmse: ['Fit RMSE', 'Root-mean-square distance between the SVI curve and the quoted mid IVs, in vol points.', 'svi'],
    straddle: ['ATM straddle', 'Price of the at-the-money-forward call + put, 2·DF·F·(2N(σ√T/2) − 1). Divided by DF·F it is the expected absolute move to expiry.', 'implied-move'],
    rv_cone: ['Vol cone', 'For each window length, the range (min, quartiles, max) of realized vol over the available history, with today’s value and the implied vol for the same horizon.', 'realized'],
    estimators: ['RV estimators', 'Different ways to measure realized vol from daily OHLC bars: close-to-close, Parkinson (high-low), Garman–Klass, Rogers–Satchell, Yang–Zhang.', 'realized'],
    price: ['Option value', 'Model value per 1 unit of underlying, in USD (generalized Black–Scholes–Merton with carry b).', 'bsm'],
    delta: ['Delta Δ', 'Change in option value per $1 move in the underlying. Also the hedge ratio.', 'g-delta'],
    gamma: ['Gamma Γ', 'Change in delta per $1 move in the underlying: how fast your hedge goes stale.', 'g-gamma'],
    vega: ['Vega', 'Change in option value per 1 vol point (1%) move in implied vol.', 'g-vega'],
    theta: ['Theta Θ', 'Change in option value per calendar day with everything else fixed (time decay).', 'g-theta'],
    rho: ['Rho ρ', 'Change in option value per 1% move in the interest rate (carry moves with it).', 'g-rho'],
    vanna: ['Vanna', 'Change in delta per 1 vol point, equivalently change in vega per $1. Drives the cost of skew (risk reversals).', 'g-vanna'],
    volga: ['Volga (vomma)', 'Change in vega per 1 vol point: convexity in vol. Drives the cost of the smile wings (butterflies).', 'g-volga'],
    charm: ['Charm', 'Change in delta per calendar day: delta drift from the passage of time alone (weekend hedges!).', 'g-charm'],
    veta: ['Veta', 'Change in vega per calendar day.', 'g-veta'],
    speed: ['Speed', 'Change in gamma per $1 move: how gamma itself shifts as spot moves.', 'g-speed'],
    zomma: ['Zomma', 'Change in gamma per 1 vol point.', 'g-zomma'],
    color: ['Color', 'Change in gamma per calendar day: near expiry ATM gamma explodes.', 'g-color'],
    ultima: ['Ultima', 'Change in volga per 1 vol point: third-order vol convexity.', 'g-ultima'],
    dual_delta: ['Dual delta', 'Change in option value per $1 change in strike; −e^{−rT}·P(finish ITM) for a call.', 'g-dual'],
    dual_gamma: ['Dual gamma', 'Second derivative in strike; divided by the discount factor it is the risk-neutral density at that strike.', 'g-dual'],
    elasticity: ['Elasticity λ', 'Percent change in option value per 1% move in the underlying: the option’s leverage.', 'g-elasticity'],
    prob_itm: ['P(ITM)', 'Risk-neutral probability of finishing in the money: N(d2) for a call, N(−d2) for a put.', 'g-prob'],
    d1: ['d1', 'Standardized distance to the strike, used inside every Black–Scholes formula; N(d1) is the call delta (up to carry).', 'bsm'],
    d2: ['d2', 'd1 − σ√T; N(d2) is the risk-neutral probability that a call finishes in the money.', 'bsm'],
    breakeven: ['Breakeven daily move', 'The daily move that makes gamma P&L equal theta: √(2|Θ_day|/Γ). With b=r=0 it equals σ/√365 of spot.', 'theta-gamma'],
  };

  let popover = null;
  let popPinned = false;

  function closeTip() {
    if (popover) { popover.remove(); popover = null; popPinned = false; }
  }

  function openTip(btn, pin) {
    const key = btn.dataset.tip;
    const d = DEFS[key];
    if (!d) return;
    closeTip();
    const base = btn.dataset.base || '';
    popover = h('div', { class: 'popover', role: 'tooltip' },
      h('div', { class: 'popover-title' }, d[0]),
      h('div', { class: 'popover-body' }, d[1]),
      h('a', { class: 'popover-link', href: base + L + d[2] }, 'Learn more →'));
    document.body.appendChild(popover);
    const r = btn.getBoundingClientRect();
    const pw = Math.min(300, window.innerWidth - 24);
    popover.style.width = pw + 'px';
    let left = r.left + window.scrollX + r.width / 2 - pw / 2;
    left = Math.max(12 + window.scrollX, Math.min(left, window.scrollX + window.innerWidth - pw - 12));
    popover.style.left = left + 'px';
    popover.style.top = (r.bottom + window.scrollY + 8) + 'px';
    popPinned = !!pin;
    popover.addEventListener('mouseleave', () => { if (!popPinned) closeTip(); });
  }

  /** Small "?" button that opens a definition popover with a link to the guide. */
  function tip(key, label) {
    if (!DEFS[key]) return null;
    return h('button', { type: 'button', class: 'tip', 'data-tip': key, 'aria-label': 'What is ' + (label || DEFS[key][0]) + '?' }, '?');
  }

  function installTips() {
    document.addEventListener('click', (e) => {
      const b = e.target.closest && e.target.closest('.tip');
      if (b) {
        e.preventDefault();
        e.stopPropagation();
        if (popover && popPinned && popover.dataset.for === b.dataset.tip) { closeTip(); return; }
        openTip(b, true);
        if (popover) popover.dataset.for = b.dataset.tip;
        return;
      }
      if (popover && !(e.target.closest && e.target.closest('.popover'))) closeTip();
    });
    document.addEventListener('mouseover', (e) => {
      const b = e.target.closest && e.target.closest('.tip');
      if (b && !popPinned && window.matchMedia('(hover: hover)').matches) { openTip(b, false); if (popover) popover.dataset.for = b.dataset.tip; }
    });
    document.addEventListener('mouseout', (e) => {
      const b = e.target.closest && e.target.closest('.tip');
      if (b && !popPinned) {
        setTimeout(() => {
          if (popover && !popPinned && !popover.matches(':hover') && !b.matches(':hover')) closeTip();
        }, 120);
      }
    });
    document.addEventListener('keydown', (e) => { if (e.key === 'Escape') closeTip(); });
    window.addEventListener('resize', closeTip);
  }

  /* ------------------------------------------------------------ theme toggle */
  const THEME_KEY = 'vol_surface_theme';
  function initTheme(onChange) {
    let saved = null;
    try { saved = localStorage.getItem(THEME_KEY); } catch (e) { saved = null; }
    if (saved === 'light' || saved === 'dark') document.documentElement.setAttribute('data-theme', saved);
    const btn = document.getElementById('theme-toggle');
    const label = () => { if (btn) btn.textContent = isDark() ? 'Light' : 'Dark'; };
    label();
    if (btn) {
      btn.addEventListener('click', () => {
        const next = isDark() ? 'light' : 'dark';
        document.documentElement.setAttribute('data-theme', next);
        try { localStorage.setItem(THEME_KEY, next); } catch (e) { /* private mode */ }
        label();
        if (onChange) onChange(next);
      });
    }
  }

  /* --------------------------------------------------------------- numerics */
  function linspace(a, b, n) {
    const out = new Array(n);
    for (let i = 0; i < n; i++) out[i] = a + (b - a) * (n === 1 ? 0 : i / (n - 1));
    return out;
  }

  function interp(x, xs, ys) {
    if (!xs || !xs.length) return NaN;
    if (x <= xs[0]) return ys[0];
    if (x >= xs[xs.length - 1]) return ys[ys.length - 1];
    let lo = 0, hi = xs.length - 1;
    while (hi - lo > 1) { const m = (lo + hi) >> 1; if (xs[m] <= x) lo = m; else hi = m; }
    const w = (x - xs[lo]) / (xs[hi] - xs[lo]);
    return ys[lo] + w * (ys[hi] - ys[lo]);
  }

  /** Seeded PRNG (mulberry32) + standard normal (Box–Muller), for teaching simulations. */
  function rng(seed) {
    let a = seed >>> 0;
    const u = () => {
      a |= 0; a = (a + 0x6D2B79F5) | 0;
      let t = Math.imul(a ^ (a >>> 15), 1 | a);
      t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
    let spare = null;
    const normal = () => {
      if (spare !== null) { const s = spare; spare = null; return s; }
      let x, y, r;
      do { x = 2 * u() - 1; y = 2 * u() - 1; r = x * x + y * y; } while (r === 0 || r >= 1);
      const f = Math.sqrt(-2 * Math.log(r) / r);
      spare = y * f;
      return x * f;
    };
    return { u, normal };
  }

  window.VS = {
    theme, wash, merge, layout, axis, plot, refLine, PLOT_CONFIG, FONT, BLUE,
    DASH, ok, num, price, usd, pct, spct, volpts, compact, sci, age, utc, parseTime, esc,
    h, tip, installTips, closeTip, DEFS, initTheme, isDark, linspace, interp, rng,
  };
})();
