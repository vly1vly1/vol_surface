/*
 * learn.js — interactive widgets for learn.html, all driven by greeks.js.
 * Each widget mounts on an element with data-widget="<name>" and renders
 * lazily when scrolled into view. Pure client-side math; no data files needed.
 */
(function () {
  'use strict';
  const V = window.VS;
  const G = window.Greeks;
  const { h, pct, usd, sci } = V;
  const fin = (x) => typeof x === 'number' && Number.isFinite(x);

  /* ------------------------------------------------------------ helpers */
  function slider(label, min, max, step, value, fmt, onInput) {
    const out = h('output', null, fmt(value));
    const i = h('input', { type: 'range', min, max, step, value, 'aria-label': label });
    i.addEventListener('input', () => { const v = parseFloat(i.value); out.textContent = fmt(v); onInput(v); });
    return h('label', { class: 'field' }, h('span', null, label, out), i);
  }
  function sel(label, options, value, onChange) {
    const s = h('select', { 'aria-label': label });
    for (const [v, l] of options) { const o = h('option', { value: v }, l); if (v === value) o.selected = true; s.appendChild(o); }
    s.addEventListener('change', () => onChange(s.value));
    return h('label', { class: 'field' }, h('span', null, label), s);
  }
  const controls = (...kids) => h('div', { class: 'w-controls' }, ...kids);
  const chart = (cls) => h('div', { class: 'chart ' + (cls || '') });
  const readout = () => h('div', { class: 'w-readout' });
  const fmtPct0 = (v) => v.toFixed(0) + '%';
  const fmtDays = (v) => (v < 2 ? v.toFixed(2) : v.toFixed(0)) + ' d';

  // display scaling identical to the dashboard (DESIGN.md §4 units -> trader units)
  const GS = {
    price: [1, 'USD'], delta: [1, 'per $1'], gamma: [1, 'Δ per $1'], vega: [0.01, 'USD per vol pt'], theta: [1 / 365, 'USD per day'],
    rho: [0.01, 'USD per 1% rate'], vanna: [0.01, 'Δ per vol pt'], volga: [1e-4, 'vega per vol pt'], charm: [1 / 365, 'Δ per day'],
    veta: [1 / 36500, 'vega per day'], speed: [1, 'Γ per $1'], zomma: [0.01, 'Γ per vol pt'], color: [1 / 365, 'Γ per day'],
    ultima: [1e-6, 'volga per vol pt'], dual_delta: [1, 'USD per $1 strike'], dual_gamma: [1, 'per $1 strike²'],
    elasticity: [1, '% per 1% spot'], prob_itm: [100, '%'],
  };
  const GNAME = { price: 'Value', delta: 'Delta', gamma: 'Gamma', vega: 'Vega', theta: 'Theta', rho: 'Rho', vanna: 'Vanna', volga: 'Volga',
    charm: 'Charm', veta: 'Veta', speed: 'Speed', zomma: 'Zomma', color: 'Color', ultima: 'Ultima', dual_delta: 'Dual delta',
    dual_gamma: 'Dual gamma', elasticity: 'Elasticity', prob_itm: 'P(ITM)' };

  const W = {};

  /* ----------------------------------------------- vol is the price */
  W.volprice = (el) => {
    const st = { sig: 50, days: 30 };
    const c = chart('short'), r = readout();
    const priceIn = h('input', { type: 'number', min: '0.01', step: '0.1', value: '5.71', 'aria-label': 'Option price' });
    const ivOut = h('b', null, '');
    const draw = () => {
      const t = V.theme(), T = st.days / 365, S = 100, K = 100;
      const xs = V.linspace(5, 150, 146);
      const ys = xs.map((s) => G.price(S, K, T, s / 100, 0, 0, 'C'));
      const p = G.price(S, K, T, st.sig / 100, 0, 0, 'C');
      const g = G.greeks(S, K, T, st.sig / 100, 0, 0, 'C');
      V.plot(c, [
        { type: 'scatter', mode: 'lines', x: xs, y: ys, line: { color: t.s[0], width: 2 }, name: 'ATM call price', hovertemplate: 'σ %{x:.0f}% → $%{y:.2f}<extra></extra>' },
        { type: 'scatter', mode: 'markers', x: [st.sig], y: [p], marker: { size: 10, color: t.s[0], line: { color: t.surface, width: 2 } }, showlegend: false, hoverinfo: 'skip' },
      ], V.layout({ showlegend: false, margin: { t: 10 }, xaxis: { title: { text: 'Implied vol σ (%)' } }, yaxis: { title: { text: 'Call price (USD, S=K=100)' } } }));
      r.replaceChildren(h('span', null, 'Price ', h('b', null, usd(p))), h('span', null, 'Vega ', h('b', null, usd(g.vega / 100)), ' per vol pt'),
        h('span', null, 'ATM rule 0.4·S·σ·√T = ', h('b', null, usd(0.4 * 100 * st.sig / 100 * Math.sqrt(T)))));
      solve();
    };
    const solve = () => {
      const v = G.impliedVol(parseFloat(priceIn.value), 100, 100, st.days / 365, 0, 0, 'C');
      ivOut.textContent = fin(v) ? pct(v, 2) : 'no solution (outside no-arbitrage bounds)';
    };
    priceIn.addEventListener('input', solve);
    el.append(controls(slider('Implied vol', 5, 150, 1, st.sig, fmtPct0, (v) => { st.sig = v; draw(); }),
      slider('Days to expiry', 1, 365, 1, st.days, fmtDays, (v) => { st.days = v; draw(); })), c, r,
      h('div', { class: 'w-readout' }, h('label', null, 'Reverse it: a call price of $ ', priceIn, ' implies σ = ', ivOut)));
    draw();
    return draw;
  };

  /* ---------------------------------------------- three smile shapes */
  function sviFromWings(T, atm, p, c, kappa) {
    const w0 = atm * atm * T, sq = Math.sqrt(w0), b = sq / 2 * (c + p), rho = (c - p) / (c + p), s = kappa * sq;
    return { a: w0 - b * s, b, rho, m: 0, sigma: s };
  }
  W.smiles = (el) => {
    const c = chart();
    const T = 30 / 365;
    const sets = [['Equity index (S&P 500)', 0.17, 1.3, 0.25, 1.1], ['Crypto (BTC)', 0.6, 1.1, 0.7, 3.0], ['Gold (bull market)', 0.25, 0.55, 0.78, 3.0]];
    const draw = () => {
      const t = V.theme();
      const z = V.linspace(-2.5, 2.5, 101);
      const tr = sets.map(([name, atm, p, cw, kap], i) => {
        const prm = sviFromWings(T, atm, p, cw, kap);
        return { type: 'scatter', mode: 'lines', name, x: z, y: z.map((zz) => (G.sviIv(zz * atm * Math.sqrt(T), T, prm) - atm) * 100), line: { color: t.s[i], width: 2 },
          hovertemplate: name + ': %{y:+.1f} pts<extra></extra>' };
      });
      V.plot(c, tr, V.layout({ margin: { t: 34 }, legend: { y: 1.08 }, xaxis: { title: { text: 'ln(K/F) / σ√T  (ATM std devs; puts left)' }, zeroline: true },
        yaxis: { title: { text: 'IV minus ATM IV (vol pts)' }, zeroline: true } }));
    };
    el.append(c);
    draw();
    return draw;
  };

  /* --------------------------------------------------- event kink */
  W.event = (el) => {
    const st = { base: 55, move: 8, eday: 4.5 };
    const c = chart(), r = readout();
    const exp = [2, 3.5, 5.5, 7, 14, 21, 28, 35, 49, 63, 91];
    const draw = () => {
      const t = V.theme();
      const sb = st.base / 100, e = st.move / 100;
      const atm = exp.map((d) => Math.sqrt((sb * sb * d / 365 + (d > st.eday ? e * e : 0)) / (d / 365)));
      const fx = [], fy = [];
      exp.forEach((d, i) => {
        const T1 = i ? exp[i - 1] / 365 : 0, T2 = d / 365;
        const w1 = i ? atm[i - 1] ** 2 * T1 : 0, w2 = atm[i] ** 2 * T2;
        const f = Math.sqrt((w2 - w1) / (T2 - T1));
        fx.push(i ? exp[i - 1] : 0.5, d, null); fy.push(f * 100, f * 100, null);
      });
      V.plot(c, [
        { type: 'scatter', mode: 'lines', name: 'Forward vol between expiries', x: fx, y: fy, line: { color: t.s[1], width: 2 }, hovertemplate: 'fwd %{y:.0f}%<extra></extra>' },
        { type: 'scatter', mode: 'lines+markers', name: 'ATM implied vol', x: exp, y: atm.map((v) => v * 100), line: { color: t.s[0], width: 2 }, marker: { size: 7, color: t.s[0], line: { color: t.surface, width: 2 } }, hovertemplate: 'ATM %{y:.1f}%<extra></extra>' },
      ], V.layout({ margin: { t: 34 }, legend: { y: 1.08 }, xaxis: { type: 'log', title: { text: 'Days to expiry (log)' }, tickvals: [1, 2, 4, 7, 14, 30, 60, 90] }, yaxis: { title: { text: 'Vol (%)' } },
        shapes: [{ type: 'line', x0: st.eday, x1: st.eday, yref: 'paper', y0: 0, y1: 1, line: { color: t.text2, width: 1.5, dash: '6px,4px' } }],
        annotations: [{ x: Math.log10(st.eday), y: 1, yref: 'paper', text: 'event', showarrow: false, xanchor: 'left', yanchor: 'top', font: { size: 11, color: t.text2 } }] }));
      const i0 = exp.findIndex((d) => d > st.eday);
      r.replaceChildren(h('span', null, `Front expiry after the event (${exp[i0]}d) ATM: `, h('b', null, pct(atm[i0]))),
        h('span', null, 'vs base ', h('b', null, pct(sb))), h('span', null, 'recovered event move ', h('b', null, '±' + pct(e))));
    };
    el.append(controls(slider('Base vol', 10, 120, 1, st.base, fmtPct0, (v) => { st.base = v; draw(); }),
      slider('Event move (1 sd)', 0, 20, 0.5, st.move, (v) => v.toFixed(1) + '%', (v) => { st.move = v; draw(); })), c, r);
    draw();
    return draw;
  };

  /* ---------------------------------------------- delta <-> strike */
  W.deltaaxis = (el) => {
    const st = { sig: 60, days: 30 };
    const out = h('div', { class: 'table-wrap' });
    const draw = () => {
      const s = st.sig / 100, T = st.days / 365, F = 100;
      const rows = [['10Δ put', -0.10, 'P'], ['25Δ put', -0.25, 'P'], ['ATM (50Δ call)', 0.5, 'C'], ['25Δ call', 0.25, 'C'], ['10Δ call', 0.10, 'C']];
      out.replaceChildren(h('table', { class: 'data compact' },
        h('thead', null, h('tr', null, h('th', { class: 'left' }, 'Option'), h('th', null, 'Strike K/F'), h('th', null, 'ln(K/F)'), h('th', null, 'in σ√T units'))),
        h('tbody', null, rows.map(([name, d, cp]) => {
          const K = G.strikeFromDelta(d, F, T, s, cp);
          const k = Math.log(K / F);
          return h('tr', null, h('td', { class: 'left' }, name), h('td', null, (K / F).toFixed(4)), h('td', null, k.toFixed(4)), h('td', null, (k / (s * Math.sqrt(T))).toFixed(2)));
        }))));
    };
    el.append(controls(slider('Vol', 5, 150, 1, st.sig, fmtPct0, (v) => { st.sig = v; draw(); }),
      slider('Days', 1, 365, 1, st.days, fmtDays, (v) => { st.days = v; draw(); })), out);
    draw();
    return draw;
  };

  /* ------------------------------------------------ SVI explorer */
  W.svi = (el) => {
    const st = { a: 0.02, b: 0.12, rho: -0.4, m: 0.0, s: 0.15, days: 90 };
    const c1 = chart('short'), c2 = chart('short'), r = readout();
    const draw = () => {
      const t = V.theme(), T = st.days / 365;
      const p = { a: st.a, b: st.b, rho: st.rho, m: st.m, sigma: st.s };
      const ks = V.linspace(-1.2, 1.2, 241);
      const iv = ks.map((k) => G.sviIv(k, T, p));
      const g = ks.map((k) => G.sviG(k, p));
      const dens = ks.map((k, i) => {
        const w = G.sviW(k, p);
        if (!(w > 0)) return null;
        const d2 = -k / Math.sqrt(w) - Math.sqrt(w) / 2;
        return g[i] / Math.sqrt(2 * Math.PI * w) * Math.exp(-0.5 * d2 * d2);
      });
      V.plot(c1, [{ type: 'scatter', mode: 'lines', x: ks, y: iv.map((v) => (fin(v) ? v * 100 : null)), line: { color: t.s[0], width: 2 }, hovertemplate: 'k %{x:.2f}: %{y:.1f}%<extra></extra>' }],
        V.layout({ showlegend: false, margin: { t: 10 }, xaxis: { title: { text: 'log-moneyness k' } }, yaxis: { title: { text: 'Implied vol (%)' } } }));
      const neg = g.map((v) => (fin(v) && v < 0 ? v : null));
      V.plot(c2, [
        { type: 'scatter', mode: 'lines', name: 'density of k', x: ks, y: dens, line: { color: t.s[0], width: 2 }, hovertemplate: 'density %{y:.3f}<extra></extra>' },
        { type: 'scatter', mode: 'lines', name: 'g(k) < 0: arbitrage', x: ks, y: neg, line: { color: t.crit, width: 2 }, fill: 'tozeroy', fillcolor: V.wash(t.crit, 0.25), hovertemplate: 'g %{y:.3f}<extra></extra>' },
      ], V.layout({ margin: { t: 30 }, legend: { y: 1.05 }, xaxis: { title: { text: 'log-moneyness k' } }, yaxis: { title: { text: 'risk-neutral density' }, zeroline: true } }));
      const minG = Math.min(...g.filter(fin));
      const wmin = st.a + st.b * st.s * Math.sqrt(1 - st.rho * st.rho);
      const lee = st.b * (1 + Math.abs(st.rho));
      r.replaceChildren(
        h('span', null, 'min g(k) ', h('b', { class: minG >= 0 ? 'up' : 'down' }, minG.toFixed(3)), minG >= 0 ? ' no butterfly arbitrage' : ' butterfly arbitrage!'),
        h('span', null, 'min total variance ', h('b', { class: wmin >= 0 ? 'up' : 'down' }, wmin.toFixed(4))),
        h('span', null, 'Lee wing b(1+|ρ|) ', h('b', { class: lee <= 2 ? 'up' : 'down' }, lee.toFixed(2)), ' (must be ≤ 2)'),
        h('span', null, 'ATM vol ', h('b', null, pct(G.sviIv(0, T, p)))));
    };
    el.append(controls(
      slider('a (level)', -0.05, 0.15, 0.002, st.a, (v) => v.toFixed(3), (v) => { st.a = v; draw(); }),
      slider('b (wing slope)', 0.0, 0.6, 0.005, st.b, (v) => v.toFixed(3), (v) => { st.b = v; draw(); }),
      slider('ρ (asymmetry)', -0.95, 0.95, 0.01, st.rho, (v) => v.toFixed(2), (v) => { st.rho = v; draw(); }),
      slider('m (shift)', -0.4, 0.4, 0.01, st.m, (v) => v.toFixed(2), (v) => { st.m = v; draw(); }),
      slider('σ (curvature)', 0.01, 0.6, 0.005, st.s, (v) => v.toFixed(3), (v) => { st.s = v; draw(); }),
      slider('Days', 7, 365, 1, st.days, fmtDays, (v) => { st.days = v; draw(); })),
    h('div', { class: 'grid-2' }, c1, c2), r);
    draw();
    return draw;
  };

  /* ---------------------------------------------------- density */
  W.density = (el) => {
    const st = { atm: 60, p: 1.1, c: 0.7, days: 30 };
    const c = chart(), r = readout();
    const draw = () => {
      const t = V.theme(), T = st.days / 365, a = st.atm / 100;
      const prm = sviFromWings(T, a, st.p, st.c, 3.0);
      const sd = a * Math.sqrt(T);
      const ks = V.linspace(-4 * sd, 4 * sd, 201);
      const q = ks.map((k) => {
        const w = G.sviW(k, prm), g = G.sviG(k, prm);
        const d2 = -k / Math.sqrt(w) - Math.sqrt(w) / 2;
        return Math.max(0, g) / Math.sqrt(2 * Math.PI * w) * Math.exp(-0.5 * d2 * d2);
      });
      const ln = ks.map((k) => { const z = (k + sd * sd / 2) / sd; return Math.exp(-0.5 * z * z) / (Math.sqrt(2 * Math.PI) * sd); });
      const x = ks.map((k) => Math.exp(k) * 100);
      V.plot(c, [
        { type: 'scatter', mode: 'lines', name: 'Lognormal (flat vol)', x, y: ln.map((v) => v), line: { color: t.muted, width: 1.5 }, hovertemplate: 'lognormal %{y:.2f}%<extra></extra>' },
        { type: 'scatter', mode: 'lines', name: 'Implied by the smile', x, y: q, line: { color: t.s[0], width: 2.2 }, hovertemplate: 'smile %{y:.2f}%<extra></extra>' },
      ], V.layout({ margin: { t: 34 }, legend: { y: 1.08 }, xaxis: { title: { text: 'Price at expiry (forward = 100)' } }, yaxis: { title: { text: 'Probability per 1% bucket (%)' }, rangemode: 'tozero' } }));
      // P(S_T < 80) via call-price slope: P(below K) = 1 + dC/dK (undiscounted)
      const pBelow = (K, flat) => {
        const hK = 1e-3 * K;
        const vol = (KK) => (flat ? a : G.sviIv(Math.log(KK / 100), T, prm));
        const C = (KK) => G.black76(100, KK, T, vol(KK), 'C');
        return 1 + (C(K + hK) - C(K - hK)) / (2 * hK);
      };
      r.replaceChildren(
        h('span', null, 'P(finish below 70): smile ', h('b', null, pct(pBelow(70, false))), ' vs lognormal ', h('b', null, pct(pBelow(70, true)))),
        h('span', null, 'P(finish above 130): smile ', h('b', null, pct(1 - pBelow(130, false))), ' vs lognormal ', h('b', null, pct(1 - pBelow(130, true)))));
    };
    el.append(controls(slider('ATM vol', 10, 150, 1, st.atm, fmtPct0, (v) => { st.atm = v; draw(); }),
      slider('Put wing p', 0.2, 2.5, 0.05, st.p, (v) => v.toFixed(2), (v) => { st.p = v; draw(); }),
      slider('Call wing c', 0.2, 2.5, 0.05, st.c, (v) => v.toFixed(2), (v) => { st.c = v; draw(); }),
      slider('Days', 7, 365, 1, st.days, fmtDays, (v) => { st.days = v; draw(); })), c, r);
    draw();
    return draw;
  };

  /* ------------------------------------------------ one Greek */
  W.greek = (el) => {
    const key = el.dataset.greek;
    const st = { S: 100, K: 100, sig: 50, days: 30, rate: '0' };
    const c = chart(), r = readout();
    const [sc, unit] = GS[key] || [1, ''];
    const draw = () => {
      const t = V.theme(), T = st.days / 365, s = st.sig / 100, rr = parseFloat(st.rate);
      const xs = V.linspace(40, 160, 241);
      const f = (S, cp) => { const v = G.greeks(S, st.K, T, s, rr, rr, cp)[key]; return fin(v) ? v * sc : null; };
      const yc = xs.map((S) => f(S, 'C')), yp = xs.map((S) => f(S, 'P'));
      const same = yc.every((v, i) => v === null || yp[i] === null || Math.abs(v - yp[i]) <= 1e-9 * (Math.abs(v) + 1e-12) + 1e-14);
      const traces = same
        ? [{ type: 'scatter', mode: 'lines', name: 'call = put', x: xs, y: yc, line: { color: t.s[0], width: 2 }, hovertemplate: '%{y:.4~g}<extra></extra>' }]
        : [{ type: 'scatter', mode: 'lines', name: 'call', x: xs, y: yc, line: { color: t.s[0], width: 2 }, hovertemplate: 'call %{y:.4~g}<extra></extra>' },
          { type: 'scatter', mode: 'lines', name: 'put', x: xs, y: yp, line: { color: t.s[1], width: 2 }, hovertemplate: 'put %{y:.4~g}<extra></extra>' }];
      traces.push({ type: 'scatter', mode: 'markers', x: same ? [st.S] : [st.S, st.S], y: same ? [f(st.S, 'C')] : [f(st.S, 'C'), f(st.S, 'P')], showlegend: false, hoverinfo: 'skip',
        marker: { size: 10, color: same ? [t.s[0]] : [t.s[0], t.s[1]], line: { color: t.surface, width: 2 } } });
      const kref = V.refLine('x', st.K, 'strike', { anchor: 'right' });
      V.plot(c, traces, V.layout({ margin: { t: 30 }, legend: { y: 1.05 }, xaxis: { title: { text: 'Spot S' } }, yaxis: { title: { text: `${GNAME[key]} (${unit})` }, zeroline: true },
        shapes: [kref.shape], annotations: [kref.ann] }));
      const gc = G.greeks(st.S, st.K, T, s, rr, rr, 'C'), gp = G.greeks(st.S, st.K, T, s, rr, rr, 'P');
      const fmt = (v) => (key === 'prob_itm' ? pct(v, 1) : key === 'price' ? usd(v) : sci(v * sc, 4));
      r.replaceChildren(h('span', null, `At S = ${st.S}: call `, h('b', null, fmt(gc[key])), same ? '' : ', put ', same ? '' : h('b', null, fmt(gp[key]))),
        h('span', { class: 'faint' }, unit));
    };
    el.append(controls(
      slider('Spot S', 40, 160, 0.5, st.S, (v) => v.toFixed(1), (v) => { st.S = v; draw(); }),
      slider('Strike K', 60, 140, 1, st.K, (v) => v.toFixed(0), (v) => { st.K = v; draw(); }),
      slider('Vol σ', 5, 150, 1, st.sig, fmtPct0, (v) => { st.sig = v; draw(); }),
      slider('Days to expiry', 0.5, 365, 0.5, st.days, fmtDays, (v) => { st.days = v; draw(); }),
      sel('Rates', [['0', 'r = b = 0 (crypto)'], ['0.04', 'r = b = 4% (stock)']], st.rate, (v) => { st.rate = v; draw(); })), c, r);
    draw();
    return draw;
  };

  /* -------------------------------------------- theta vs gamma */
  W.thetagamma = (el) => {
    const st = { sig: 50, days: 20, rate: '0' };
    const c = chart(), r = readout();
    const draw = () => {
      const t = V.theme(), T = st.days / 365, s = st.sig / 100, rr = parseFloat(st.rate);
      const xs = V.linspace(60, 140, 161);
      const th = xs.map((S) => G.greeks(S, 100, T, s, rr, rr, 'C').theta / 365);
      const gm = xs.map((S) => -0.5 * s * s * S * S * G.greeks(S, 100, T, s, rr, rr, 'C').gamma / 365);
      V.plot(c, [
        { type: 'scatter', mode: 'lines', name: 'Θ per day (call)', x: xs, y: th, line: { color: t.s[0], width: 2.5 }, hovertemplate: 'Θ %{y:.4f}<extra></extra>' },
        { type: 'scatter', mode: 'markers', name: '−½σ²S²Γ per day', x: xs.filter((_, i) => i % 6 === 0), y: gm.filter((_, i) => i % 6 === 0), marker: { size: 7, color: t.s[1], line: { color: t.surface, width: 1.5 } }, hovertemplate: '−½σ²S²Γ %{y:.4f}<extra></extra>' },
      ], V.layout({ margin: { t: 34 }, legend: { y: 1.08 }, xaxis: { title: { text: 'Spot S (strike 100)' } }, yaxis: { title: { text: 'USD per day' } } }));
      const g = G.greeks(100, 100, T, s, rr, rr, 'C');
      r.replaceChildren(h('span', null, 'ATM: Θ/day ', h('b', null, usd(g.theta / 365))), h('span', null, '−½σ²S²Γ/day ', h('b', null, usd(-0.5 * s * s * 1e4 * g.gamma / 365))),
        h('span', null, 'breakeven daily move ', h('b', null, '±' + pct(Math.sqrt(2 * Math.abs(g.theta / 365) / g.gamma) / 100, 2))), h('span', null, 'σ/√365 = ', h('b', null, pct(s / Math.sqrt(365), 2))));
    };
    el.append(controls(slider('Vol σ', 5, 150, 1, st.sig, fmtPct0, (v) => { st.sig = v; draw(); }),
      slider('Days', 1, 180, 1, st.days, fmtDays, (v) => { st.days = v; draw(); }),
      sel('Rates', [['0', 'r = b = 0: identity is exact'], ['0.05', 'r = b = 5%: carry terms appear']], st.rate, (v) => { st.rate = v; draw(); })), c, r);
    draw();
    return draw;
  };

  /* ---------------------------------------- gamma scalping sim */
  W.scalp = (el) => {
    const st = { iv: 50, rv: 65, days: 30, steps: '1', seed: 7 };
    const c = chart(), r = readout();
    const S0 = 48000;
    function run(seed, keepPath) {
      const R = V.rng(seed);
      const si = st.iv / 100, sr = st.rv / 100, n = st.days * parseInt(st.steps, 10), dt = st.days / 365 / n;
      let S = S0, T = st.days / 365;
      const val = (SS, TT) => (TT <= 1e-10 ? Math.abs(SS - S0) : G.price(SS, S0, TT, si, 0, 0, 'C') + G.price(SS, S0, TT, si, 0, 0, 'P'));
      let V0 = val(S, T), cash = -V0, hedge = 0;
      let theo = 0;
      const path = keepPath ? [{ t: 0, pnl: 0, theo: 0 }] : null;
      for (let i = 1; i <= n; i++) {
        const g = G.greeks(S, S0, T, si, 0, 0, 'C'), gp = G.greeks(S, S0, T, si, 0, 0, 'P');
        const delta = g.delta + gp.delta, gamma = 2 * g.gamma;
        hedge = -delta;                                   // short delta units of the perp/forward
        const Snew = S * Math.exp(-0.5 * sr * sr * dt + sr * Math.sqrt(dt) * R.normal());
        cash += hedge * (Snew - S);                       // hedge P&L (no funding, r = 0)
        theo += 0.5 * gamma * S * S * (sr * sr - si * si) * dt;
        S = Snew; T -= dt;
        if (keepPath) path.push({ t: i * dt * 365, pnl: cash + val(S, Math.max(T, 0)), theo });
      }
      return { pnl: cash + val(S, 0), theo, path };
    }
    const draw = () => {
      const t = V.theme();
      const one = run(st.seed, true);
      let sum = 0, sumT = 0;
      const N = 150;
      for (let k = 0; k < N; k++) { const x = run(1000 + k, false); sum += x.pnl; sumT += x.theo; }
      V.plot(c, [
        { type: 'scatter', mode: 'lines', name: 'hedged straddle P&L (this path)', x: one.path.map((p) => p.t), y: one.path.map((p) => p.pnl), line: { color: t.s[0], width: 2 }, hovertemplate: 'P&L %{y:$,.0f}<extra></extra>' },
        { type: 'scatter', mode: 'lines', name: '½ΓS²(σR² − σI²) accumulated', x: one.path.map((p) => p.t), y: one.path.map((p) => p.theo), line: { color: t.s[1], width: 2 }, hovertemplate: 'theory %{y:$,.0f}<extra></extra>' },
      ], V.layout({ margin: { t: 34 }, legend: { y: 1.08 }, xaxis: { title: { text: 'Days' } }, yaxis: { title: { text: 'P&L (USD, 1 BTC straddle)' }, zeroline: true } }));
      const g0 = G.greeks(S0, S0, st.days / 365, st.iv / 100, 0, 0, 'C');
      r.replaceChildren(h('span', null, 'This path: ', h('b', null, usd(one.pnl))), h('span', null, `Average of ${N} paths: `, h('b', null, usd(sum / N)), ' (theory ', h('b', null, usd(sumT / N)), ')'),
        h('span', null, 'Vega × (σR − σI) ≈ ', h('b', null, usd(2 * g0.vega * (st.rv - st.iv) / 100))));
    };
    const reroll = h('button', { type: 'button', class: 'btn' }, 'New random path');
    reroll.addEventListener('click', () => { st.seed = Math.floor(Math.random() * 1e9); draw(); });
    el.append(controls(slider('Implied vol paid', 10, 120, 1, st.iv, fmtPct0, (v) => { st.iv = v; draw(); }),
      slider('Realized vol delivered', 10, 120, 1, st.rv, fmtPct0, (v) => { st.rv = v; draw(); }),
      sel('Re-hedge', [['1', 'once a day'], ['4', 'every 6 hours'], ['24', 'every hour']], st.steps, (v) => { st.steps = v; draw(); }),
      h('div', { class: 'field' }, h('span', null, ' '), reroll)), c, r);
    draw();
    return draw;
  };

  /* ---------------------------------------------- vanna/volga table */
  W.vannavolga = (el) => {
    const st = { sig: 50, days: 30 };
    const out = h('div', { class: 'table-wrap' });
    const draw = () => {
      const F = 100, T = st.days / 365, s = st.sig / 100;
      const kc = G.strikeFromDelta(0.25, F, T, s, 'C'), kp = G.strikeFromDelta(-0.25, F, T, s, 'P');
      const g = (K, cp) => G.greeks(F, K, T, s, 0, 0, cp);
      const add = (legs) => legs.reduce((acc, [q, gg]) => { for (const k of ['vega', 'vanna', 'volga', 'gamma']) acc[k] = (acc[k] || 0) + q * gg[k]; return acc; }, {});
      const straddle = add([[1, g(F, 'C')], [1, g(F, 'P')]]);
      const rr = add([[1, g(kc, 'C')], [-1, g(kp, 'P')]]);
      const strangle = add([[1, g(kc, 'C')], [1, g(kp, 'P')]]);
      const ratio = strangle.vega / straddle.vega;
      const fly = add([[1, g(kc, 'C')], [1, g(kp, 'P')], [-ratio, g(F, 'C')], [-ratio, g(F, 'P')]]);
      const row = (name, x) => h('tr', null, h('td', { class: 'left' }, name), h('td', null, sci(x.vega / 100, 3)), h('td', null, sci(x.vanna / 100, 3)), h('td', null, sci(x.volga / 1e4, 3)));
      out.replaceChildren(h('table', { class: 'data compact' },
        h('thead', null, h('tr', null, h('th', { class: 'left' }, `Structure (F=100, ${st.days}d, σ=${st.sig}%)`), h('th', null, 'Vega / pt'), h('th', null, 'Vanna / pt'), h('th', null, 'Volga / pt²'))),
        h('tbody', null, row('ATM straddle', straddle), row(`25Δ risk reversal (+C ${kc.toFixed(1)} / −P ${kp.toFixed(1)})`, rr),
          row('25Δ strangle', strangle), row(`Vega-neutral fly (strangle − ${ratio.toFixed(2)}× straddle)`, fly))));
    };
    el.append(controls(slider('Vol', 10, 120, 1, st.sig, fmtPct0, (v) => { st.sig = v; draw(); }),
      slider('Days', 5, 365, 1, st.days, fmtDays, (v) => { st.days = v; draw(); })), out);
    draw();
    return draw;
  };

  /* --------------------------------------------- weekend charm */
  W.weekend = (el) => {
    const st = { sig: 45, days: 7 };
    const out = h('div', { class: 'table-wrap' });
    const draw = () => {
      const s = st.sig / 100, T1 = st.days / 365, T2 = Math.max(st.days - 3, 0.01) / 365;
      out.replaceChildren(h('table', { class: 'data compact' },
        h('thead', null, h('tr', null, h('th', { class: 'left' }, 'Call strike (S=100)'), h('th', null, 'Δ Friday'), h('th', null, 'Δ Monday'), h('th', null, 'Δ drift'), h('th', null, 'Value lost (USD)'))),
        h('tbody', null, [90, 95, 100, 105, 110].map((K) => {
          const a = G.greeks(100, K, T1, s, 0, 0, 'C'), b = G.greeks(100, K, T2, s, 0, 0, 'C');
          return h('tr', null, h('td', { class: 'left' }, String(K)), h('td', null, a.delta.toFixed(3)), h('td', null, b.delta.toFixed(3)),
            h('td', { class: b.delta - a.delta >= 0 ? 'up' : 'down' }, (b.delta - a.delta >= 0 ? '+' : '') + (b.delta - a.delta).toFixed(3)), h('td', null, usd(a.price - b.price)));
        }))));
    };
    el.append(controls(slider('Vol', 10, 120, 1, st.sig, fmtPct0, (v) => { st.sig = v; draw(); }),
      slider('Days to expiry on Friday', 4, 60, 1, st.days, fmtDays, (v) => { st.days = v; draw(); })), out);
    draw();
    return draw;
  };

  /* ------------------------------------------------------ pin risk */
  W.pin = (el) => {
    const c = chart('short');
    const draw = () => {
      const t = V.theme();
      const xs = V.linspace(96, 104, 161);
      const hs = [['1 day', 1 / 365], ['2 hours', 2 / (24 * 365)], ['15 minutes', 0.25 / (24 * 365)]];
      V.plot(c, hs.map(([n, T], i) => ({ type: 'scatter', mode: 'lines', name: n, x: xs, y: xs.map((S) => G.greeks(S, 100, T, 0.4, 0, 0, 'C').delta), line: { color: t.s[i], width: 2 }, hovertemplate: n + ': Δ %{y:.3f}<extra></extra>' })),
        V.layout({ margin: { t: 34 }, legend: { y: 1.08 }, xaxis: { title: { text: 'Spot (strike 100, σ = 40%)' } }, yaxis: { title: { text: 'Call delta' }, range: [-0.02, 1.02] } }));
    };
    el.append(c);
    draw();
    return draw;
  };

  /* --------------------------------------------- weekend gap z */
  W.gap = (el) => {
    const st = { move: 2.0, hours: 64, sig: 60 };
    const r = readout();
    const draw = () => {
      const m = Math.log(1 + st.move / 100), s = st.sig / 100;
      const zc = m / (s * Math.sqrt(st.hours / 24 / 365));
      const z1 = m / (s * Math.sqrt(1 / 252));
      r.replaceChildren(h('span', null, 'z (calendar time, as on the dashboard) ', h('b', null, zc.toFixed(2))),
        h('span', null, 'z if the closure carried one trading day of variance (σ/√252) ', h('b', null, z1.toFixed(2))),
        h('span', null, '1-sd move over the closure at this vol ', h('b', null, '±' + pct(s * Math.sqrt(st.hours / 24 / 365), 2))));
    };
    el.append(controls(slider('Perp move while closed', -15, 15, 0.1, st.move, (v) => (v >= 0 ? '+' : '') + v.toFixed(1) + '%', (v) => { st.move = v; draw(); }),
      slider('Hours closed', 1, 90, 1, st.hours, (v) => v.toFixed(0) + ' h', (v) => { st.hours = v; draw(); }),
      slider('Front implied vol', 10, 150, 1, st.sig, fmtPct0, (v) => { st.sig = v; draw(); })), r);
    draw();
    return draw;
  };

  /* --------------------------------------- inverse (coin) delta */
  W.inverse = (el) => {
    const st = { sig: 55, days: 30 };
    const c = chart();
    const draw = () => {
      const t = V.theme(), F = 48000, T = st.days / 365, s = st.sig / 100;
      const ms = V.linspace(0.3, 2.0, 171);
      const ser = (name, f, i) => ({ type: 'scatter', mode: 'lines', name, x: ms, y: ms.map((m) => f(F * m)), line: { color: t.s[i], width: 2 }, hovertemplate: name + ' %{y:.3f}<extra></extra>' });
      V.plot(c, [
        ser('call: forward delta N(d1)', (K) => G.greeks(F, K, T, s, 0, 0, 'C').delta, 0),
        ser('call: premium-adjusted (coin) delta', (K) => G.inverseDelta(F, K, T, s, 'C'), 1),
        ser('put: forward delta', (K) => G.greeks(F, K, T, s, 0, 0, 'P').delta, 2),
        ser('put: premium-adjusted (coin) delta', (K) => G.inverseDelta(F, K, T, s, 'P'), 3),
      ], V.layout({ margin: { t: 54 }, legend: { y: 1.14 }, xaxis: { title: { text: 'Strike / forward (BTC forward 48,000)' } }, yaxis: { title: { text: 'Delta (BTC per option)' }, zeroline: true } }));
    };
    el.append(controls(slider('Vol', 10, 150, 1, st.sig, fmtPct0, (v) => { st.sig = v; draw(); }),
      slider('Days', 1, 365, 1, st.days, fmtDays, (v) => { st.days = v; draw(); })), c);
    draw();
    return draw;
  };

  /* ------------------------------------ live numbers in the text */
  function fillNumbers() {
    const S = 48000, T = 30 / 365, s = 0.5;
    const c = G.greeks(S, S, T, s, 0, 0, 'C'), p = G.greeks(S, S, T, s, 0, 0, 'P');
    const strad = c.price + p.price, gamma = 2 * c.gamma, thetaDay = (c.theta + p.theta) / 365, vega = (c.vega + p.vega) / 100;
    const be = Math.sqrt(2 * Math.abs(thetaDay) / gamma);
    const set = (k, v) => document.querySelectorAll(`[data-num="${k}"]`).forEach((e) => { e.textContent = v; });
    set('straddle', usd(strad));
    set('straddle_pct', pct(strad / S, 2));
    set('gamma', gamma.toExponential(3));
    set('theta_day', usd(thetaDay));
    set('vega', usd(vega));
    set('be', usd(be));
    set('be_pct', pct(be / S, 2));
    set('move3', usd(0.03 * S));
    set('delta_after', (gamma * 0.03 * S).toFixed(3));
    set('gamma_pnl3', usd(0.5 * gamma * (0.03 * S) ** 2));
    set('net3', usd(0.5 * gamma * (0.03 * S) ** 2 + thetaDay));
    set('gamma_pnl1', usd(0.5 * gamma * (0.01 * S) ** 2));
    set('net1', usd(0.5 * gamma * (0.01 * S) ** 2 + thetaDay));
  }

  /* --------------------------------------------------------- mount */
  function mount(el) {
    if (el.dataset.mounted) return;
    el.dataset.mounted = '1';
    const fn = W[el.dataset.widget];
    if (!fn) return;
    try { const r = fn(el); if (typeof r === 'function') el._redraw = r; } catch (e) { el.appendChild(h('div', { class: 'section-error' }, 'Widget failed: ' + e.message)); console.warn(e); }
  }

  function renderMath() {
    if (typeof renderMathInElement !== 'function') return;
    try {
      renderMathInElement(document.querySelector('.learn-body') || document.body, {
        delimiters: [{ left: '\\[', right: '\\]', display: true }, { left: '\\(', right: '\\)', display: false }],
        throwOnError: false, strict: 'ignore',
      });
    } catch (e) { console.warn('KaTeX', e); }
  }

  function boot() {
    V.installTips();
    const tocDetails = document.querySelector('.toc details');
    if (tocDetails && window.matchMedia('(max-width: 980px)').matches) tocDetails.removeAttribute('open');
    const widgets = [...document.querySelectorAll('[data-widget]')];
    V.initTheme(() => {
      for (const el of widgets) if (el._redraw) { try { el._redraw(); } catch (e) { console.warn(e); } }
    });
    renderMath();
    fillNumbers();
    if ('IntersectionObserver' in window) {
      const io = new IntersectionObserver((ents) => { for (const e of ents) if (e.isIntersecting) mount(e.target); }, { rootMargin: '600px 0px' });
      widgets.forEach((el) => io.observe(el));
    } else {
      widgets.forEach(mount);
    }
    // In-page navigation: lazy widgets above the target would otherwise mount
    // after the jump and push it off screen, so mount them first, then scroll.
    const goTo = (id, smooth) => {
      const target = document.getElementById(id);
      if (!target) return false;
      widgets.forEach((el) => { if (el.compareDocumentPosition(target) & Node.DOCUMENT_POSITION_FOLLOWING) mount(el); });
      requestAnimationFrame(() => target.scrollIntoView({ behavior: smooth ? 'smooth' : 'auto', block: 'start' }));
      return true;
    };
    document.addEventListener('click', (e) => {
      const a = e.target.closest && e.target.closest('a[href^="#"]');
      if (!a || e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey) return;
      const id = decodeURIComponent(a.getAttribute('href').slice(1));
      if (id && goTo(id, true)) { e.preventDefault(); history.replaceState(null, '', '#' + id); }
    });
    if (location.hash.length > 1) goTo(decodeURIComponent(location.hash.slice(1)), false);
    // TOC highlight
    const links = [...document.querySelectorAll('.toc a[href^="#"]')];
    const secs = links.map((a) => document.getElementById(a.getAttribute('href').slice(1))).filter(Boolean);
    if ('IntersectionObserver' in window && secs.length) {
      const io2 = new IntersectionObserver((ents) => {
        for (const e of ents) if (e.isIntersecting) links.forEach((a) => a.classList.toggle('active', a.getAttribute('href') === '#' + e.target.id));
      }, { rootMargin: '-80px 0px -70% 0px' });
      secs.forEach((s) => io2.observe(s));
    }
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
  else boot();
})();
