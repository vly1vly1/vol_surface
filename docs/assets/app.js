/*
 * app.js — the vol_surface dashboard. Reads ONLY the DESIGN.md §7 JSON files
 * (data/manifest.json, data/<ID>.json, data/history.json) via relative URLs.
 * Hash routes:  #/  (board)   #/asset/<ID>   #/asset/<ID>/<section>
 * Every section is drawn inside try/catch: one bad field never blanks the page.
 */
(function () {
  'use strict';

  const V = window.VS;
  const G = window.Greeks;
  const { h, tip, pct, spct, volpts, price, usd, compact, sci, age, utc, DASH, ok } = V;

  const CLASS_ORDER = ['crypto', 'commodity', 'index', 'equity'];
  const CLASS_LABEL = { crypto: 'Crypto', commodity: 'Commodities', index: 'Indices', equity: 'Equities' };
  const SECTIONS = [['note', 'Desk note'], ['surface', 'Surface'], ['smile', 'Smile'], ['term', 'Term structure'],
    ['density', 'Density'], ['realized', 'Realized'], ['greeks', 'Greeks'], ['history', 'History']];

  const state = {
    manifest: null, manifestError: null, assets: new Map(), assetErrors: new Map(),
    history: null, historyTried: false,
    sort: { key: null, dir: 1 }, group: true,
    view: {},          // per-asset UI choices, survive re-renders (theme toggle)
  };
  const app = document.getElementById('app');

  /* ================================================================ data */
  async function getJSON(url) {
    const r = await fetch(url, { cache: 'no-cache' });
    if (!r.ok) throw new Error(`HTTP ${r.status} for ${url}`);
    return r.json();
  }

  async function loadManifest() {
    if (state.manifest || state.manifestError) return;
    try { state.manifest = await getJSON('data/manifest.json'); } catch (e) { state.manifestError = e; }
  }

  async function loadAsset(id) {
    if (state.assets.has(id)) return state.assets.get(id);
    try {
      const a = await getJSON(`data/${encodeURIComponent(id)}.json`);
      state.assets.set(id, a);
      return a;
    } catch (e) {
      state.assetErrors.set(id, e);
      return null;
    }
  }

  async function loadHistory() {
    if (state.historyTried) return state.history;
    state.historyTried = true;
    try { state.history = await getJSON('data/history.json'); } catch (e) { state.history = null; }
    return state.history;
  }

  /* =============================================================== utils */
  const arr = (x) => (Array.isArray(x) ? x : []);
  const fin = (x) => ok(x);
  const clamp = (x, a, b) => Math.min(b, Math.max(a, x));
  const isMock = () => {
    const b = state.manifest && state.manifest.build;
    return !!(b && (b.mock === true || /mock/i.test(String(b.version || ''))));
  };

  function signClass(x) { return !fin(x) ? '' : x > 0 ? 'up' : x < 0 ? 'down' : ''; }

  function statusBadge(s) {
    const st = s === 'ok' || s === 'stale' || s === 'error' ? s : 'error';
    const ico = { ok: '✓', stale: '!', error: '✕' }[st];
    return h('span', { class: 'badge ' + st, title: 'status: ' + st }, h('span', { class: 'ico', 'aria-hidden': 'true' }, ico), h('span', { class: 'lbl' }, st));
  }

  function labelWithTip(text, key) { return h('span', { class: 'th-inner' }, text, tip(key, text)); }

  function seg(options, value, onChange, aria) {
    const wrap = h('div', { class: 'seg', role: 'group', 'aria-label': aria || '' });
    for (const [val, label] of options) {
      const b = h('button', { type: 'button', 'aria-pressed': String(val === value) }, label);
      b.addEventListener('click', () => {
        for (const c of wrap.children) c.setAttribute('aria-pressed', 'false');
        b.setAttribute('aria-pressed', 'true');
        onChange(val);
      });
      wrap.appendChild(b);
    }
    return wrap;
  }

  function select(options, value, onChange, aria) {
    const s = h('select', { 'aria-label': aria || '' });
    for (const [val, label] of options) {
      const o = h('option', { value: String(val) }, label);
      if (String(val) === String(value)) o.selected = true;
      s.appendChild(o);
    }
    s.addEventListener('change', () => onChange(s.value));
    return s;
  }

  function check(label, checked, onChange) {
    const i = h('input', { type: 'checkbox' });
    i.checked = !!checked;
    i.addEventListener('change', () => onChange(i.checked));
    return h('label', { class: 'check' }, i, label);
  }

  function slider(label, min, max, step, value, fmt, onInput) {
    const out = h('output', null, fmt(value));
    const i = h('input', { type: 'range', min, max, step, value, 'aria-label': label });
    i.addEventListener('input', () => { const v = parseFloat(i.value); out.textContent = fmt(v); onInput(v); });
    return { el: h('label', { class: 'field' }, h('span', null, label, out), i), input: i, out };
  }

  /** <details> table view, built lazily on first open. cols: labels; rowsFn: () => array of arrays. */
  function tableView(summary, cols, rowsFn) {
    const wrap = h('div', { class: 'table-wrap' });
    const d = h('details', { class: 'tableview' }, h('summary', null, summary), wrap);
    let built = false;
    d.addEventListener('toggle', () => {
      if (!d.open || built) return;
      built = true;
      try {
        const rows = rowsFn();
        wrap.appendChild(h('table', { class: 'data compact' },
          h('thead', null, h('tr', null, cols.map((c, i) => h('th', { class: i === 0 ? 'left' : '' }, c)))),
          h('tbody', null, rows.map((r) => h('tr', null, r.map((c, i) => h('td', { class: i === 0 ? 'left' : '' }, c)))))));
      } catch (e) {
        wrap.appendChild(h('div', { class: 'section-error' }, 'Table unavailable: ' + e.message));
      }
    });
    return d;
  }

  function expLabel(ex, daysOverride) {
    const d = fin(daysOverride) ? daysOverride : ex.days;
    const ds = fin(d) ? (d < 2 ? d.toFixed(1) : Math.round(d)) + 'd' : '';
    return `${ex.expiry || '?'} · ${ds}${ex.event ? ' · event' : ''}`;
  }

  /** 'YYYY-MM-DD' -> 'Wed 16 Dec' (the date as listed, no time-zone shift). */
  function dayLabel(ymd) {
    const t = V.parseTime(String(ymd || '') + 'T12:00:00Z');
    if (t === null) return ymd || DASH;
    return new Date(t).toLocaleDateString('en-GB', { weekday: 'short', day: 'numeric', month: 'short', timeZone: 'UTC' });
  }

  /** Expected absolute move = ATM straddle / (df F) = 2 (2N(sd/2) - 1), sd = sigma sqrt(T). */
  function moveFromVol(sigma, T) {
    if (!fin(sigma) || !fin(T) || sigma <= 0 || T <= 0) return NaN;
    return 2 * (2 * G.normCdf(sigma * Math.sqrt(T) / 2) - 1);
  }

  /** The "front" expiry used everywhere on the asset page and in the desk note: the first one
   *  at least 2 days out (an expiry hours away says little), else the first. */
  function frontExpiry(exs) {
    const usable = arr(exs).filter((e) => fin(e.implied_move_pct));
    return usable.find((e) => fin(e.days) && e.days >= 2) || usable[0] || null;
  }

  /** Funding against the dex's fixed baseline: [short label, long label]. */
  function fundingVsBase(f, base) {
    if (!fin(f)) return ['', ''];
    if (!fin(base)) return f > 0 ? ['', 'longs pay shorts'] : ['', 'shorts pay longs'];
    const gap = f - base;
    if (Math.abs(gap) <= 0.00005) return ['baseline', 'at baseline (no premium)'];
    const pts = Math.abs(gap * 100).toFixed(1);
    return gap > 0 ? [`+${pts} over`, `+${pts} pts over baseline`] : [`${pts} under`, `${pts} pts under baseline`];
  }

  function nearestIdx(list, fn, target) {
    let best = -1, bd = Infinity;
    list.forEach((x, i) => { const v = fn(x); if (fin(v) && Math.abs(v - target) < bd) { bd = Math.abs(v - target); best = i; } });
    return best;
  }

  /** Implied vol of expiry `ex` at venue strike K: SVI if present, else fitted curve, else quotes, else ATM. */
  function smileVol(ex, K) {
    if (!ex || !fin(K) || !fin(ex.forward) || K <= 0) return ex && fin(ex.atm_iv) ? ex.atm_iv : NaN;
    const k = Math.log(K / ex.forward);
    const p = ex.svi;
    if (p && fin(p.a) && fin(p.b) && fin(p.rho) && fin(p.m) && fin(p.sigma) && fin(ex.T)) {
      const v = G.sviIv(k, ex.T, p);
      if (fin(v)) return v;
    }
    const f = ex.fit;
    if (f && arr(f.k).length > 1 && arr(f.iv).length === f.k.length) {
      const pts = f.k.map((kk, i) => [kk, f.iv[i]]).filter((x) => fin(x[0]) && fin(x[1]));
      if (pts.length > 1) return V.interp(k, pts.map((x) => x[0]), pts.map((x) => x[1]));
    }
    const qs = arr(ex.quotes).filter((q) => fin(q.k) && fin(q.mid_iv));
    if (qs.length) return qs[nearestIdx(qs, (q) => q.k, k)].mid_iv;
    return fin(ex.atm_iv) ? ex.atm_iv : NaN;
  }

  /** ATM total-variance interpolation of the term structure at `days`. */
  function termVolAt(a, days) {
    const exs = arr(a.expiries).filter((e) => fin(e.T) && fin(e.atm_iv) && e.T > 0);
    if (!exs.length) return NaN;
    const T = days / 365;
    const Ts = exs.map((e) => e.T), w = exs.map((e) => e.atm_iv * e.atm_iv * e.T);
    if (T <= Ts[0]) return exs[0].atm_iv;
    if (T >= Ts[Ts.length - 1]) return exs[exs.length - 1].atm_iv;
    return Math.sqrt(V.interp(T, Ts, w) / T);
  }

  /* ============================================================= routing */
  function parseRoute() {
    const raw = location.hash.replace(/^#\/?/, '');
    const parts = raw.split('/').filter(Boolean).map((p) => { try { return decodeURIComponent(p); } catch (e) { return p; } });
    if (parts[0] === 'asset' && parts[1]) return { view: 'asset', id: parts[1].toUpperCase(), section: parts[2] || null };
    return { view: 'board' };
  }

  let current = null;
  async function route(force) {
    const r = parseRoute();
    if (!force && current && r.view === 'asset' && current.view === 'asset' && current.id === r.id) {
      current = r;
      anchor = null;
      if (r.section) scrollToSection(r.section);
      return;
    }
    current = r;
    V.closeTip();
    document.getElementById('nav-board').classList.toggle('active', r.view === 'board');
    await loadManifest();
    renderTopbar();
    if (r.view === 'asset') await renderAsset(r.id, r.section);
    else renderBoard();
  }

  function scrollToSection(sec, instant) {
    const el = document.getElementById('sec-' + sec);
    if (el) el.scrollIntoView({ behavior: instant ? 'auto' : 'smooth', block: 'start' });
  }

  // The build runs hourly; older than this means the scheduled refresh has stopped or is failing
  // (e.g. GitHub disabled the schedule after 60 days without repository activity).
  const STALE_HOURS = 3;

  function renderTopbar() {
    const m = state.manifest;
    const el = document.getElementById('topbar-asof');
    if (el) el.textContent = m && m.generated_at ? `Built ${utc(m.generated_at)} (${age(m.generated_at)} ago)` : '';
    const banner = document.getElementById('banner');
    if (!banner) return;
    const items = [];
    if (isMock()) {
      items.push(h('div', null, h('span', { class: 'badge stale' }, h('span', { class: 'ico' }, '!'), 'Simulated'),
        h('span', null, 'These are synthetic mock data (scripts/mock_data.py) for interface development, not market prices. The scheduled build replaces them with live data.')));
    }
    const built = m ? V.parseTime(m.generated_at) : null;
    if (built !== null && Date.now() - built > STALE_HOURS * 3600e3) {
      items.push(h('div', { class: 'stale-banner', role: 'status' }, h('span', { class: 'badge stale' }, h('span', { class: 'ico' }, '!'), 'Old data'),
        h('span', null, `These numbers were built ${age(m.generated_at)} ago (${utc(m.generated_at)}). The site normally refreshes every hour, so the scheduled build has stopped or is failing; nothing below is current.`)));
    }
    banner.hidden = !items.length;
    banner.replaceChildren(...items);
  }

  /* ============================================================== board */
  function renderBoard() {
    const m = state.manifest;
    if (!m) {
      app.replaceChildren(h('div', { class: 'error-box' },
        h('b', null, 'No data yet. '),
        'data/manifest.json could not be loaded (' + (state.manifestError ? state.manifestError.message : 'unknown error') + '). ',
        'Run the build (python -m volsurf.build) or the mock generator (python scripts/mock_data.py) to create docs/data/.'));
      return;
    }
    const assets = arr(m.assets);
    const ivrv = h('div', { class: 'chart', id: 'board-ivrv' });
    const rrc = h('div', { class: 'chart', id: 'board-rr' });
    const nOk = assets.filter((a) => a.status === 'ok').length;
    const chartH = Math.max(260, 26 * assets.filter((a) => fin(a.atm30)).length + 80);
    ivrv.style.height = chartH + 'px';
    rrc.style.height = chartH + 'px';

    const groupBox = check('Group by asset class', state.group, (v) => { state.group = v; drawTable(); });
    const head = h('div', { class: 'page-head' },
      h('div', null, h('h1', null, 'The board'),
        h('div', { class: 'sub' }, 'What listed options are pricing for names you can trade on Hyperliquid: 30-day implied vol, skew, wings, the premium over realized, and the move priced over the next 7 days. Click any row to open its surface, smile, term structure, risk-neutral density and Greeks.')),
      h('div', { class: 'right' }, groupBox,
        h('span', { class: 'board-asof small' }, `${nOk}/${assets.length} ok · built ${m.generated_at ? age(m.generated_at) + ' ago' : DASH} · v${m.build && m.build.version ? m.build.version : DASH}`)));

    const tableHost = h('div', { class: 'table-wrap' });
    const errs = arr(m.errors);
    app.replaceChildren(h('div', null, head,
      h('div', { class: 'grid-2' },
        h('div', { class: 'card' },
          h('div', { class: 'chart-title' }, 'Implied vs realized, 30d', tip('vrp', 'variance risk premium')),
          h('div', { class: 'chart-sub' }, 'Blue dot: ATM 30d implied. Orange ring: 30d realized on Hyperliquid. The gap is the variance risk premium.'),
          ivrv),
        h('div', { class: 'card' },
          h('div', { class: 'chart-title' }, 'Skew: 30d 25Δ risk reversal', tip('rr25')),
          h('div', { class: 'chart-sub' }, 'Call vol minus put vol, in vol points. Left of zero: puts richer (downside protection bid). Right: calls richer.'),
          rrc)),
      h('div', { class: 'card', style: { marginTop: '14px' } },
        h('div', { class: 'card-head' }, h('div', null, h('h2', null, 'All assets'),
          h('div', { class: 'sub' }, 'Sort by clicking a column (or Tab to it and press Enter). Vols are annualized; RR/BF/VRP in vol points; Move 7d is the ATM straddle over a constant 7 days as a % of the forward; funding is shown against the venue’s fixed baseline.'))),
        tableHost,
        errs.length ? h('div', { class: 'notes' }, errs.map((e) => h('div', { class: 'note err' }, h('span', { class: 'ico' }, '✕'), `${e.id || '?'}: ${e.message || 'error'}`))) : null)));

    function drawTable() { tableHost.replaceChildren(boardTable(assets)); }
    drawTable();
    requestAnimationFrame(() => { safe(() => drawIvRv(ivrv, assets), ivrv); safe(() => drawRR(rrc, assets), rrc); });
  }

  function safe(fn, host) {
    try { fn(); } catch (e) {
      console.warn(e);
      if (host) host.replaceChildren(h('div', { class: 'section-error' }, 'Could not draw this view: ' + (e && e.message ? e.message : e)));
    }
  }

  const BOARD_COLS = [
    { key: 'name', label: 'Asset', left: true },
    { key: 'status', label: 'Status', tip: 'status' },
    { key: 'atm30', label: 'ATM 30d', tip: 'atm30' },
    { key: 'rr25_30', label: 'RR 25Δ', tip: 'rr25' },
    { key: 'bf25_30', label: 'BF 25Δ', tip: 'bf25' },
    { key: 'vrp30', label: 'VRP', tip: 'vrp' },
    { key: 'rv30', label: 'RV 30d', tip: 'rv30' },
    { key: 'move7_pct', label: 'Move 7d', tip: 'move7' },
    { key: 'hl_mid', label: 'HL price', tip: 'hl_price' },
    { key: 'chg24h', label: '24h', tip: 'chg24h' },
    { key: 'funding_ann', label: 'Funding', tip: 'funding' },
    { key: 'n_expiries', label: 'Expiries' },
    { key: 'as_of', label: 'Data age', tip: 'age' },
  ];

  function boardTable(assets) {
    const s = state.sort;
    const sorted = assets.slice();
    if (s.key) {
      sorted.sort((a, b) => {
        let x = a[s.key], y = b[s.key];
        if (s.key === 'as_of') { x = V.parseTime(x); y = V.parseTime(y); }
        if (s.key === 'name' || s.key === 'status') { x = String(x || ''); y = String(y || ''); return s.dir * x.localeCompare(y); }
        const nx = !fin(x), ny = !fin(y);
        if (nx && ny) return 0;
        if (nx) return 1;
        if (ny) return -1;
        return s.dir * (x - y);
      });
    }
    const thead = h('tr', null, BOARD_COLS.map((c) => {
      const arrow = s.key === c.key ? h('span', { class: 'arrow', 'aria-hidden': 'true' }, s.dir > 0 ? '▲' : '▼') : null;
      // the label is a real <button> (focusable, Enter/Space), the "?" stays a sibling (no nested buttons)
      const btn = h('button', { type: 'button', class: 'sort-btn', 'data-key': c.key, title: `Sort by ${c.label}` }, c.label, arrow);
      const th = h('th', { class: 'sortable' + (c.left ? ' left' : ''), scope: 'col', 'aria-sort': s.key === c.key ? (s.dir > 0 ? 'ascending' : 'descending') : 'none' },
        h('span', { class: 'th-inner' }, btn, c.tip ? tip(c.tip, c.label) : null));
      th.addEventListener('click', (e) => {
        if (e.target.closest('.tip')) return;
        if (state.sort.key === c.key) state.sort.dir = -state.sort.dir;
        else { state.sort.key = c.key; state.sort.dir = c.key === 'name' ? 1 : -1; }
        const host = th.closest('.table-wrap');
        if (host) {
          const refocus = document.activeElement === btn;
          host.replaceChildren(boardTable(assets));
          if (refocus) { const b = host.querySelector(`button.sort-btn[data-key="${c.key}"]`); if (b) b.focus(); }
        }
      });
      return th;
    }));
    const body = h('tbody');
    const groups = state.group ? CLASS_ORDER.concat([...new Set(sorted.map((a) => a.class))].filter((c) => !CLASS_ORDER.includes(c))) : [null];
    for (const g of groups) {
      const rows = sorted.filter((a) => g === null || a.class === g);
      if (!rows.length) continue;
      if (g !== null) body.appendChild(h('tr', { class: 'group' }, h('td', { colspan: BOARD_COLS.length }, CLASS_LABEL[g] || g)));
      for (const a of rows) body.appendChild(boardRow(a));
    }
    return h('table', { class: 'data' }, h('thead', null, thead), body);
  }

  function boardRow(a) {
    const go = () => { location.hash = '#/asset/' + encodeURIComponent(a.id); };
    const tr = h('tr', { class: 'row', tabindex: '0', 'aria-label': `Open ${a.name || a.id}` });
    tr.addEventListener('click', (e) => { if (!e.target.closest('.tip')) go(); });
    tr.addEventListener('keydown', (e) => { if (e.key === 'Enter') go(); });
    const assetCell = h('td', null, h('div', { class: 'asset-cell' }, h('b', null, a.name || a.id),
      h('span', null, `${a.id} · ${a.hl_symbol || ''} · ${a.venue || ''} ${a.venue_symbol || ''}`)));
    if (a.status === 'error') {
      tr.append(assetCell, h('td', null, statusBadge('error')),
        h('td', { class: 'err', colspan: BOARD_COLS.length - 2 }, a.message || 'No data this build.'));
      return tr;
    }
    const m7 = fin(a.move7_pct) ? '±' + pct(a.move7_pct) : DASH;
    const [fShort, fLong] = fundingVsBase(a.funding_ann, a.funding_baseline_ann);
    const fundCell = h('td', { title: fLong || null }, h('div', { class: 'cell2' }, h('span', null, spct(a.funding_ann, 1)),
      fShort ? h('span', { class: 'sub' }, fShort) : null));
    tr.append(assetCell,
      h('td', null, statusBadge(a.status)),
      h('td', null, pct(a.atm30)),
      h('td', null, volpts(a.rr25_30)),
      h('td', null, volpts(a.bf25_30)),
      h('td', null, volpts(a.vrp30)),
      h('td', null, pct(a.rv30)),
      h('td', null, m7),
      h('td', null, price(a.hl_mid)),
      h('td', { class: signClass(a.chg24h) }, spct(a.chg24h, 2)),
      fundCell,
      h('td', null, fin(a.n_expiries) ? String(a.n_expiries) : DASH),
      h('td', { class: 'faint' }, age(a.as_of)));
    return tr;
  }

  function drawIvRv(el, assets) {
    const t = V.theme();
    const rows = assets.filter((a) => fin(a.atm30)).sort((a, b) => a.atm30 - b.atm30);
    if (!rows.length) { el.replaceChildren(h('div', { class: 'section-error' }, 'No implied vols available.')); return; }
    const names = rows.map((a) => a.name || a.id);
    const segX = [], segY = [];
    rows.forEach((a, i) => { if (fin(a.rv30)) { segX.push(a.rv30 * 100, a.atm30 * 100, null); segY.push(names[i], names[i], null); } });
    const traces = [
      { type: 'scatter', mode: 'lines', x: segX, y: segY, line: { color: t.muted, width: 2 }, hoverinfo: 'skip', showlegend: false },
      { type: 'scatter', mode: 'markers', name: 'RV 30d (realized)', x: rows.map((a) => fin(a.rv30) ? a.rv30 * 100 : null), y: names,
        marker: { size: 11, color: t.surface, line: { color: t.s[1], width: 2.5 } },
        hovertemplate: 'RV 30d %{x:.1f}%<extra></extra>' },
      { type: 'scatter', mode: 'markers', name: 'ATM 30d (implied)', x: rows.map((a) => a.atm30 * 100), y: names,
        customdata: rows.map((a) => [fin(a.vrp30) ? (a.vrp30 * 100).toFixed(1) : '—']),
        marker: { size: 11, color: t.s[0], line: { color: t.surface, width: 2 } },
        hovertemplate: 'ATM 30d %{x:.1f}%  ·  VRP %{customdata[0]} pts<extra></extra>' },
    ];
    V.plot(el, traces, V.layout({
      margin: { l: 110, r: 16, t: 26, b: 44 }, hovermode: 'y unified',
      xaxis: { title: { text: 'Annualized vol (%)' }, rangemode: 'tozero', showspikes: false },
      yaxis: { type: 'category', showgrid: false, ticks: '', tickfont: { color: t.text1 } },
    }));
    el.on && el.on('plotly_click', (ev) => { const p = ev.points && ev.points[0]; const a = p && rows[p.pointIndex]; if (a) location.hash = '#/asset/' + a.id; });
  }

  function drawRR(el, assets) {
    const t = V.theme();
    const rows = assets.filter((a) => fin(a.rr25_30)).sort((a, b) => a.rr25_30 - b.rr25_30);
    if (!rows.length) { el.replaceChildren(h('div', { class: 'section-error' }, 'No risk reversals available.')); return; }
    const x = rows.map((a) => a.rr25_30 * 100);
    V.plot(el, [{
      type: 'bar', orientation: 'h', x, y: rows.map((a) => a.name || a.id), width: 0.58,
      marker: { color: x.map((v) => (v < 0 ? t.divNeg : t.divPos)), line: { width: 0 } },
      text: x.map((v) => (v >= 0 ? '+' : '−') + Math.abs(v).toFixed(1)), textposition: 'outside', cliponaxis: false,
      textfont: { color: t.text2, size: 11 },
      hovertemplate: '%{y}: %{x:+.2f} vol pts<extra></extra>', showlegend: false,
    }], V.layout({
      margin: { l: 110, r: 30, t: 26, b: 44 }, hovermode: 'closest', bargap: 0.3,
      xaxis: { title: { text: '25Δ RR (vol points, call − put)' }, zeroline: true, zerolinewidth: 1.5,
        range: [Math.min(0, ...x) * 1.4 - 0.9, Math.max(0, ...x) * 1.4 + 0.9] },
      yaxis: { type: 'category', showgrid: false, ticks: '', tickfont: { color: t.text1 } },
    }));
  }

  /* ============================================================== asset */
  async function renderAsset(id, section) {
    const m = state.manifest;
    const row = m ? arr(m.assets).find((a) => String(a.id).toUpperCase() === id) : null;
    app.replaceChildren(h('div', { class: 'loading' }, `Loading ${id}…`));
    // status 'error' means the build produced no file for this asset: show the message, don't fetch (avoids a 404)
    const a = row && row.status === 'error' ? null : await loadAsset(row ? row.id : id);
    if (current && (current.view !== 'asset' || current.id !== id)) return;   // navigated away meanwhile
    const crumbs = h('div', { class: 'crumbs' }, h('a', { href: '#/' }, '← Board'), h('span', null, '/'), h('span', null, row ? row.name : id));
    if (!a) {
      const err = state.assetErrors.get(row ? row.id : id);
      app.replaceChildren(h('div', null, crumbs, h('div', { class: 'card' },
        h('div', { class: 'asset-title' }, h('h1', null, row ? row.name : id), row ? statusBadge(row.status) : null),
        h('div', { class: 'error-box' }, row && row.message ? row.message : `No data file for ${id}` + (err ? ` (${err.message})` : '') + '.'))));
      return;
    }
    const vs = state.view[a.id] || (state.view[a.id] = {});
    const later = [];
    const root = h('div', null, crumbs, assetHeader(a, row));
    const nav = h('nav', { class: 'subnav', 'aria-label': 'Sections' }, SECTIONS.map(([sid, label]) => {
      const link = h('a', { href: `#/asset/${encodeURIComponent(a.id)}/${sid}`, 'data-sec': sid }, label);
      return link;
    }));
    root.appendChild(nav);
    const builders = {
      note: () => sectionNote(a), surface: () => sectionSurface(a, vs, later), smile: () => sectionSmile(a, vs, later),
      term: () => sectionTerm(a, later), density: () => sectionDensity(a, vs, later), realized: () => sectionRealized(a, later),
      greeks: () => sectionGreeks(a, vs, later), history: () => sectionHistory(a, later),
    };
    for (const [sid, label] of SECTIONS) {
      let el;
      try { el = builders[sid](); } catch (e) {
        console.warn(e);
        el = h('section', { class: 'card section', id: 'sec-' + sid }, h('h2', null, label),
          h('div', { class: 'section-error' }, 'This section could not be built: ' + (e && e.message ? e.message : e)));
      }
      root.appendChild(el);
    }
    app.replaceChildren(root);
    observeSubnav(nav);
    if (section) setTimeout(() => { scrollToSection(section, true); holdAnchor(section); }, 30);
    else window.scrollTo(0, 0);
    drawLazily(later);
  }

  /*
   * Charts are drawn lazily, one per task: the header and desk note paint first, then each chart
   * as its section comes within ~1 screen of the viewport (an asset page has ~25 Plotly charts,
   * including WebGL; drawing them all in one frame blocked the main thread for 1-2.6 s).
   */
  let lazyIO = null;
  function drawLazily(items) {
    if (lazyIO) { lazyIO.disconnect(); lazyIO = null; }
    const queue = [];
    let running = false;
    const step = () => {
      const it = queue.shift();
      if (!it) { running = false; return; }
      if (it.host.isConnected) safe(it.draw, it.host);
      realignAnchor();
      setTimeout(step, 0);                      // yield to paint and input between charts
    };
    const enqueue = (it) => {
      if (it.queued) return;
      it.queued = true;
      queue.push(it);
      if (!running) { running = true; requestAnimationFrame(() => setTimeout(step, 0)); }   // after the next paint
    };
    if (!('IntersectionObserver' in window)) { items.forEach(enqueue); return; }
    const byTarget = new Map();
    for (const it of items) {
      const target = (it.host.closest && it.host.closest('section')) || it.host;
      if (!byTarget.has(target)) byTarget.set(target, []);
      byTarget.get(target).push(it);
    }
    lazyIO = new IntersectionObserver((entries) => {
      for (const en of entries) {
        if (!en.isIntersecting) continue;
        lazyIO.unobserve(en.target);
        (byTarget.get(en.target) || []).forEach(enqueue);
      }
    }, { rootMargin: '900px 0px 900px 0px' });
    byTarget.forEach((_, target) => lazyIO.observe(target));
  }

  // A deep link (#/asset/MU/greeks) must stay on its section while the charts above it draw and
  // change the page height: keep re-aligning until the user interacts or a few seconds pass.
  const USER_EVENTS = ['wheel', 'touchstart', 'keydown', 'mousedown'];
  let anchor = null;
  function dropAnchor() { anchor = null; }
  function holdAnchor(sec) {
    anchor = { sec, until: Date.now() + 4000 };
    USER_EVENTS.forEach((ev) => window.addEventListener(ev, dropAnchor, { once: true, passive: true }));
  }
  function realignAnchor() {
    if (!anchor) return;
    if (Date.now() > anchor.until) { anchor = null; return; }
    scrollToSection(anchor.sec, true);
  }

  function observeSubnav(nav) {
    if (!('IntersectionObserver' in window)) return;
    const links = [...nav.querySelectorAll('a')];
    const io = new IntersectionObserver((entries) => {
      for (const en of entries) {
        if (en.isIntersecting) {
          const sid = en.target.id.replace('sec-', '');
          links.forEach((l) => l.classList.toggle('active', l.dataset.sec === sid));
        }
      }
    }, { rootMargin: '-120px 0px -65% 0px' });
    SECTIONS.forEach(([sid]) => { const el = document.getElementById('sec-' + sid); if (el) io.observe(el); });
  }

  function sectionShell(id, title, tipKey, sub, controls, ...body) {
    return h('section', { class: 'card section', id: 'sec-' + id },
      h('div', { class: 'card-head' },
        h('div', null, h('h2', null, title, tipKey ? tip(tipKey) : null), sub ? h('div', { class: 'sub' }, sub) : null),
        controls ? h('div', { class: 'controls' }, controls) : null),
      ...body);
  }

  /* ------------------------------------------------------------ header */
  function assetHeader(a, row) {
    const hl = a.hl || {};
    const ven = a.venue || {};
    const exs = arr(a.expiries);
    const front = frontExpiry(exs);
    const cm = a.cm30 || {};
    const rv = a.realized && a.realized.cc ? a.realized.cc : {};
    const nQuotes = exs.reduce((s, e) => s + arr(e.quotes).length, 0);
    const chg = hl.chg24h;
    const move7 = row && fin(row.move7_pct) ? row.move7_pct : moveFromVol(termVolAt(a, 7), 7 / 365);
    // US quotes freeze at the close: days-to-expiry (and the straddle) are as of then, not now
    const tA = V.parseTime(a.as_of), tB = V.parseTime(a.generated_at);
    const frozen = tA !== null && tB !== null && tB - tA > 2 * 3600e3;

    const left = h('div', { class: 'card' },
      h('div', { class: 'asset-title' }, h('h1', null, a.name || a.id), h('span', { class: 'chip' }, a.id),
        h('span', { class: 'chip' }, CLASS_LABEL[a.class] || a.class || ''), statusBadge(a.status)),
      a.blurb ? h('div', { class: 'muted small', style: { marginTop: '4px' } }, a.blurb) : null,
      h('div', { class: 'hero' }, usd(hl.mid)),
      h('div', { class: 'hero-sub' },
        h('span', { class: signClass(chg) }, fin(chg) ? (chg >= 0 ? '▲ ' : '▼ ') + spct(chg, 2) + ' 24h' : DASH),
        h('span', { class: 'faint' }, `Hyperliquid ${hl.symbol || ''} perp, mid`), tip('hl_price')),
      h('dl', { class: 'meta-list' },
        h('dt', null, 'Options venue'), h('dd', null, `${(ven.name || DASH).toUpperCase()} · ${ven.symbol || ''} · ${ven.exercise || ''}, ${ven.settlement || ''}`),
        h('dt', null, 'Venue spot'), h('dd', null, usd(ven.spot)),
        h('dt', null, h('span', { class: 'th-inner' }, 'Options as of', tip('age'))), h('dd', null, `${utc(a.as_of)} (${age(a.as_of)} ago)`),
        h('dt', null, 'Built'), h('dd', null, utc(a.generated_at)),
        h('dt', null, h('span', { class: 'th-inner' }, 'Frame ratio', tip('ratio'))),
        h('dd', null, `${fin(a.ratio) ? a.ratio.toFixed(5) : DASH} · HL at venue as-of ${usd(hl.px_at_venue_asof)}`),
        h('dt', null, h('span', { class: 'th-inner' }, 'Funding', tip('funding'))),
        h('dd', null, `${fin(hl.funding_hourly) ? (hl.funding_hourly * 100).toFixed(5) + '%/h' : DASH} · ${spct(hl.funding_ann, 1)}/yr` +
          (fin(hl.funding_baseline_ann) ? ` · baseline ${spct(hl.funding_baseline_ann, 2)}/yr` : '')),
        h('dt', null, 'Open interest'), h('dd', null, `${compact(hl.open_interest)} · 24h volume $${compact(hl.day_ntl_vlm)}`),
        h('dt', null, 'Expiries'), h('dd', null, `${exs.length} fitted · ${nQuotes} quotes used`)),
      weekendBox(a));

    const kpi = (label, key, value, delta) => h('div', { class: 'kpi' },
      h('div', { class: 'label' }, label, key ? tip(key, label) : null), h('div', { class: 'value' }, value),
      h('div', { class: 'delta' }, delta || ' '));
    const right = h('div', { class: 'card' },
      h('div', { class: 'kpis' },
        kpi('ATM 30d', 'atm30', pct(cm.atm_iv), fin(ven.iv30_venue) ? `venue IV30 ${pct(ven.iv30_venue)}` : 'constant maturity'),
        kpi('RR 25Δ 30d', 'rr25', volpts(cm.rr25), fin(cm.rr25) ? (cm.rr25 < 0 ? 'puts over calls' : 'calls over puts') : ''),
        kpi('BF 25Δ 30d', 'bf25', volpts(cm.bf25), 'wing premium'),
        kpi('RV 30d', 'rv30', pct(rv['30d']), fin(rv['7d']) ? `RV 7d ${pct(rv['7d'])}` : ''),
        kpi('VRP 30d', 'vrp', volpts(a.vrp30), 'implied − realized'),
        kpi('Funding ann.', 'funding', spct(hl.funding_ann, 1), fundingVsBase(hl.funding_ann, hl.funding_baseline_ann)[1]),
        kpi('Front move', 'front_move', front ? '±' + pct(front.implied_move_pct) : DASH,
          front ? `by ${dayLabel(front.expiry)} (${fin(front.days) ? front.days.toFixed(1) : '?'}d${frozen ? ' from the close' : ''})` : ''),
        kpi('Move 7d', 'move7', fin(move7) ? '±' + pct(move7) : DASH, 'constant 7-day horizon')),
      notesBlock(a, row));
    return h('div', { class: 'asset-head' }, left, right);
  }

  function weekendBox(a) {
    const w = a.weekend;
    if (!w || !w.active) return null;
    const hrs = fin(w.hours) ? Math.round(w.hours) + 'h' : '?';
    return h('div', { class: 'weekend' },
      h('b', null, 'Listed options are closed. '), tip('weekend'),
      ` For ${hrs} the 24/7 perp has moved ${spct(w.move_pct, 2)} since the venue close (`,
      h('b', null, fin(w.z) ? `z = ${w.z >= 0 ? '+' : '−'}${Math.abs(w.z).toFixed(2)}` : 'z —'),
      ' in units of front implied vol). That move is information the frozen option quotes do not have yet.');
  }

  function notesBlock(a, row) {
    const items = [];
    if (a.status === 'stale' && !arr(a.warnings).some((w) => /stale/i.test(String(w)))) items.push(['warn', '!', 'Stale: the live fetch failed this build; showing the previous snapshot.']);
    if (a.status === 'error') items.push(['err', '✕', (row && row.message) || a.message || 'Error building this asset.']);
    for (const w of arr(a.warnings)) items.push(['warn', '!', w]);
    for (const c of arr(a.caveats)) items.push(['info', 'i', c]);
    if (!items.length) return null;
    return h('div', { class: 'notes' }, items.map(([k, ico, text]) => h('div', { class: 'note ' + k }, h('span', { class: 'ico', 'aria-hidden': 'true' }, ico), h('span', null, String(text)))));
  }

  /* -------------------------------------------------------- desk note */
  function sectionNote(a) {
    const notes = arr(a.desk_note);
    return sectionShell('note', 'Desk note', null, 'What the numbers say, in plain English. Generated from this snapshot; descriptive, not a recommendation.', null,
      notes.length ? h('ul', { class: 'desk-note' }, notes.map((n) => h('li', null, String(n))))
        : h('div', { class: 'muted' }, 'No desk note this build.'));
  }

  /* ---------------------------------------------------------- surface */
  function sectionSurface(a, vs, later) {
    const host = h('div', { class: 'chart surface3d' });
    const s = a.surface || {};
    const hasM = s.moneyness && arr(s.moneyness.iv).length;
    const hasD = s.delta && arr(s.delta.iv).length;
    // Delta is the default: every expiry on one regular grid (5-delta put to 5-delta call), so
    // skew, term structure and event ridges read at once. K/F is kept as an option.
    if (!vs.surfAxis) vs.surfAxis = hasD ? 'd' : 'm';
    if (vs.surfLog === undefined) vs.surfLog = true;
    if (!vs.surfRange) vs.surfRange = 'sd';
    if (vs.surfQuotes === undefined) vs.surfQuotes = false;
    const draw = () => drawSurface(host, a, vs);
    const range = hasM ? seg([['sd', '±2.5 sd'], ['q', 'Quoted strikes'], ['all', 'Data range']], vs.surfRange,
      (v) => { vs.surfRange = v; draw(); }, 'Moneyness range per expiry') : null;
    if (range) range.hidden = vs.surfAxis !== 'm';
    const controls = [
      seg([['d', 'Delta'], ['m', 'Moneyness K/F']].filter(([k]) => (k === 'm' ? hasM : hasD)), vs.surfAxis,
        (v) => { vs.surfAxis = v; if (range) range.hidden = v !== 'm'; draw(); }, 'Surface x-axis'),
      seg([['log', 'Log days'], ['lin', 'Linear days']], vs.surfLog ? 'log' : 'lin', (v) => { vs.surfLog = v === 'log'; draw(); }, 'Days axis scale'),
      range,
      check('Show quotes', vs.surfQuotes, (v) => { vs.surfQuotes = v; draw(); }),
    ];
    if (!hasM && !hasD) {
      return sectionShell('surface', 'Implied-vol surface', 'svi', null, null, h('div', { class: 'section-error' }, 'No surface grid in this snapshot.'));
    }
    later.push({ host, draw });
    const tv = tableView('Show the surface grid as a table', (() => {
      const g = vs.surfAxis === 'd' && hasD ? s.delta : s.moneyness || s.delta;
      return ['Days'].concat(vs.surfAxis === 'd' && hasD ? arr(g.delta).map((d) => d.toFixed(2) + 'Δc') : arr(g.m || []).map((m) => (fin(m) ? m.toFixed(3) : DASH)));
    })(), () => {
      const g = vs.surfAxis === 'd' && hasD ? s.delta : s.moneyness || s.delta;
      return arr(g.days).map((d, i) => [fin(d) ? d.toFixed(1) : DASH].concat(arr(g.iv[i]).map((v) => pct(v))));
    });
    return sectionShell('surface', 'Implied-vol surface', 'svi',
      'Each row is one expiry’s SVI fit: the whole options market at once. Delta view: every expiry on the same grid, 5Δ put (left) to 5Δ call (right). Moneyness view: each row spans ±2.5 sd (σ_ATM·√T) around its forward, so short expiries are narrow and long ones wide (“Quoted strikes” clips each row to the strikes that trade; “Data range” shows the pipeline’s common grid). Dashed lines: each expiry’s lowest and highest quoted strike; outside them the surface is the SVI curve extrapolated, not a market price. Orange: the ATM term structure. Drag to rotate.',
      controls, host, tv);
  }

  // Half-width of the standardized surface window, in ATM standard deviations
  // sigma_atm * sqrt(T). The pipeline's arbitrage-checked range k_valid spans at
  // least +-3 sd (DESIGN §8 as built), so the window is always inside it and
  // reaches past the 5-delta wings (|d1| = 1.645). It is NOT the quoted range:
  // in a typical build about half the rows reach past the lowest or highest
  // quoted strike, where the SVI curve is extrapolated. drawSurface marks the
  // quoted edges and the 'Quoted strikes' mode clips to them.
  const SURF_SD = 2.5;
  const SURF_TICKS = [0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1, 1.1, 1.25, 1.5, 2, 2.5, 3, 4];

  function sviOk(p) { return p && fin(p.a) && fin(p.b) && fin(p.rho) && fin(p.m) && fin(p.sigma); }

  /** The expiry that owns surface row `d` (days), or null. */
  function rowExpiry(exs, d) {
    const ex = exs[nearestIdx(exs, (e) => e.days, d)];
    return ex && fin(d) && Math.abs(ex.days - d) <= Math.max(0.05, 0.02 * d) ? ex : null;
  }

  /** [lowest, highest] quoted log-moneyness k of an expiry, or null. */
  function quotedK(ex) {
    const ks = arr(ex.quotes).map((q) => q.k).filter(fin);
    return ks.length >= 2 ? [Math.min(...ks), Math.max(...ks)] : null;
  }

  /** [lowest, highest] quoted call-equivalent delta (puts: 1 + put delta), or null. */
  function quotedDelta(ex) {
    const ds = arr(ex.quotes).filter((q) => fin(q.delta)).map((q) => (q.cp === 'C' ? q.delta : q.delta + 1));
    return ds.length >= 2 ? [Math.min(...ds), Math.max(...ds)] : null;
  }

  /**
   * Parametric "fan" surface: row i spans k in +-SURF_SD * sigma_atm_i * sqrt(T_i)
   * (intersected with the slice's k_valid), evaluated on that expiry's SVI fit.
   * With no calendar arbitrage ATM total variance rises with T, so the window
   * widens smoothly with maturity and there are no fins between rows with very
   * different quoted ranges. With quotesOnly, each row is clipped to its lowest
   * and highest quoted strike instead (no extrapolation at all). Each row also
   * returns its quoted edges for the dashed edge lines. Null if fewer than 2 rows work.
   */
  function surfaceFan(a, days, quotesOnly) {
    const exs = arr(a.expiries);
    const n = 61;
    const X = [], Y = [], Z = [], atm = [], edges = [];
    for (const d of days) {
      const ex = rowExpiry(exs, d);
      if (!ex || !fin(ex.T) || ex.T <= 0) continue;
      const p = sviOk(ex.svi) ? ex.svi : null;
      const f = ex.fit;
      const pts = f && arr(f.k).length ? f.k.map((k, i) => [k, arr(f.iv)[i]]).filter((q) => fin(q[0]) && fin(q[1])) : [];
      if (!p && pts.length < 2) continue;
      const volAt = (k) => {
        let v = p ? G.sviIv(k, ex.T, p) : NaN;
        if (!fin(v) && pts.length >= 2 && k >= pts[0][0] && k <= pts[pts.length - 1][0]) v = V.interp(k, pts.map((q) => q[0]), pts.map((q) => q[1]));
        return v;
      };
      const s0 = fin(ex.atm_iv) && ex.atm_iv > 0 ? ex.atm_iv : volAt(0);
      if (!fin(s0) || s0 <= 0) continue;
      const sd = s0 * Math.sqrt(ex.T);
      let lo = -SURF_SD * sd, hi = SURF_SD * sd;
      const kv = arr(ex.k_valid);
      if (kv.length === 2 && fin(kv[0]) && fin(kv[1])) { lo = Math.max(lo, kv[0]); hi = Math.min(hi, kv[1]); }
      if (!p && pts.length >= 2) { lo = Math.max(lo, pts[0][0]); hi = Math.min(hi, pts[pts.length - 1][0]); }
      const qk = quotedK(ex);
      if (quotesOnly && qk) { lo = qk[0]; hi = qk[1]; }
      if (!(hi > lo)) continue;
      const kk = V.linspace(lo, hi, n);
      const row = kk.map((k) => { const v = volAt(k); return fin(v) ? v * 100 : null; });
      if (row.filter((v) => v !== null).length < 3) continue;
      X.push(kk.map((k) => Math.exp(k))); Y.push(kk.map(() => d)); Z.push(row);
      atm.push([d, fin(volAt(0)) ? volAt(0) * 100 : null]);
      if (qk) {
        const e0 = Math.max(lo, qk[0]), e1 = Math.min(hi, qk[1]);
        edges.push([d, Math.exp(e0), volAt(e0) * 100, Math.exp(e1), volAt(e1) * 100]);
      }
    }
    return X.length >= 2 ? { x: X, y: Y, z: Z, atm, edges } : null;
  }

  function drawSurface(host, a, vs) {
    const narrow = (host.clientWidth || window.innerWidth) < 600;
    const t = V.theme();
    const s = a.surface || {};
    const useD = vs.surfAxis === 'd' && s.delta && arr(s.delta.iv).length;
    const g = useD ? s.delta : s.moneyness;
    const days = arr(g.days);
    const exs = arr(a.expiries);
    let x, z, yMat = null, atmLine = null, edges = [];
    if (useD) {
      x = arr(g.delta);
      z = arr(g.iv).map((row) => arr(row).map((v) => (fin(v) ? v * 100 : null)));
      const j50 = x.findIndex((d) => Math.abs(d - 0.5) < 1e-9);
      if (j50 >= 0) atmLine = days.map((d, i) => [d, fin(arr(g.iv[i])[j50]) ? g.iv[i][j50] * 100 : null]);
      days.forEach((d, i) => {
        const ex = rowExpiry(exs, d);
        const qd = ex ? quotedDelta(ex) : null;
        if (!qd || x.length < 2) return;
        const lo = Math.max(qd[0], x[0]), hi = Math.min(qd[1], x[x.length - 1]);
        const zi = (xx) => V.interp(xx, x, z[i].map((v) => (v === null ? NaN : v)));
        edges.push([d, lo, zi(lo), hi, zi(hi)]);
      });
    } else {
      const ks = arr(g.k);
      const fan = vs.surfRange !== 'all' ? surfaceFan(a, days, vs.surfRange === 'q') : null;
      if (fan) {
        x = fan.x; z = fan.z; yMat = fan.y; atmLine = fan.atm; edges = fan.edges;
      } else {
        // the pipeline's common-k grid (null outside each row's data-supported k_valid)
        x = arr(g.m).length === ks.length ? g.m : ks.map((k) => Math.exp(k));
        z = arr(g.iv).map((row) => arr(row).map((v) => (fin(v) ? v * 100 : null)));
        const j0 = ks.findIndex((k) => Math.abs(k) < 1e-9);
        if (j0 >= 0) atmLine = days.map((d, i) => [d, fin(arr(g.iv[i])[j0]) ? g.iv[i][j0] * 100 : null]);
        days.forEach((d, i) => {
          const ex = rowExpiry(exs, d);
          const qk = ex ? quotedK(ex) : null;
          if (!qk || ks.length < 2) return;
          const zi = (k) => V.interp(k, ks, arr(g.iv[i]).map((v) => (fin(v) ? v * 100 : NaN)));
          edges.push([d, Math.exp(qk[0]), zi(qk[0]), Math.exp(qk[1]), zi(qk[1])]);
        });
      }
    }
    const traces = [{
      type: 'surface', x, y: yMat || days, z, colorscale: t.seqScale, connectgaps: false,
      showscale: true, name: 'SVI surface',
      colorbar: narrow
        ? { orientation: 'h', title: { text: 'IV %', side: 'right', font: { color: t.text2, size: 11 } }, thickness: 8, len: 0.7, x: 0.45, xanchor: 'center', y: 0.0, yanchor: 'bottom', outlinewidth: 0, tickfont: { color: t.text2, size: 10 } }
        : { title: { text: 'IV %', font: { color: t.text2, size: 11 } }, thickness: 10, len: 0.55, outlinewidth: 0, tickfont: { color: t.text2, size: 10 }, x: 1.0 },
      contours: { z: { show: true, usecolormap: false, color: V.wash(t.text1, 0.18), width: 1, highlightcolor: t.text1 } },
      lighting: { ambient: 0.85, diffuse: 0.45, specular: 0.04, roughness: 0.95, fresnel: 0.05 },
      hovertemplate: (useD ? 'call Δ %{x:.2f}' : 'K/F %{x:.3f}') + '<br>%{y:.1f} days<br>IV %{z:.1f}%<extra></extra>',
    }];
    if (atmLine && atmLine.filter((p) => fin(p[1])).length >= 2) {
      const pts = atmLine.filter((p) => fin(p[1]));
      const zs = z.flat().filter(fin);
      const lift = zs.length ? 0.012 * (Math.max(...zs) - Math.min(...zs)) : 0;   // keep the line visibly on top of the mesh
      traces.push({ type: 'scatter3d', mode: 'lines', name: 'ATM term structure', x: pts.map(() => (useD ? 0.5 : 1)), y: pts.map((p) => p[0]),
        z: pts.map((p) => p[1] + lift), customdata: pts.map((p) => p[1]), line: { color: t.s[1], width: 5 },
        hovertemplate: 'ATM %{customdata:.1f}% · %{y:.1f} days<extra></extra>' });
    }
    // the quoted range of every row: outside these two lines the surface is SVI extrapolation
    const zsAll = z.flat().filter(fin);
    const liftE = zsAll.length ? 0.006 * (Math.max(...zsAll) - Math.min(...zsAll)) : 0;
    for (const [side, xi, zi] of [['lowest', 1, 2], ['highest', 3, 4]]) {
      const pts = edges.filter((e) => fin(e[xi]) && fin(e[zi]));
      if (pts.length < 2) continue;
      const lab = useD ? (side === 'lowest' ? 'call-side quoted edge' : 'put-side quoted edge') : `${side} quoted strike`;
      traces.push({ type: 'scatter3d', mode: 'lines', name: lab, x: pts.map((e) => e[xi]), y: pts.map((e) => e[0]),
        z: pts.map((e) => e[zi] + liftE), line: { color: t.text2, width: 3, dash: 'dash' },
        hovertemplate: `${lab}<br>%{y:.1f} days<br>IV %{z:.1f}%<br>beyond it: SVI extrapolation<extra></extra>` });
    }
    if (vs.surfQuotes) {
      const qx = [], qy = [], qz = [];
      for (const ex of arr(a.expiries)) {
        if (!fin(ex.days) || ex.days < Math.min(...days.filter(fin))) continue;
        for (const q of arr(ex.quotes)) {
          if (!fin(q.mid_iv)) continue;
          if (useD) { if (!fin(q.delta)) continue; qx.push(q.cp === 'C' ? q.delta : q.delta + 1); }
          else { if (!fin(q.k)) continue; qx.push(Math.exp(q.k)); }
          qy.push(ex.days); qz.push(q.mid_iv * 100);
        }
      }
      traces.push({ type: 'scatter3d', mode: 'markers', x: qx, y: qy, z: qz, name: 'quotes (mid IV)',
        marker: { size: 2.2, color: t.s[1], opacity: 0.85 }, hovertemplate: 'quote mid IV %{z:.1f}%<extra></extra>' });
    }
    const ax = (title, extra) => V.merge({
      title: { text: title, font: { color: t.text2, size: 11 } }, gridcolor: t.grid, linecolor: t.axis, zerolinecolor: t.axis,
      showbackground: true, backgroundcolor: t.surface, tickfont: { color: t.text2, size: 10 }, showspikes: false,
    }, extra || {});
    // narrow delta view: no x title (it collided with the colorbar); the 25Δp / ATM / 25Δc ticks say it
    const xAxis = useD
      ? ax(narrow ? '' : 'Forward delta (puts ← → calls)', { autorange: 'reversed', tickvals: [0.95, 0.9, 0.75, 0.5, 0.25, 0.1, 0.05], ticktext: ['5Δp', '10Δp', '25Δp', 'ATM', '25Δc', '10Δc', '5Δc'] })
      : ax('Moneyness K/F (log scale)', { type: 'log', tickvals: SURF_TICKS, ticktext: SURF_TICKS.map(String) });
    const yAxis = vs.surfLog
      ? ax('Days to expiry', { type: 'log', tickvals: [1, 2, 7, 14, 30, 60, 90, 180, 365], ticktext: ['1', '2', '7', '14', '30', '60', '90', '180', '365'] })
      : ax('Days to expiry');
    V.plot(host, traces, V.layout({
      margin: { l: 0, r: 0, t: 0, b: 0 }, showlegend: false, hovermode: 'closest',
      scene: {
        xaxis: xAxis, yaxis: yAxis, zaxis: ax('Implied vol (%)'),
        // looking from the short-dated side: strikes run left (puts) to right (calls), maturity recedes
        // the delta view sits higher (eye z ~1.3) so a front-end event ridge does not hide the back rows
        camera: useD
          ? (narrow ? { eye: { x: 0.4, y: -2.55, z: 1.4 }, center: { x: 0, y: 0, z: -0.05 } } : { eye: { x: 0.5, y: -1.85, z: 1.3 }, center: { x: 0, y: 0, z: -0.15 } })
          : (narrow ? { eye: { x: 0.75, y: -2.45, z: 1.05 }, center: { x: 0, y: 0, z: -0.2 } } : { eye: { x: 0.55, y: -2.0, z: 0.8 }, center: { x: 0, y: 0, z: -0.15 } }),
        aspectmode: 'manual', aspectratio: { x: 1.3, y: 1.35, z: 0.72 }, bgcolor: t.surface, dragmode: 'turntable',
      },
    }), { displayModeBar: true, modeBarButtons: [['resetCameraDefault3d', 'toImage']], displaylogo: false, scrollZoom: false });
  }

  /* ------------------------------------------------------------ smile */
  function sectionSmile(a, vs, later) {
    const exs = arr(a.expiries);
    if (!exs.length) return sectionShell('smile', 'Smile', 'svi', null, null, h('div', { class: 'section-error' }, 'No expiries in this snapshot.'));
    if (!fin(vs.smileIdx) || !exs[vs.smileIdx]) vs.smileIdx = Math.max(0, nearestIdx(exs, (e) => e.days, 30));
    if (!vs.smileX) vs.smileX = 'hl';
    if (vs.smileVenue === undefined) vs.smileVenue = true;
    if (vs.smileCross === undefined) vs.smileCross = true;
    const host = h('div', { class: 'chart tall' });
    const stats = h('div', { class: 'slice-stats' });
    const tvHost = h('div');
    const hasCross = exs.some((e) => arr(e.cross).length);
    const draw = () => {
      drawSmile(host, a, vs);
      stats.replaceChildren(...sliceStats(a, exs[vs.smileIdx]));
      tvHost.replaceChildren(quotesTable(exs[vs.smileIdx]));
    };
    later.push({ host, draw });
    const controls = [
      select(exs.map((e, i) => [i, expLabel(e)]), vs.smileIdx, (v) => { vs.smileIdx = +v; draw(); }, 'Expiry'),
      seg([['hl', 'HL strike'], ['venue', 'Venue strike'], ['k', 'ln(K/F)'], ['delta', 'Delta']], vs.smileX, (v) => { vs.smileX = v; draw(); }, 'Smile x-axis'),
      check('Venue IV', vs.smileVenue, (v) => { vs.smileVenue = v; draw(); }),
      hasCross ? check('Cross-venue', vs.smileCross, (v) => { vs.smileCross = v; draw(); }) : null,
    ];
    return sectionShell('smile', 'Smile by expiry', 'svi',
      'Bars span the bid-to-ask implied vol of each OTM option (puts below the forward, calls above); dots are mids; the line is the SVI fit. Wide bars = low confidence. The published ATM, RR and BF are read off the quotes where quotes bracket them and the curve strays from them, so they can differ slightly from the line (compare SVI ATM and market ATM below).',
      controls, host, stats, tvHost);
  }

  function smileXOf(mode, q, a) {
    if (mode === 'hl') return q.K_hl;
    if (mode === 'venue') return q.K;
    if (mode === 'k') return q.k;
    if (mode === 'delta') return fin(q.delta) ? (q.cp === 'C' ? q.delta : q.delta + 1) : null;
    return null;
  }

  function drawSmile(host, a, vs) {
    const t = V.theme();
    const ex = arr(a.expiries)[vs.smileIdx];
    const mode = vs.smileX;
    const qs = arr(ex.quotes).filter((q) => fin(q.mid_iv));
    const traces = [];
    const mk = (cp, name, symbol) => {
      const sub = qs.filter((q) => q.cp === cp && fin(smileXOf(mode, q, a)));
      if (!sub.length) return;
      traces.push({
        type: 'scatter', mode: 'markers', name, x: sub.map((q) => smileXOf(mode, q, a)), y: sub.map((q) => q.mid_iv * 100),
        error_y: { type: 'data', symmetric: false, array: sub.map((q) => (fin(q.ask_iv) ? (q.ask_iv - q.mid_iv) * 100 : 0)),
          arrayminus: sub.map((q) => (fin(q.bid_iv) ? (q.mid_iv - q.bid_iv) * 100 : 0)), color: V.wash(t.s[0], 0.55), thickness: 1.5, width: 0 },
        marker: { symbol, size: 8, color: t.s[0], line: { color: t.surface, width: 1.5 } },
        customdata: sub.map((q) => [q.cp, price(q.K), price(q.K_hl), price(q.bid), price(q.ask), pct(q.bid_iv), pct(q.ask_iv), fin(q.delta) ? q.delta.toFixed(3) : DASH,
          fin(q.vega) ? q.vega.toPrecision(3) : DASH, compact(q.oi), compact(q.volume)]),
        hovertemplate: '<b>%{customdata[0]} K %{customdata[1]}</b> (HL %{customdata[2]})<br>mid IV %{y:.2f}%  [%{customdata[5]} / %{customdata[6]}]<br>bid %{customdata[3]}  ask %{customdata[4]}<br>Δ %{customdata[7]}  vega/pt %{customdata[8]}<br>OI %{customdata[9]}  vol %{customdata[10]}<extra></extra>',
      });
    };
    mk('P', 'OTM puts (mid, bid–ask)', 'circle');
    mk('C', 'OTM calls (mid, bid–ask)', 'diamond');
    const f = ex.fit;
    if (f && arr(f.iv).length) {
      const fx = mode === 'hl' ? f.K_hl : mode === 'venue' ? f.K : mode === 'k' ? f.k : f.delta;
      if (arr(fx).length === f.iv.length) {
        traces.push({ type: 'scatter', mode: 'lines', name: 'SVI fit', x: fx, y: f.iv.map((v) => (fin(v) ? v * 100 : null)),
          line: { color: t.s[1], width: 2, shape: 'spline' }, hovertemplate: 'SVI %{y:.2f}%<extra></extra>' });
      }
    }
    if (vs.smileVenue) {
      const sub = qs.filter((q) => fin(q.venue_iv) && fin(smileXOf(mode, q, a)));
      if (sub.length) {
        traces.push({ type: 'scatter', mode: 'markers', name: `${(a.venue && a.venue.name) || 'venue'} IV`, x: sub.map((q) => smileXOf(mode, q, a)),
          y: sub.map((q) => q.venue_iv * 100), marker: { size: 6, color: t.muted, symbol: 'x-thin', line: { color: t.muted, width: 1.5 } },
          hovertemplate: 'venue IV %{y:.2f}%<extra></extra>' });
      }
    }
    if (vs.smileCross && arr(ex.cross).length) {
      const byV = {};
      for (const c of ex.cross) (byV[c.venue || 'other'] = byV[c.venue || 'other'] || []).push(c);
      Object.entries(byV).forEach(([venue, list]) => {
        const xs = list.map((c) => {
          if (mode === 'hl') return c.K_hl;
          if (mode === 'venue') return c.K;
          if (mode === 'k') return fin(c.K) && fin(ex.forward) ? Math.log(c.K / ex.forward) : null;
          if (fin(c.K) && fin(c.iv) && fin(ex.forward) && fin(ex.T)) return G.greeks(ex.forward, c.K, ex.T, c.iv, 0, 0, 'C').delta;
          return null;
        });
        traces.push({ type: 'scatter', mode: 'markers', name: `${venue} IV (cross-check)`, x: xs, y: list.map((c) => (fin(c.iv) ? c.iv * 100 : null)),
          marker: { size: 8, symbol: 'triangle-up', color: t.s[2], line: { color: t.surface, width: 1.5 } }, hovertemplate: venue + ' IV %{y:.2f}%<extra></extra>' });
      });
    }
    // y range: mids + fit, widened to show the bid/ask bars (so a thin, wide chain
    // shows how wide it is), but capped so a few absurd wing quotes cannot flatten the smile
    const ys = qs.map((q) => q.mid_iv * 100).concat(arr(f && f.iv).filter(fin).map((v) => v * 100));
    let yr = null;
    if (ys.length) {
      const q = (list, p) => { const s = list.slice().sort((x, y) => x - y); return s[Math.floor(p * (s.length - 1))]; };
      const loM = q(ys, 0), hiM = q(ys, 0.98), span = Math.max(4, hiM - loM);
      const bids = qs.map((x) => x.bid_iv).filter(fin).map((v) => v * 100), asks = qs.map((x) => x.ask_iv).filter(fin).map((v) => v * 100);
      const lo = Math.max(loM - span, bids.length ? Math.min(loM, q(bids, 0.02)) : loM);
      const hi = Math.min(hiM + span, asks.length ? Math.max(hiM, q(asks, 0.98)) : hiM);
      const pad = Math.max(1.5, 0.08 * (hi - lo));
      yr = [Math.max(0, lo - pad), hi + pad];
    }
    const shapes = [], anns = [];
    const ratio = fin(a.ratio) ? a.ratio : 1;
    const hlMid = a.hl && a.hl.mid;
    const fwdX = mode === 'hl' ? ex.forward_hl : mode === 'venue' ? ex.forward : mode === 'k' ? 0 : 0.5;
    if (fin(fwdX)) { const r = V.refLine('x', fwdX, mode === 'delta' ? 'ATM' : 'forward', { anchor: 'right' }); shapes.push(r.shape); anns.push(r.ann); }
    if (fin(hlMid) && mode !== 'delta') {
      const hx = mode === 'hl' ? hlMid : mode === 'venue' ? hlMid / ratio : Math.log(hlMid / ratio / ex.forward);
      if (fin(hx) && Math.abs(hx - fwdX) > 1e-9) { const r = V.refLine('x', hx, 'HL now', { pos: 0.9 }); shapes.push(r.shape); anns.push(r.ann); }
    }
    const xTitle = { hl: 'Strike in Hyperliquid frame (USD)', venue: `Strike, ${(a.venue && a.venue.symbol) || 'venue'} (USD)`, k: 'Log-moneyness ln(K/F)', delta: 'Call delta (puts ← → calls)' }[mode];
    const xaxis = { title: { text: xTitle }, showspikes: false };
    if (mode === 'delta') Object.assign(xaxis, { zeroline: false, autorange: 'reversed', tickvals: [0.95, 0.9, 0.75, 0.5, 0.25, 0.1, 0.05], ticktext: ['5Δp', '10Δp', '25Δp', 'ATM', '25Δc', '10Δc', '5Δc'] });
    V.plot(host, traces, V.layout({
      hovermode: 'closest', margin: { t: 30 },
      xaxis, yaxis: { title: { text: 'Implied vol (%)' }, range: yr, showspikes: false }, shapes, annotations: anns,
    }));
  }

  function sliceStats(a, ex) {
    const b = (label, value, key) => h('span', null, label, key ? tip(key, label) : null, ' ', h('b', null, value));
    const arb = ex.arb || {};
    const flag = (okv, good, bad) => (okv === true ? h('b', { class: 'flag-ok' }, good) : okv === false ? h('b', { class: 'flag-bad' }, bad) : h('b', null, DASH));
    const p = ex.svi;
    return [
      b('Forward', `${usd(ex.forward)} (HL ${usd(ex.forward_hl)})`),
      b('DF', fin(ex.df) ? ex.df.toFixed(5) : DASH),
      b('Rate', fin(ex.r_implied) ? pct(ex.r_implied, 2) : DASH),
      b('Fwd method', ex.fwd_method || DASH),
      b('ATM', pct(ex.atm_iv), 'atm'),
      fin(ex.atm_iv_svi) ? b('SVI ATM', pct(ex.atm_iv_svi, 2), 'atm_svi') : null,
      fin(ex.atm_iv_mkt) ? b('Market ATM', pct(ex.atm_iv_mkt, 2) + (fin(ex.atm_half_spread) ? ` ± ${(ex.atm_half_spread * 100).toFixed(2)} pts` : ''), 'atm_mkt') : null,
      ex.pillar_source ? b('Pillars from', pillarSources(ex.pillar_source), 'pillar_source') : null,
      b('RR25', volpts(ex.rr25), 'rr25'), b('BF25', volpts(ex.bf25), 'bf25'),
      b('RR10', volpts(ex.rr10), 'rr10'), b('BF10', volpts(ex.bf10), 'bf10'),
      b('Skew slope', fin(ex.skew_slope) ? ex.skew_slope.toFixed(3) : DASH, 'skew_slope'),
      b('Straddle', `${usd(ex.straddle)}${a.venue && a.venue.symbol && fin(a.ratio) && Math.abs(a.ratio - 1) > 0.01 ? ` (${a.venue.symbol}) ≈ ${usd(ex.straddle * a.ratio)} HL` : ''}`, 'straddle'),
      b('Implied move', fin(ex.implied_move_pct) ? '±' + pct(ex.implied_move_pct, 2) : DASH, 'front_move'),
      b('Fit RMSE', fin(ex.fit_rmse_volpts) ? ex.fit_rmse_volpts.toFixed(2) + ' pts' : DASH, 'fit_rmse'),
      b('Quotes', fin(ex.n_quotes) ? String(ex.n_quotes) : String(arr(ex.quotes).length)),
      h('span', null, 'Butterfly', tip('butterfly_arb'), ' ', flag(arb.butterfly_ok, 'no arb', 'arb!'), fin(arb.min_g) ? ` (min g ${arb.min_g.toPrecision(2)})` : ''),
      h('span', null, 'Calendar', tip('calendar_arb'), ' ', flag(arb.calendar_ok, 'no arb', 'arb!')),
      p ? b('SVI', `a ${sci(p.a, 3)} b ${sci(p.b, 3)} ρ ${sci(p.rho, 3)} m ${sci(p.m, 3)} σ ${sci(p.sigma, 3)}`, 'svi') : null,
    ].filter(Boolean);
  }

  /** {atm_iv: 'fit'|'market', iv25c: ...} -> 'ATM quotes · 25Δ SVI · 10Δ mixed'. */
  function pillarSources(src) {
    const one = (keys) => {
      const v = keys.map((k) => src[k]).filter(Boolean);
      if (!v.length) return DASH;
      if (v.every((x) => x === 'market')) return 'quotes';
      if (v.every((x) => x === 'fit')) return 'SVI';
      return 'mixed';
    };
    return `ATM ${one(['atm_iv'])} · 25Δ ${one(['iv25c', 'iv25p'])} · 10Δ ${one(['iv10c', 'iv10p'])}`;
  }

  function quotesTable(ex) {
    const qs = arr(ex.quotes);
    return tableView(`Show the ${qs.length} quotes for ${ex.expiry} as a table`,
      ['Type', 'Strike', 'Strike (HL)', 'Bid', 'Ask', 'Bid IV', 'Mid IV', 'Ask IV', 'Venue IV', 'Delta', 'Vega/pt', 'OI', 'Volume'],
      () => qs.map((q) => [q.cp || DASH, price(q.K), price(q.K_hl), price(q.bid), price(q.ask), pct(q.bid_iv, 2), pct(q.mid_iv, 2), pct(q.ask_iv, 2),
        pct(q.venue_iv, 2), fin(q.delta) ? q.delta.toFixed(3) : DASH, sci(q.vega, 3), compact(q.oi), compact(q.volume)]));
  }

  /* ------------------------------------------------------------- term */
  function sectionTerm(a, later) {
    const term = a.term || {};
    const days = arr(term.days);
    if (!days.length) return sectionShell('term', 'Term structure', 'fwd_vol', null, null, h('div', { class: 'section-error' }, 'No term structure in this snapshot.'));
    const c1 = h('div', { class: 'chart' }), c2 = h('div', { class: 'chart' }), c3 = h('div', { class: 'chart' }), c4 = h('div', { class: 'chart' });
    later.push({ host: c1, draw: () => drawTermVol(c1, a) });
    later.push({ host: c2, draw: () => drawTermSkew(c2, a) });
    later.push({ host: c3, draw: () => drawTermMove(c3, a) });
    later.push({ host: c4, draw: () => drawTermCarry(c4, a) });
    const evs = arr(a.events);
    const ttl = (txt, key, sub) => [h('div', { class: 'chart-title' }, txt, key ? tip(key) : null), h('div', { class: 'chart-sub' }, sub)];
    const T = term.T || [];
    return sectionShell('term', 'Term structure', null,
      'How vol, skew, the priced move and carry change with maturity. A forward-vol spike between two expiries isolates an event (earnings, macro) the market is pricing.',
      null,
      h('div', { class: 'grid-2' },
        h('div', null, ...ttl('ATM vol and forward vol', 'fwd_vol', 'Forward vol is the vol priced between consecutive expiries (steps). Shaded windows are detected events.'), c1),
        h('div', null, ...ttl('Skew and wings by expiry', 'rr25', '25Δ risk reversal (call − put) and 25Δ butterfly, vol points.'), c2),
        h('div', null, ...ttl('Implied move to each expiry', 'front_move', 'ATM straddle / forward: the market’s expected absolute move (±). Orange bars close a detected event window.'), c3),
        h('div', null, ...ttl('Carry: options-implied vs Hyperliquid funding', 'carry', 'Annualized ln(F/S)/T from each expiry’s forward (crypto: Deribit’s forward; US names: the put-call-parity forward, i.e. r − q as priced). Hidden under 7 days, where close-time noise dominates.'), c4)),
      evs.length ? h('div', { class: 'notes' }, evs.map((e) => h('div', { class: 'note info' }, h('span', { class: 'ico' }, 'i'),
        `Event window ${e.from} → ${e.to}: forward vol ${pct(e.fwd_vol, 0)}, implied event move ±${pct(e.implied_move_pct, 1)} (1 sd).`))) : null,
      tableView('Show the term structure as a table', ['Days', 'T (y)', 'ATM IV', 'Fwd vol', 'RR25', 'BF25', 'Implied move', 'Carry', 'Event'],
        () => days.map((d, i) => [fin(d) ? d.toFixed(2) : DASH, fin(T[i]) ? T[i].toFixed(4) : DASH, pct(arr(term.atm_iv)[i]), pct(arr(term.fwd_vol)[i]),
          volpts(arr(term.rr25)[i]), volpts(arr(term.bf25)[i]), pct(arr(term.implied_move_pct)[i], 2), pct(arr(term.carry)[i], 2), arr(term.event)[i] ? 'yes' : ''])));
  }

  function daysAxis(days) {
    const pos = days.filter((d) => fin(d) && d > 0);
    const lo = Math.max(0.2, Math.min(...pos) * 0.75), hi = Math.max(...pos) * 1.15;
    const ticks = [0.5, 1, 2, 3, 5, 7, 14, 30, 60, 90, 180, 365, 730].filter((v) => v >= lo && v <= hi);
    return { type: 'log', range: [Math.log10(lo), Math.log10(hi)], tickvals: ticks, ticktext: ticks.map((v) => v + 'd'), title: { text: 'Days to expiry (log scale)' } };
  }

  function drawTermVol(el, a) {
    const t = V.theme();
    const term = a.term;
    const days = arr(term.days), atm = arr(term.atm_iv), fwd = arr(term.fwd_vol);
    const xa = daysAxis(days);
    const fx = [], fy = [];
    days.forEach((d, i) => {
      if (!fin(fwd[i])) return;
      const x0 = i === 0 ? Math.pow(10, xa.range[0]) : days[i - 1];
      fx.push(x0, d, null); fy.push(fwd[i] * 100, fwd[i] * 100, null);
    });
    const traces = [
      { type: 'scatter', mode: 'lines', name: 'Forward vol', x: fx, y: fy, line: { color: t.s[1], width: 2 }, connectgaps: false, hovertemplate: 'fwd %{y:.1f}%<extra></extra>' },
      { type: 'scatter', mode: 'lines+markers', name: 'ATM IV', x: days, y: atm.map((v) => (fin(v) ? v * 100 : null)),
        line: { color: t.s[0], width: 2 }, marker: { size: 7, color: t.s[0], line: { color: t.surface, width: 2 } }, hovertemplate: 'ATM %{y:.1f}%<extra></extra>' },
    ];
    if (a.cm30 && fin(a.cm30.atm_iv)) {
      traces.push({ type: 'scatter', mode: 'markers', name: '30d constant maturity', x: [30], y: [a.cm30.atm_iv * 100],
        marker: { size: 12, symbol: 'star', color: t.s[0], line: { color: t.surface, width: 1.5 } }, hovertemplate: '30d CM %{y:.1f}%<extra></extra>' });
    }
    const shapes = [], anns = [];
    const exs = arr(a.expiries);
    const dOf = (date) => { const e = exs.find((x) => x.expiry === date); return e ? e.days : null; };
    for (const ev of arr(a.events)) {
      const d1 = dOf(ev.to);
      let d0 = dOf(ev.from);
      if (!fin(d1)) continue;
      if (!fin(d0)) d0 = Math.pow(10, xa.range[0]);
      shapes.push({ type: 'rect', xref: 'x', yref: 'paper', x0: d0, x1: d1, y0: 0, y1: 1, fillcolor: V.wash(t.s[1], 0.12), line: { width: 0 }, layer: 'below' });
      anns.push({ x: Math.log10(Math.sqrt(d0 * d1)), xref: 'x', y: 1, yref: 'paper', yanchor: 'bottom', showarrow: false,
        text: `event ±${pct(ev.implied_move_pct, 1)}`, font: { size: 11, color: t.text2 } });
    }
    V.plot(el, traces, V.layout({ margin: { t: 34 }, xaxis: xa, yaxis: { title: { text: 'Annualized vol (%)' } }, shapes, annotations: anns, legend: { y: 1.08 } }));
  }

  function drawTermSkew(el, a) {
    const t = V.theme();
    const term = a.term;
    const days = arr(term.days);
    V.plot(el, [
      { type: 'scatter', mode: 'lines+markers', name: 'RR 25Δ', x: days, y: arr(term.rr25).map((v) => (fin(v) ? v * 100 : null)),
        line: { color: t.s[2], width: 2 }, marker: { size: 7, color: t.s[2], line: { color: t.surface, width: 2 } }, hovertemplate: 'RR25 %{y:+.2f}<extra></extra>' },
      { type: 'scatter', mode: 'lines+markers', name: 'BF 25Δ', x: days, y: arr(term.bf25).map((v) => (fin(v) ? v * 100 : null)),
        line: { color: t.s[3], width: 2 }, marker: { size: 7, color: t.s[3], line: { color: t.surface, width: 2 } }, hovertemplate: 'BF25 %{y:+.2f}<extra></extra>' },
    ], V.layout({ margin: { t: 34 }, xaxis: daysAxis(days), yaxis: { title: { text: 'Vol points' }, zeroline: true, zerolinewidth: 1.5 }, legend: { y: 1.08 } }));
  }

  function drawTermMove(el, a) {
    const t = V.theme();
    const exs = arr(a.expiries).filter((e) => fin(e.implied_move_pct));
    const x = exs.map((e) => e.expiry), y = exs.map((e) => e.implied_move_pct * 100);
    const n = exs.length;
    const i30 = nearestIdx(exs, (e) => e.days, 30);
    const labelIdx = new Set(n <= 10 ? exs.map((_, i) => i) : [0, i30, n - 1].concat(exs.map((e, i) => (e.event ? i : -1)).filter((i) => i >= 0)));
    V.plot(el, [{
      type: 'bar', x, y, marker: { color: exs.map((e) => (e.event ? t.s[1] : t.s[0])), line: { width: 0 } },
      width: 0.55, text: y.map((v, i) => (labelIdx.has(i) ? '±' + v.toFixed(1) + '%' : '')), textposition: 'outside', cliponaxis: false,
      textfont: { size: 10.5, color: t.text2 }, customdata: exs.map((e) => [fin(e.days) ? e.days.toFixed(1) : '?', usd(e.straddle)]),
      hovertemplate: '%{x} (%{customdata[0]}d)<br>±%{y:.2f}%  · straddle %{customdata[1]}<extra></extra>', showlegend: false,
    }], V.layout({ margin: { t: 34 }, hovermode: 'closest', bargap: 0.35, xaxis: { type: 'category', title: { text: 'Expiry' }, tickangle: -45 },
      yaxis: { title: { text: 'Expected move (±%)' }, rangemode: 'tozero' } }));
  }

  function drawTermCarry(el, a) {
    const t = V.theme();
    const term = a.term;
    const days = arr(term.days), carry = arr(term.carry);
    const shapes = [], anns = [];
    const f = a.hl && a.hl.funding_ann;
    if (fin(f)) { const r = V.refLine('y', f * 100, `HL funding ${spct(f, 1)}/yr`, { orient: 'h' }); shapes.push(r.shape); anns.push(r.ann); }
    const ys = carry.map((v) => (fin(v) ? v * 100 : null));
    const all = ys.filter(fin).concat(fin(f) ? [f * 100] : []);
    const lo = Math.min(0, ...all), hi = Math.max(0, ...all);
    V.plot(el, [{ type: 'scatter', mode: 'lines+markers', name: 'Options-implied carry', x: days, y: ys, line: { color: t.s[0], width: 2 },
      marker: { size: 7, color: t.s[0], line: { color: t.surface, width: 2 } }, hovertemplate: 'carry %{y:.2f}%/yr<extra></extra>', showlegend: false }],
    V.layout({ margin: { t: 20 }, xaxis: daysAxis(days), yaxis: { title: { text: '% per year' }, range: [lo - 0.15 * (hi - lo + 1), hi + 0.2 * (hi - lo + 1)] }, shapes, annotations: anns }));
  }

  /* ---------------------------------------------------------- density */
  function sectionDensity(a, vs, later) {
    const exs = arr(a.expiries);
    const withD = exs.map((e, i) => [e, i]).filter(([e]) => e.density && arr(e.density.pdf).length);
    if (!withD.length) return sectionShell('density', 'Risk-neutral density', 'density', null, null, h('div', { class: 'section-error' }, 'No densities in this snapshot.'));
    if (!fin(vs.densIdx) || !exs[vs.densIdx] || !exs[vs.densIdx].density) vs.densIdx = withD[nearestIdx(withD, ([e]) => e.days, 30)][1];
    if (!vs.densX) vs.densX = 'hl';
    const host = h('div', { class: 'chart tall' });
    const side = h('div');
    const draw = () => { drawDensity(host, a, exs[vs.densIdx], vs.densX); side.replaceChildren(probTable(a, exs[vs.densIdx])); };
    later.push({ host, draw });
    const venueSym = (a.venue && a.venue.symbol) || 'venue';
    return sectionShell('density', 'Risk-neutral density and probabilities', 'density',
      'The distribution of the price at expiry implied by option prices (second derivative of call prices in strike). Risk-neutral: it bakes in risk premia, so downside tails are fatter than real-world odds. Shown in Hyperliquid price terms (venue strikes × the frame ratio) or on the venue’s own price axis.',
      [select(withD.map(([e, i]) => [i, expLabel(e)]), vs.densIdx, (v) => { vs.densIdx = +v; draw(); }, 'Expiry'),
        seg([['hl', 'HL price'], ['venue', `${venueSym} price`]], vs.densX, (v) => { vs.densX = v; draw(); }, 'Density price axis')],
      h('div', { class: 'split' }, host, side));
  }

  function drawDensity(host, a, ex, frame) {
    const t = V.theme();
    const d = ex.density;
    const onVenue = frame === 'venue';
    const ratio = fin(a.ratio) && a.ratio > 0 ? a.ratio : 1;
    const K = arr(d.K);
    const Kh = onVenue ? K : (arr(d.K_hl).length === K.length ? d.K_hl : K.map((k) => k * ratio));
    const fx = onVenue ? 1 / ratio : 1;            // HL-frame levels -> this axis
    const pdf = arr(d.pdf), cdf = arr(d.cdf);
    let i0 = 0, i1 = K.length - 1;
    if (cdf.length === K.length) {
      while (i0 < K.length - 1 && fin(cdf[i0]) && cdf[i0] < 0.003) i0++;
      while (i1 > 0 && fin(cdf[i1]) && cdf[i1] > 0.997) i1--;
      i0 = Math.max(0, i0 - 1); i1 = Math.min(K.length - 1, i1 + 1);
    }
    const xs = [], ys = [], cd = [];
    for (let i = i0; i <= i1; i++) {
      if (!fin(Kh[i]) || !fin(pdf[i]) || !fin(K[i])) continue;
      xs.push(Kh[i]); ys.push(pdf[i] * K[i]);       // = probability per 1% price bucket, in %
      cd.push([pct(cdf[i], 1), pct(fin(cdf[i]) ? 1 - cdf[i] : NaN, 1)]);
    }
    const traces = [];
    const pr = arr(a.probabilities).find((p) => p.expiry === ex.expiry);
    if (pr && arr(pr.range1sd_hl).length === 2 && fin(pr.range1sd_hl[0])) {
      const [lo, hi] = pr.range1sd_hl.map((v) => v * fx);
      const sx = [], sy = [];
      xs.forEach((x, i) => { if (x >= lo && x <= hi) { sx.push(x); sy.push(ys[i]); } });
      traces.push({ type: 'scatter', mode: 'lines', name: `1-sd range ${usd(lo)}–${usd(hi)}`, x: sx, y: sy, fill: 'tozeroy',
        fillcolor: V.wash(t.s[0], 0.18), line: { width: 0 }, hoverinfo: 'skip' });
    }
    // lognormal comparison at the ATM vol: density per 1% bucket = phi(z)/(s) * 1, z=(ln(K/F)+s^2/2)/s
    if (fin(ex.atm_iv) && fin(ex.T) && fin(ex.forward)) {
      const s = ex.atm_iv * Math.sqrt(ex.T);
      const toVenue = onVenue ? 1 : ratio;
      traces.push({ type: 'scatter', mode: 'lines', name: 'Lognormal at ATM vol (no skew)', x: xs,
        y: xs.map((x) => { const k = Math.log(x / toVenue / ex.forward); const z = (k + s * s / 2) / s; return Math.exp(-0.5 * z * z) / (Math.sqrt(2 * Math.PI) * s); }),
        line: { color: t.muted, width: 1.5 }, hovertemplate: 'lognormal %{y:.2f}%<extra></extra>' });
    }
    traces.push({ type: 'scatter', mode: 'lines', name: 'Implied density (SVI)', x: xs, y: ys, customdata: cd, line: { color: t.s[0], width: 2.2 },
      hovertemplate: '%{y:.2f}% per 1%  ·  P(below) %{customdata[0]}, P(above) %{customdata[1]}<extra></extra>' });
    const shapes = [], anns = [];
    const hl = a.hl && a.hl.mid;
    const now = fin(hl) ? hl * fx : NaN;
    if (fin(now)) { const r = V.refLine('x', now, onVenue ? `HL now ÷ ratio ${usd(now)}` : `HL now ${usd(now)}`); shapes.push(r.shape); anns.push(r.ann); }
    const fwd = onVenue ? ex.forward : ex.forward_hl;
    if (fin(fwd) && (!fin(now) || Math.abs(fwd / now - 1) > 0.004)) {
      const r = V.refLine('x', fwd, 'forward', { anchor: 'right', pos: 0.92 }); shapes.push(r.shape); anns.push(r.ann);
    }
    const venueSym = (a.venue && a.venue.symbol) || 'venue';
    V.plot(host, traces, V.layout({
      margin: { t: 30 }, xaxis: { title: { text: onVenue ? `Price at expiry ${ex.expiry}, ${venueSym} (USD)` : `Price at expiry ${ex.expiry}, Hyperliquid frame (USD)` } },
      yaxis: { title: { text: 'Probability per 1% price bucket (%)' }, rangemode: 'tozero' }, shapes, annotations: anns, legend: { y: 1.02 },
    }));
  }

  function probTable(a, ex) {
    const pr = arr(a.probabilities).find((p) => p.expiry === ex.expiry);
    if (!pr) return h('div', { class: 'muted' }, 'No probability table for this expiry.');
    const r = arr(pr.range1sd_hl);
    const levels = arr(pr.levels);
    return h('div', null,
      h('div', { class: 'chart-title' }, `Probabilities by ${ex.expiry}`, tip('density')),
      h('div', { class: 'chart-sub' }, `1-sd range (68%, lognormal approx.): ${usd(r[0])} – ${usd(r[1])}. Expected absolute move ±${pct(ex.implied_move_pct, 1)}.`),
      h('div', { class: 'table-wrap' }, h('table', { class: 'data compact' },
        h('thead', null, h('tr', null, h('th', { class: 'left' }, 'Move'), h('th', null, 'Level (HL)'), h('th', null, 'P(below)'), h('th', null, 'P(above)'),
          h('th', null, labelWithTip('P(touch)≈', 'prob_touch')))),
        h('tbody', null, levels.map((l) => h('tr', null,
          h('td', { class: 'left ' + signClass(l.pct) }, fin(l.pct) ? (l.pct > 0 ? '+' : '') + l.pct + '%' : DASH),
          h('td', null, usd(l.level_hl)), h('td', null, pct(l.p_below, 1)), h('td', null, pct(l.p_above, 1)), h('td', { class: 'faint' }, pct(l.p_touch_approx, 0))))))),
      h('div', { class: 'chart-sub', style: { marginTop: '8px' } }, 'Read "P(below) 14%" as: options are priced as if there were a 14% chance of finishing below that level, after adjusting for what traders pay to hedge it. Touch odds use the reflection approximation.'));
  }

  /* --------------------------------------------------------- realized */
  function sectionRealized(a, later) {
    const r = a.realized;
    if (!r) return sectionShell('realized', 'Realized vs implied', 'rv30', null, null, h('div', { class: 'section-error' }, 'No realized-vol data in this snapshot.'));
    const c1 = h('div', { class: 'chart' }), c2 = h('div', { class: 'chart' }), c3 = h('div', { class: 'chart' }), c4 = h('div', { class: 'chart short' });
    later.push({ host: c1, draw: () => drawRvSeries(c1, a) });
    later.push({ host: c2, draw: () => drawCone(c2, a) });
    later.push({ host: c3, draw: () => drawEstimators(c3, a) });
    later.push({ host: c4, draw: () => drawClose(c4, a) });
    const ttl = (txt, key, sub) => [h('div', { class: 'chart-title' }, txt, key ? tip(key) : null), h('div', { class: 'chart-sub' }, sub)];
    const cone = r.cone;
    return sectionShell('realized', 'Realized vs implied', 'vrp',
      `Realized vol from Hyperliquid candles (calendar days, √365), compared with what options imply. Orange: realized; blue: implied (as on the board). History: ${fin(r.history_days) ? r.history_days + ' days' : DASH}. Equity perps trade thinly on weekends, which dilutes calendar-day realized vol.`,
      null,
      h('div', { class: 'grid-2' },
        h('div', null, ...ttl('Rolling 30d realized vs today’s 30d implied', 'rv30', 'If implied sits above most of the realized history, options are expensive relative to what the asset has delivered.'), c1),
        h('div', null, ...ttl('Vol cone', 'rv_cone', 'Range of realized vol for each window over the history, today’s value, and the implied vol for the same horizon.'), c2),
        h('div', null, ...ttl('Realized-vol estimators (30d)', 'estimators', 'Range-based estimators use highs and lows; they are more efficient but sensitive to jumps and thin trading.'), c3),
        h('div', null, ...ttl('Hyperliquid daily close', null, 'The price path behind the realized numbers.'), c4)),
      cone ? tableView('Show the vol cone as a table', ['Window', 'Min', '25%', 'Median', '75%', 'Max', 'Current', 'Implied (term)'],
        () => arr(cone.windows).map((w, i) => [w + 'd', pct(arr(cone.min)[i]), pct(arr(cone.p25)[i]), pct(arr(cone.p50)[i]), pct(arr(cone.p75)[i]),
          pct(arr(cone.max)[i]), pct(arr(cone.current)[i]), pct(termVolAt(a, w))])) : null);
  }

  function drawRvSeries(el, a) {
    const t = V.theme();
    const s = a.realized.series;
    if (!s || !arr(s.t).length) { el.replaceChildren(h('div', { class: 'section-error' }, 'No realized series.')); return; }
    const shapes = [], anns = [];
    const iv = a.cm30 && a.cm30.atm_iv;
    if (fin(iv)) { const r = V.refLine('y', iv * 100, `ATM 30d implied ${pct(iv)}`, { orient: 'h' }); r.shape.line.color = t.s[0]; shapes.push(r.shape); anns.push(r.ann); }
    // site-wide colour code (as on the board): implied = blue s[0], realized = orange s[1]
    V.plot(el, [{ type: 'scatter', mode: 'lines', name: 'RV 30d', x: s.t, y: arr(s.rv30).map((v) => (fin(v) ? v * 100 : null)),
      line: { color: t.s[1], width: 2 }, connectgaps: false, hovertemplate: 'RV30 %{y:.1f}%<extra></extra>', showlegend: false }],
    V.layout({ margin: { t: 16 }, xaxis: { type: 'date', title: { text: '' } }, yaxis: { title: { text: 'Annualized vol (%)' }, rangemode: 'tozero' }, shapes, annotations: anns }));
  }

  function drawCone(el, a) {
    const t = V.theme();
    const c = a.realized.cone;
    if (!c || !arr(c.windows).length) { el.replaceChildren(h('div', { class: 'section-error' }, 'No vol cone (history too short?).')); return; }
    const x = arr(c.windows).map((w) => w + 'd');
    const p = (k) => arr(c[k]).map((v) => (fin(v) ? v * 100 : null));
    const imp = arr(c.windows).map((w) => { const v = termVolAt(a, w); return fin(v) ? v * 100 : null; });
    const traces = [
      { type: 'scatter', mode: 'lines', x, y: p('max'), line: { width: 0 }, hoverinfo: 'skip', showlegend: false },
      { type: 'scatter', mode: 'lines', name: 'min–max', x, y: p('min'), fill: 'tonexty', fillcolor: V.wash(t.s[1], 0.12), line: { width: 0 }, hovertemplate: 'min %{y:.1f}%<extra></extra>' },
      { type: 'scatter', mode: 'lines', x, y: p('p75'), line: { width: 0 }, hoverinfo: 'skip', showlegend: false },
      { type: 'scatter', mode: 'lines', name: '25–75%', x, y: p('p25'), fill: 'tonexty', fillcolor: V.wash(t.s[1], 0.26), line: { width: 0 }, hovertemplate: 'p25 %{y:.1f}%<extra></extra>' },
      { type: 'scatter', mode: 'lines', name: 'median', x, y: p('p50'), line: { color: t.muted, width: 1.5 }, hovertemplate: 'median %{y:.1f}%<extra></extra>' },
      { type: 'scatter', mode: 'lines+markers', name: 'current RV', x, y: p('current'), line: { color: t.s[1], width: 2 }, marker: { size: 8, color: t.s[1], line: { color: t.surface, width: 2 } }, hovertemplate: 'current %{y:.1f}%<extra></extra>' },
      { type: 'scatter', mode: 'lines+markers', name: 'implied ATM', x, y: imp, line: { color: t.s[0], width: 2 }, marker: { size: 8, symbol: 'diamond', color: t.s[0], line: { color: t.surface, width: 2 } }, hovertemplate: 'implied %{y:.1f}%<extra></extra>' },
    ];
    V.plot(el, traces, V.layout({ margin: { t: 34 }, xaxis: { type: 'category', title: { text: 'Window' } }, yaxis: { title: { text: 'Annualized vol (%)' }, rangemode: 'tozero' }, legend: { y: 1.08 } }));
  }

  function drawEstimators(el, a) {
    const t = V.theme();
    const r = a.realized;
    const e = r.estimators_30d || {};
    const rows = [['Close-to-close', e.close_close], ['Parkinson', e.parkinson], ['Garman–Klass', e.garman_klass], ['Rogers–Satchell', e.rogers_satchell],
      ['Yang–Zhang', e.yang_zhang], ['Hourly c-c (7d)', r.hourly_7d]];
    const shapes = [], anns = [];
    const iv = a.cm30 && a.cm30.atm_iv;
    if (fin(iv)) { const rl = V.refLine('x', iv * 100, `ATM 30d implied ${pct(iv)}`, { above: true }); rl.shape.line.color = t.s[0]; shapes.push(rl.shape); anns.push(rl.ann); }
    const xs = rows.map((x) => (fin(x[1]) ? x[1] * 100 : null));
    V.plot(el, [{ type: 'bar', orientation: 'h', y: rows.map((x) => x[0]), x: xs, width: 0.55, marker: { color: t.s[1], line: { width: 0 } },
      text: xs.map((v) => (fin(v) ? v.toFixed(1) + '%' : 'n/a')), textposition: 'outside', cliponaxis: false, textfont: { color: t.text2, size: 11 },
      hovertemplate: '%{y}: %{x:.2f}%<extra></extra>', showlegend: false }],
    V.layout({ margin: { l: 120, t: 30, r: 44 }, hovermode: 'closest', xaxis: { title: { text: 'Annualized vol (%)' }, rangemode: 'tozero' },
      yaxis: { type: 'category', autorange: 'reversed', showgrid: false, ticks: '' }, shapes, annotations: anns }));
  }

  function drawClose(el, a) {
    const t = V.theme();
    const s = a.realized.series;
    if (!s || !arr(s.t).length) { el.replaceChildren(h('div', { class: 'section-error' }, 'No price series.')); return; }
    V.plot(el, [{ type: 'scatter', mode: 'lines', x: s.t, y: arr(s.close), line: { color: t.text2, width: 1.6 },
      hovertemplate: '%{y:,.4~g}<extra></extra>', showlegend: false }],
    V.layout({ margin: { t: 10 }, xaxis: { type: 'date' }, yaxis: { title: { text: 'USD' }, rangemode: 'normal', autorange: true } }));
  }

  /* =========================================================== greeks */
  // [key, label, symbol, scale, unit] — display scaling of the DESIGN.md §4 units
  const GROWS = [
    ['price', 'Value', '', 1, 'USD per 1 unit'],
    ['delta', 'Delta', 'Δ', 1, 'per $1 of spot'],
    ['gamma', 'Gamma', 'Γ', 1, 'Δ per $1'],
    ['vega', 'Vega', 'ν', 1 / 100, 'USD per vol pt'],
    ['theta', 'Theta', 'Θ', 1 / 365, 'USD per day'],
    ['rho', 'Rho', 'ρ', 1 / 100, 'USD per 1% rate'],
    ['vanna', 'Vanna', '', 1 / 100, 'Δ per vol pt'],
    ['volga', 'Volga', '', 1 / 1e4, 'vega (USD/pt) per vol pt'],
    ['charm', 'Charm', '', 1 / 365, 'Δ per day'],
    ['veta', 'Veta', '', 1 / 36500, 'vega (USD/pt) per day'],
    ['speed', 'Speed', '', 1, 'Γ per $1'],
    ['zomma', 'Zomma', '', 1 / 100, 'Γ per vol pt'],
    ['color', 'Color', '', 1 / 365, 'Γ per day'],
    ['ultima', 'Ultima', '', 1 / 1e6, 'volga per vol pt'],
    ['dual_delta', 'Dual delta', '', 1, 'USD per $1 of strike'],
    ['dual_gamma', 'Dual gamma', '', 1, 'per $1 of strike, squared'],
    ['elasticity', 'Elasticity', 'λ', 1, '% per 1% of spot'],
    ['prob_itm', 'P(ITM)', '', 100, '% (risk-neutral)'],
    ['d1', 'd1', '', 1, ''],
    ['d2', 'd2', '', 1, ''],
  ];
  const GSCALE = Object.fromEntries(GROWS.map((r) => [r[0], r]));
  const STRATS = [['long_call', 'Long call'], ['long_put', 'Long put'], ['straddle', 'Long straddle'], ['strangle', 'Long 25Δ strangle'],
    ['risk_reversal', 'Long 25Δ risk reversal'], ['butterfly', 'Long call butterfly'], ['calendar', 'Long call calendar']];

  /** What "per 1 unit" means for this asset (the explorer prices in the Hyperliquid frame). */
  function unitNote(a) {
    const ven = a.venue || {};
    const proxy = fin(a.ratio) && Math.abs(a.ratio - 1) > 0.01;
    if (ven.name === 'cboe' && proxy) return `Per 1 unit of the Hyperliquid perp, strikes in the HL frame (one ${ven.symbol || 'ETF'} contract = 100 shares ≈ ${fin(a.ratio) ? (100 / a.ratio).toFixed(1) : '?'} HL units).`;
    if (ven.name === 'cboe') return 'Per 1 share (one US equity option contract = 100 shares).';
    return `Per 1 ${a.id || 'coin'} of underlying, in USD.`;
  }

  function rOf(ex) {
    if (fin(ex.df) && ex.df > 0 && fin(ex.T) && ex.T > 0) return -Math.log(ex.df) / ex.T;
    return fin(ex.r_implied) ? ex.r_implied : 0;
  }

  function bOf(a, ex) {
    const S = a.venue && a.venue.spot;
    if (fin(S) && S > 0 && fin(ex.forward) && ex.forward > 0 && fin(ex.T) && ex.T > 0) return Math.log(ex.forward / S) / ex.T;
    return rOf(ex);
  }

  function strikesOf(ex) {
    const ks = [...new Set(arr(ex.quotes).map((q) => q.K).filter(fin))].sort((x, y) => x - y);
    if (ks.length) return ks;
    return fin(ex.forward) ? [ex.forward] : [];
  }

  function snap(list, x) { return list.length ? list[nearestIdx(list, (v) => v, x)] : x; }

  /** 25-delta strike on the smile (fixed point with the strike-dependent vol), snapped to a listed strike. */
  function deltaStrike(ex, d, cp, list) {
    if (!fin(ex.forward) || !fin(ex.T)) return NaN;
    let K = ex.forward;
    for (let i = 0; i < 12; i++) {
      const s = smileVol(ex, K);
      const Kn = G.strikeFromDelta(cp === 'C' ? d : -d, ex.forward, ex.T, s, cp);
      if (!fin(Kn)) break;
      K = Kn;
    }
    return snap(list, K);
  }

  /*
   * Time to expiry for the Greeks explorer, measured from the build time (when the HL mid S was
   * taken), as the pipeline's greeks_atm does. ex.T runs from the venue's as_of, which for US
   * names off-hours is the last close (e.g. Friday 21:00Z): pairing that with today's spot
   * overstated T by up to ~2.5 days and badly mispriced short-dated gamma and theta.
   */
  const YEAR_MS = 365 * 86400e3;
  function tFromBuild(a, ex) {
    const te = V.parseTime(ex.expiry_ts), tb = V.parseTime(a.generated_at), ta = V.parseTime(a.as_of);
    if (te !== null && tb !== null) return (te - tb) / YEAR_MS;
    if (fin(ex.T) && tb !== null && ta !== null) return ex.T - Math.max(0, tb - ta) / YEAR_MS;
    return ex.T;
  }

  function sectionGreeks(a, vs, later) {
    const tOf = (e) => tFromBuild(a, e);
    const dOf = (e) => tOf(e) * 365;
    const exs = arr(a.expiries).filter((e) => fin(e.T) && e.T > 0 && fin(e.forward) && fin(tOf(e)) && tOf(e) > 1 / (365 * 24));
    if (!exs.length || !fin(a.hl && a.hl.mid)) {
      return sectionShell('greeks', 'Greeks explorer', 'delta', null, null, h('div', { class: 'section-error' }, 'Needs at least one expiry with a forward and a Hyperliquid price.'));
    }
    const allEx = arr(a.expiries);
    const gx = vs.gx || (vs.gx = {});
    if (!fin(gx.ei) || !allEx[gx.ei] || !exs.includes(allEx[gx.ei])) {
      const pref = a.greeks_atm && a.greeks_atm.expiry ? allEx.findIndex((e) => e.expiry === a.greeks_atm.expiry) : -1;
      gx.ei = pref >= 0 && exs.includes(allEx[pref]) ? pref : allEx.indexOf(exs[nearestIdx(exs, (e) => e.days, 30)]);
    }
    if (!gx.cp) gx.cp = 'C';
    if (!gx.greek) gx.greek = 'gamma';
    if (!gx.strat) gx.strat = 'straddle';
    gx.spot = gx.spot || 0; gx.dvol = gx.dvol || 0; gx.hdays = gx.hdays || 0;
    const ensureK = () => {
      const list = strikesOf(allEx[gx.ei]);
      if (!fin(gx.K) || !list.includes(gx.K)) gx.K = snap(list, allEx[gx.ei].forward);
      return list;
    };
    ensureK();

    const tableHost = h('div'), cashHost = h('div', { class: 'cash' }), inputsHost = h('div', { class: 'gx-inputs' });
    const curveHost = h('div', { class: 'chart' }), payoffHost = h('div', { class: 'chart' }), heatHost = h('div', { class: 'chart' });
    const posHost = h('div', { class: 'kpis', style: { marginTop: '10px' } }), stratNote = h('div', { class: 'chart-sub' });
    const heatTv = h('div');

    const strikeSel = h('div');
    const buildStrikeSel = () => {
      const list = ensureK();
      const ratio = fin(a.ratio) ? a.ratio : 1;
      strikeSel.replaceChildren(h('label', { class: 'field' }, h('span', null, 'Strike (venue → HL)'),
        select(list.map((k) => [k, `${price(k)} → ${price(k * ratio)}${Math.abs(k / allEx[gx.ei].forward - 1) < 0.004 ? ' (ATM)' : ''}`]), gx.K,
          (v) => { gx.K = +v; redraw(); }, 'Strike')));
    };
    let hSlider;
    const resetH = () => {
      const maxD = Math.max(0, dOf(allEx[gx.ei]) - 0.01);
      gx.hdays = Math.min(gx.hdays, maxD);
      hSlider.input.max = String(maxD.toFixed(2));
      hSlider.input.value = String(gx.hdays);
      hSlider.out.textContent = gx.hdays.toFixed(1) + ' d';
    };
    const controls = h('div', { class: 'gx-controls' },
      h('label', { class: 'field' }, h('span', null, 'Expiry'), select(exs.map((e) => [allEx.indexOf(e), expLabel(e, dOf(e))]), gx.ei, (v) => { gx.ei = +v; buildStrikeSel(); resetH(); redraw(); }, 'Expiry')),
      strikeSel,
      h('div', { class: 'field' }, h('span', null, 'Option'), seg([['C', 'Call'], ['P', 'Put']], gx.cp, (v) => { gx.cp = v; redraw(); }, 'Option type')),
      h('label', { class: 'field' }, h('span', null, 'Greek vs spot'), select(GROWS.filter((r) => !['d1', 'd2'].includes(r[0])).map((r) => [r[0], r[1]]), gx.greek, (v) => { gx.greek = v; redraw(); }, 'Greek to chart')),
      h('label', { class: 'field' }, h('span', null, 'Strategy'), select(STRATS, gx.strat, (v) => { gx.strat = v; redraw(); }, 'Strategy')),
      h('div', { class: 'field' }, h('span', null, 'Reset'), h('button', { type: 'button', class: 'btn', onclick: () => { gx.spot = 0; gx.dvol = 0; gx.hdays = 0; sS.input.value = '0'; sS.out.textContent = '+0.0%'; sV.input.value = '0'; sV.out.textContent = '+0.0 pts'; resetH(); redraw(); } }, 'Reset scenario')));
    const sS = slider('Spot shift', -30, 30, 0.5, gx.spot, (v) => (v >= 0 ? '+' : '−') + Math.abs(v).toFixed(1) + '%', (v) => { gx.spot = v; redraw(); });
    const sV = slider('Vol shift (parallel)', -20, 20, 0.5, gx.dvol, (v) => (v >= 0 ? '+' : '−') + Math.abs(v).toFixed(1) + ' pts', (v) => { gx.dvol = v; redraw(); });
    hSlider = slider('Days forward', 0, Math.max(0, dOf(allEx[gx.ei]) - 0.01).toFixed(2), 0.1, gx.hdays, (v) => v.toFixed(1) + ' d', (v) => { gx.hdays = v; redraw(); });
    buildStrikeSel();

    function ctx() {
      const ex = allEx[gx.ei];
      const S0 = a.hl.mid;
      const ratio = fin(a.ratio) ? a.ratio : 1;
      const r = rOf(ex), b = bOf(a, ex);
      const sig0 = smileVol(ex, gx.K);
      const S = S0 * (1 + gx.spot / 100);
      const T0 = tOf(ex);
      const T = Math.max(T0 - gx.hdays / 365, 1e-8);
      const sig = Math.max(0.005, sig0 + gx.dvol / 100);
      return { ex, S0, S, ratio, r, b, sig0, sig, T0, T, Khl: gx.K * ratio };
    }

    function redraw() {
      const c = ctx();
      try { drawGreekTable(c); } catch (e) { tableHost.replaceChildren(h('div', { class: 'section-error' }, 'Greeks table failed: ' + e.message)); }
      safe(() => drawGreekCurve(c), curveHost);
      safe(() => drawStrategy(c), payoffHost);
    }

    function drawGreekTable(c) {
      const gc = G.greeks(c.S, c.Khl, c.T, c.sig, c.r, c.b, 'C');
      const gp = G.greeks(c.S, c.Khl, c.T, c.sig, c.r, c.b, 'P');
      inputsHost.replaceChildren(
        h('span', null, 'S ', h('b', null, usd(c.S)), ' (HL)'),
        h('span', null, 'K ', h('b', null, usd(c.Khl)), ` (venue ${price(gx.K)})`),
        h('span', null, 'T ', h('b', null, (c.T * 365).toFixed(2) + 'd'),
          Math.abs(c.ex.T - c.T0) > 1 / (365 * 24) ? ` from the build time (the venue quotes are ${(c.ex.T * 365).toFixed(2)}d from expiry, as of ${utc(a.as_of)})` : ' from the build time'),
        h('span', null, 'σ ', h('b', null, pct(c.sig, 2)), ` (smile at K ${pct(c.sig0, 2)}; held fixed as time passes, not the total variance)`),
        h('span', null, 'r ', h('b', null, pct(c.r, 2))),
        h('span', null, 'b ', h('b', null, pct(c.b, 2)), ' (carry from venue forward)'));
      const fmtv = (key, v) => {
        const sc = GSCALE[key][3];
        if (key === 'prob_itm') return fin(v) ? (v * 100).toFixed(2) + '%' : DASH;
        if (key === 'price') return usd(v);
        return sci(fin(v) ? v * sc : NaN, 4);
      };
      tableHost.replaceChildren(h('div', { class: 'table-wrap' }, h('table', { class: 'data compact greeks' },
        h('thead', null, h('tr', null, h('th', { class: 'left' }, 'Greek'), h('th', null, 'Call'), h('th', null, 'Put'), h('th', { class: 'left' }, 'Units shown'))),
        h('tbody', null, GROWS.map(([key, label, sym, , unit]) => h('tr', null,
          h('td', { class: 'name' }, label, sym ? h('span', { class: 'sym' }, sym) : null, tip(key, label)),
          h('td', null, fmtv(key, gc[key])), h('td', null, fmtv(key, gp[key])), h('td', { class: 'unit' }, unit)))))));
      const g = gx.cp === 'C' ? gc : gp;
      const thetaDay = g.theta / 365;
      const be = g.gamma > 0 ? Math.sqrt(2 * Math.abs(thetaDay) / g.gamma) : NaN;
      const k = (label, key, value, sub) => h('div', { class: 'kpi' }, h('div', { class: 'label' }, label, key ? tip(key, label) : null), h('div', { class: 'value' }, value), h('div', { class: 'delta' }, sub || ' '));
      cashHost.replaceChildren(
        k('Dollar delta (Δ·S)', 'delta', usd(g.delta * c.S), `${gx.cp === 'C' ? 'call' : 'put'}, per 1 unit`),
        k('Δ change per 1% move', 'gamma', sci(g.gamma * c.S * 0.01, 3), 'Γ·S·1%'),
        k('Gamma P&L, 1% move', 'gamma', usd(0.5 * g.gamma * c.S * c.S * 1e-4), '½ΓS²(1%)², either direction'),
        k('Theta per day', 'theta', usd(thetaDay), 'what holding costs per day'),
        k('Breakeven daily move', 'breakeven', fin(be) ? '±' + pct(be / c.S, 2) : DASH, `σ/√365 = ${pct(c.sig / Math.sqrt(365), 2)}`),
        k('Vega per vol pt', 'vega', usd(g.vega / 100), `+1 vol pt in σ; grows with √T (= ${Math.sqrt(c.T).toFixed(3)})`));
    }

    function drawGreekCurve(c) {
      const t = V.theme();
      const key = gx.greek;
      const sc = GSCALE[key][3];
      const span = clamp(3.2 * c.sig * Math.sqrt(Math.max(c.T0, 1 / 365)), 0.12, 1.0);
      const xs = V.linspace(c.S0 * Math.exp(-span), c.S0 * Math.exp(span), 161);
      // three horizons in time order; under ~2.5 days "1 day left" would not be the last one
      const horizons = c.T * 365 > 2.5
        ? [['now', c.T], ['halfway', c.T / 2], ['1 day left', 1 / 365]]
        : [['now', c.T], ['halfway', c.T / 2], ['¼ left', c.T / 4]];
      const uniq = horizons.filter((hz, i) => horizons.findIndex((o) => Math.abs(o[1] - hz[1]) < 1e-9) === i);
      const traces = uniq.map(([label, T], i) => ({
        type: 'scatter', mode: 'lines', name: `${label} (${(T * 365).toFixed(1)}d)`, x: xs,
        y: xs.map((S) => { const v = G.greeks(S, c.Khl, T, c.sig, c.r, c.b, gx.cp)[key]; return fin(v) ? v * sc : null; }),
        line: { color: t.s[i], width: 2 }, hovertemplate: `${label}: %{y:.4~g}<extra></extra>`,
      }));
      const cur = G.greeks(c.S, c.Khl, c.T, c.sig, c.r, c.b, gx.cp)[key];
      traces.push({ type: 'scatter', mode: 'markers', name: 'scenario', x: [c.S], y: [fin(cur) ? cur * sc : null], showlegend: false,
        marker: { size: 10, color: t.s[0], line: { color: t.surface, width: 2 } }, hoverinfo: 'skip' });
      const k1 = V.refLine('x', c.Khl, 'strike', { anchor: 'right' }), k2 = V.refLine('x', c.S0, 'HL now', { pos: 0.9 });
      V.plot(curveHost, traces, V.layout({
        margin: { t: 34 }, legend: { y: 1.08 },
        xaxis: { title: { text: 'Spot, Hyperliquid frame (USD)' } },
        yaxis: { title: { text: `${GSCALE[key][1]} (${GSCALE[key][4] || 'value'})` } },
        shapes: [k1.shape, k2.shape], annotations: [k1.ann, k2.ann],
      }));
    }

    function legsFor(strat) {
      const ex = allEx[gx.ei];
      const list = strikesOf(ex);
      const K = gx.K;
      const kc = deltaStrike(ex, 0.25, 'C', list), kp = deltaStrike(ex, 0.25, 'P', list);
      switch (strat) {
        case 'long_call': return { legs: [{ cp: 'C', K, q: 1, ei: gx.ei }] };
        case 'long_put': return { legs: [{ cp: 'P', K, q: 1, ei: gx.ei }] };
        case 'straddle': return { legs: [{ cp: 'C', K, q: 1, ei: gx.ei }, { cp: 'P', K, q: 1, ei: gx.ei }] };
        case 'strangle': return { legs: [{ cp: 'P', K: kp, q: 1, ei: gx.ei }, { cp: 'C', K: kc, q: 1, ei: gx.ei }] };
        case 'risk_reversal': return { legs: [{ cp: 'C', K: kc, q: 1, ei: gx.ei }, { cp: 'P', K: kp, q: -1, ei: gx.ei }] };
        case 'butterfly': {
          const w = Math.max((kc - kp) / 2, list.length > 1 ? list[1] - list[0] : K * 0.05);
          const lo = snap(list, K - w), hi = snap(list, K + w);
          return { legs: [{ cp: 'C', K: lo, q: 1, ei: gx.ei }, { cp: 'C', K, q: -2, ei: gx.ei }, { cp: 'C', K: hi, q: 1, ei: gx.ei }] };
        }
        case 'calendar': {
          const target = Math.max(ex.days * 2, ex.days + 25);
          const later = allEx.map((e, i) => [e, i]).filter(([e]) => fin(e.T) && tOf(e) > tOf(ex) + 1 / 365 && fin(e.forward));
          if (!later.length) return { legs: [], note: 'No later expiry to pair with: pick an earlier front expiry.' };
          const ei2 = later[nearestIdx(later, ([e]) => e.days, target)][1];
          return { legs: [{ cp: 'C', K, q: -1, ei: gx.ei }, { cp: 'C', K, q: 1, ei: ei2 }] };
        }
        default: return { legs: [] };
      }
    }

    function legValue(leg, S, dv, hdays, ratio) {
      const ex = allEx[leg.ei];
      const T = tOf(ex) - hdays / 365;
      const Khl = leg.K * ratio;
      if (T <= 1e-8) return Math.max((leg.cp === 'C' ? 1 : -1) * (S - Khl), 0);
      const sig = Math.max(0.005, smileVol(ex, leg.K) + dv);
      return G.price(S, Khl, T, sig, rOf(ex), bOf(a, ex), leg.cp);
    }

    function stratValue(legs, S, dv, hdays, ratio) {
      let v = 0;
      for (const l of legs) v += l.q * legValue(l, S, dv, hdays, ratio);
      return v;
    }

    function drawStrategy(c) {
      const t = V.theme();
      const { legs, note } = legsFor(gx.strat);
      if (!legs.length) {
        stratNote.textContent = note || 'Strategy unavailable.';
        payoffHost.replaceChildren(h('div', { class: 'section-error' }, note || 'Strategy unavailable.'));
        heatHost.replaceChildren();
        posHost.replaceChildren();
        return;
      }
      const ratio = c.ratio;
      const cost = stratValue(legs, c.S0, 0, 0, ratio);
      const front = Math.min(...legs.map((l) => dOf(allEx[l.ei])));
      const hd = Math.min(gx.hdays, front);
      const dv = gx.dvol / 100;
      stratNote.replaceChildren(
        h('b', null, STRATS.find((s) => s[0] === gx.strat)[1]), ': ',
        legs.map((l) => `${l.q > 0 ? '+' : '−'}${Math.abs(l.q)} ${l.cp === 'C' ? 'call' : 'put'} ${price(l.K * ratio)} (${allEx[l.ei].expiry})`).join(', '),
        ` · cost today ${usd(cost)} per 1 unit ${cost < 0 ? '(credit)' : ''} · vols from the smile at each strike (sticky strike) + parallel shift.`);
      const span = clamp(3 * c.sig0 * Math.sqrt(Math.max(tOf(allEx[legs[0].ei]), 1 / 365)), 0.1, 0.8);
      const xs = V.linspace(c.S0 * Math.exp(-span), c.S0 * Math.exp(span), 161);
      const traces = [
        { type: 'scatter', mode: 'lines', name: `at ${front < dOf(allEx[legs[legs.length - 1].ei]) ? 'front ' : ''}expiry`, x: xs,
          y: xs.map((S) => stratValue(legs, S, dv, front, ratio) - cost), line: { color: t.muted, width: 2 }, hovertemplate: 'expiry %{y:$,.2f}<extra></extra>' },
        { type: 'scatter', mode: 'lines', name: 'today', x: xs, y: xs.map((S) => stratValue(legs, S, dv, 0, ratio) - cost),
          line: { color: t.s[0], width: 2 }, hovertemplate: 'today %{y:$,.2f}<extra></extra>' },
      ];
      if (hd > 0.05 && hd < front - 0.01) {
        traces.push({ type: 'scatter', mode: 'lines', name: `+${hd.toFixed(1)}d`, x: xs, y: xs.map((S) => stratValue(legs, S, dv, hd, ratio) - cost),
          line: { color: t.s[1], width: 2 }, hovertemplate: `+${hd.toFixed(1)}d %{y:$,.2f}<extra></extra>` });
      }
      const pnlNow = stratValue(legs, c.S, dv, hd, ratio) - cost;
      traces.push({ type: 'scatter', mode: 'markers', x: [c.S], y: [pnlNow], showlegend: false, marker: { size: 10, color: hd > 0.05 ? t.s[1] : t.s[0], line: { color: t.surface, width: 2 } },
        hovertemplate: 'scenario %{y:$,.2f}<extra></extra>' });
      const r0 = V.refLine('x', c.S0, 'HL now', { pos: 0.95 });
      V.plot(payoffHost, traces, V.layout({ margin: { t: 34 }, legend: { y: 1.08 }, xaxis: { title: { text: 'Spot, Hyperliquid frame (USD)' } },
        yaxis: { title: { text: 'P&L vs cost today (USD per unit)' }, zeroline: true, zerolinewidth: 1.5 }, shapes: [r0.shape], annotations: [r0.ann] }));

      // spot x vol heatmap at the chosen horizon
      const sx = V.linspace(-25, 25, 21), vy = V.linspace(-15, 15, 13);
      const z = vy.map((dvp) => sx.map((ds) => stratValue(legs, c.S0 * (1 + ds / 100), dvp / 100, hd, ratio) - cost));
      const zmax = Math.max(1e-12, ...z.flat().map(Math.abs));
      V.plot(heatHost, [{
        type: 'heatmap', x: sx, y: vy, z, zmid: 0, zmin: -zmax, zmax, colorscale: t.divScale, xgap: 1, ygap: 1,
        colorbar: { title: { text: 'P&L $', font: { color: t.text2, size: 11 } }, thickness: 10, outlinewidth: 0, tickfont: { color: t.text2, size: 10 } },
        hovertemplate: 'spot %{x:+.1f}%  vol %{y:+.1f} pts<br>P&L %{z:$,.2f}<extra></extra>',
      }, { type: 'scatter', mode: 'markers', x: [gx.spot], y: [gx.dvol], marker: { size: 12, symbol: 'circle-open', color: t.text1, line: { width: 2 } }, hoverinfo: 'skip', showlegend: false }],
      V.layout({ margin: { t: 14 }, hovermode: 'closest', showlegend: false,
        xaxis: { title: { text: 'Spot shift (%)' }, zeroline: false, showgrid: false, ticksuffix: '%' },
        yaxis: { title: { text: 'Vol shift (vol pts)' }, zeroline: false, showgrid: false } }));
      heatTv.replaceChildren(tableView('Show the P&L grid as a table', ['Vol \\ spot'].concat(sx.map((v) => (v > 0 ? '+' : '') + v + '%')),
        () => vy.map((dvp, i) => [(dvp > 0 ? '+' : '') + dvp + ' pts'].concat(z[i].map((v) => usd(v))))));

      // position greeks at the scenario
      const tot = { delta: 0, gamma: 0, vega: 0, theta: 0, vanna: 0, volga: 0, charm: 0 };
      for (const l of legs) {
        const ex = allEx[l.ei];
        const T = tOf(ex) - hd / 365;
        if (T <= 1e-8) continue;
        const g = G.greeks(c.S, l.K * ratio, T, Math.max(0.005, smileVol(ex, l.K) + dv), rOf(ex), bOf(a, ex), l.cp);
        for (const k of Object.keys(tot)) tot[k] += l.q * g[k];
      }
      const kp = (label, key, v, sub) => h('div', { class: 'kpi' }, h('div', { class: 'label' }, label, tip(key, label)), h('div', { class: 'value' }, v), h('div', { class: 'delta' }, sub));
      posHost.replaceChildren(
        kp('Position Δ', 'delta', sci(tot.delta, 3), `$Δ ${usd(tot.delta * c.S)}`),
        kp('Position Γ', 'gamma', sci(tot.gamma, 3), `Δ per 1%: ${sci(tot.gamma * c.S * 0.01, 3)}`),
        kp('Vega / pt', 'vega', usd(tot.vega / 100), 'per 1 vol point'),
        kp('Theta / day', 'theta', usd(tot.theta / 365), 'calendar day'),
        kp('Vanna / pt', 'vanna', sci(tot.vanna / 100, 3), 'Δ per vol pt'),
        kp('Volga / pt²', 'volga', sci(tot.volga / 1e4, 3), 'vega per vol pt'),
        kp('Charm / day', 'charm', sci(tot.charm / 365, 3), 'Δ drift per day'),
        kp('Scenario P&L', 'price', usd(pnlNow), `spot ${gx.spot >= 0 ? '+' : ''}${gx.spot}%, vol ${gx.dvol >= 0 ? '+' : ''}${gx.dvol}, +${hd.toFixed(1)}d`));
    }

    later.push({ host: tableHost, draw: redraw });
    const exAtm = a.greeks_atm;
    return sectionShell('greeks', 'Greeks explorer', 'delta',
      'Pick an expiry and strike from the live surface. Inputs come from the data: S = Hyperliquid price at the build, K mapped to the HL frame, T from the build time to expiry (not from the last venue close), σ from the SVI smile at that strike (held fixed as days pass), r from the discount factor, b from the venue forward. Move the sliders to see every Greek respond.' +
      (exAtm && exAtm.expiry ? ` (Pipeline ATM Greeks are computed for ${exAtm.expiry}.)` : ''),
      null,
      controls,
      h('div', { class: 'gx-sliders' }, sS.el, sV.el, hSlider.el),
      inputsHost,
      h('div', { class: 'split', style: { marginTop: '14px' } },
        h('div', null, h('div', { class: 'chart-title' }, 'All Greeks', tip('price')), h('div', { class: 'chart-sub' }, unitNote(a) + ' Scaled to trader units: vega per vol point, theta per day.'), tableHost),
        h('div', null, h('div', { class: 'chart-title' }, 'Cash Greeks and the theta–gamma trade-off', tip('breakeven')), cashHost,
          h('div', { class: 'chart-title', style: { marginTop: '14px' } }, 'Greek vs spot at three horizons', tip('gamma')),
          h('div', { class: 'chart-sub' }, 'Same strike and vol; watch gamma and charm concentrate around the strike as expiry approaches.'), curveHost)),
      h('div', { style: { marginTop: '18px' } }, h('div', { class: 'chart-title' }, 'Strategy builder'), stratNote),
      h('div', { class: 'grid-2' },
        h('div', null, h('div', { class: 'chart-sub' }, 'P&L at expiry (gray) vs today’s value (and at the days-forward horizon). The vol shift moves the live curves, not the expiry payoff.'), payoffHost),
        h('div', null, h('div', { class: 'chart-sub' }, 'Spot × vol P&L at the days-forward horizon. Blue = profit, red = loss; the ring marks the slider scenario.'), heatHost, heatTv)),
      posHost);
  }

  /* ---------------------------------------------------------- history */
  function sectionHistory(a, later) {
    const host = h('div', { class: 'spark-grid' });
    later.push({
      host,
      draw: () => {
        host.replaceChildren(h('div', { class: 'muted small' }, 'Loading history…'));
        loadHistory().then((hist) => safe(() => drawHistory(host, a, hist), host));
      },
    });
    return sectionShell('history', 'History', null, 'One point per hourly build (history.json): how the headline numbers have moved recently.', null, host);
  }

  function drawHistory(host, a, hist) {
    const pts = hist && Array.isArray(hist[a.id]) ? hist[a.id].filter((p) => p && p.t) : [];
    if (pts.length < 2) {
      host.replaceChildren(h('div', { class: 'muted', style: { gridColumn: '1 / -1' } }, `History builds up with every scheduled hourly refresh; ${pts.length} point${pts.length === 1 ? '' : 's'} so far, sparklines appear from the second.`));
      return;
    }
    const t = V.theme();
    // the constant 7-day move is comparable hour to hour; the old front_move jumps whenever the front expiry rolls
    const mv = pts.filter((p) => fin(p.move7)).length >= 2 ? ['move7', 'Move 7d', 'move7'] : ['front_move', 'Front move', 'front_move'];
    const specs = [['atm30', 'ATM 30d', 'atm30', (v) => pct(v), 100, '%'], ['rr25', 'RR 25Δ', 'rr25', (v) => volpts(v), 100, ' pts'],
      ['bf25', 'BF 25Δ', 'bf25', (v) => volpts(v), 100, ' pts'], [mv[0], mv[1], mv[2], (v) => '±' + pct(v), 100, '%'],
      ['rv30', 'RV 30d', 'rv30', (v) => pct(v), 100, '%'], ['hl', 'HL price', 'hl_price', (v) => usd(v), 1, '']];
    const tiles = [];
    for (const [key, label, tipKey, fmt, sc, suf] of specs) {
      const xs = [], ys = [];
      for (const p of pts) if (fin(p[key])) { xs.push(p.t); ys.push(p[key] * sc); }
      if (ys.length < 2) continue;
      const last = ys[ys.length - 1] / sc, first = ys[0] / sc;
      const ch = sc === 1 ? (last / first - 1) : (last - first);
      const chart = h('div', { class: 'chart' });
      tiles.push([h('div', { class: 'spark' }, h('div', { class: 'label' }, label, tip(tipKey, label)), h('div', { class: 'value' }, fmt(last)),
        h('div', { class: 'faint small' }, `${sc === 1 ? spct(ch, 2) : volpts(ch) + suf.replace('%', ' pts')} over ${age(xs[0])}`), chart), chart, xs, ys, suf, key]);
    }
    host.replaceChildren(...tiles.map((x) => x[0]));
    for (const [, chart, xs, ys, suf, key] of tiles) {
      const col = key === 'rv30' ? t.s[1] : key === 'hl' ? t.text2 : t.s[0];    // realized orange, implied blue
      V.plot(chart, [{ type: 'scatter', mode: 'lines', x: xs, y: ys, line: { color: col, width: 1.6 }, hovertemplate: `%{y:.4~g}${suf}<extra></extra>` }],
        V.layout({ margin: { l: 0, r: 0, t: 2, b: 2 }, showlegend: false, xaxis: { visible: false, showspikes: false }, yaxis: { visible: false, showspikes: false } }));
    }
  }

  // pure helpers, exposed for tests/js/test_app_helpers.mjs (no effect on the page)
  window.VSApp = { moveFromVol, frontExpiry, fundingVsBase, tFromBuild, pillarSources, quotedK, quotedDelta, surfaceFan, dayLabel, STALE_HOURS };

  /* =============================================================== boot */
  function boot() {
    V.installTips();
    V.initTheme(() => route(true));
    window.addEventListener('hashchange', () => route(false));
    route(true);
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
  else boot();
})();
