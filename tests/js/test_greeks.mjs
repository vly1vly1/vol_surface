// Tests for docs/assets/greeks.js (the JS twin of volsurf/core/black.py).
// Run: node tests/js/test_greeks.mjs     (no npm dependencies; exits non-zero on failure)
//
// * normal CDF / inverse vs scipy reference values
// * every Greek vs central finite differences (of the price, or of an analytic
//   lower-order Greek for third-order ones) on a grid covering b = 0 (Black-76),
//   b = r (no dividends), b = r - q (yield) and discounted Black-76 (r > 0, b = 0)
// * put-call parity (price, delta, dual delta) and call/put symmetry of gamma/vega/...
// * implied vol round trip price -> IV -> price
// * strikeFromDelta, inverseDelta, SVI helpers, degenerate inputs

import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const G = require('../../docs/assets/greeks.js');

let failures = 0;
let checks = 0;
const failMsgs = [];

function fail(msg) {
  failures++;
  if (failMsgs.length < 40) failMsgs.push(msg);
}

function close(name, got, want, rtol, atol) {
  checks++;
  const ok = Number.isFinite(got) && Number.isFinite(want) &&
    Math.abs(got - want) <= atol + rtol * Math.max(Math.abs(got), Math.abs(want));
  if (!ok) fail(`${name}: got ${got}, want ${want} (rtol ${rtol}, atol ${atol})`);
  return ok;
}

function truthy(name, cond) {
  checks++;
  if (!cond) fail(name);
}

// ------------------------------------------------------------ normal dist
{
  const xs = [-10, -7.5, -5, -3, -1.5, -0.5, 0, 0.3, 1, 2.5, 4, 6];
  const ref = [7.61985302416047e-24, 3.1908916729108844e-14, 2.866515718791933e-07,
    0.0013498980316300933, 0.06680720126885807, 0.3085375387259869, 0.5,
    0.6179114221889526, 0.8413447460685429, 0.9937903346742238, 0.9999683287581669,
    0.9999999990134123];
  xs.forEach((x, i) => close(`normCdf(${x})`, G.normCdf(x), ref[i], 1e-12, 1e-16));
  const ps = [1e-10, 1e-6, 0.001, 0.02, 0.1, 0.25, 0.5, 0.75, 0.975, 0.999999];
  const pref = [-6.361340902404056, -4.753424308822899, -3.090232306167813,
    -2.053748910631823, -1.2815515655446004, -0.6744897501960817, 0.0,
    0.6744897501960817, 1.959963984540054, 4.753424308817087];
  ps.forEach((p, i) => close(`normInv(${p})`, G.normInv(p), pref[i], 1e-9, 1e-12));
  for (let p = 0.0005; p < 1; p += 0.0137) close(`normCdf(normInv(${p}))`, G.normCdf(G.normInv(p)), p, 1e-12, 1e-15);
  truthy('normCdf symmetric', Math.abs(G.normCdf(1.234) + G.normCdf(-1.234) - 1) < 1e-15);
}

// ------------------------------------------------------- greeks vs finite differences
const S0 = 100;
const strikes = [70, 100, 130];
const Ts = [0.05, 0.5, 2.0];
const sigmas = [0.15, 0.6, 1.2];
const carries = [
  { r: 0.0, b: 0.0, label: 'b=0 (crypto Black-76)' },
  { r: 0.05, b: 0.05, label: 'b=r' },
  { r: 0.05, b: 0.02, label: 'b=r-q' },
  { r: 0.03, b: 0.0, label: 'discounted Black-76' },
];
const cps = ['C', 'P'];

const P = (S, K, T, s, r, b, cp) => G.price(S, K, T, s, r, b, cp);
const Gk = (S, K, T, s, r, b, cp) => G.greeks(S, K, T, s, r, b, cp);

for (const K of strikes) for (const T of Ts) for (const sig of sigmas) for (const { r, b, label } of carries) for (const cp of cps) {
  const tag = `${cp} K=${K} T=${T} s=${sig} ${label}`;
  const g = Gk(S0, K, T, sig, r, b, cp);

  // every documented key is present and finite
  // (elasticity is NaN for a numerically worthless option, price <= 1e-12 max(S, K), as in black.py)
  const worthless = g.price <= 1e-12 * Math.max(S0, K);
  for (const key of G.GREEK_KEYS) truthy(`${tag}: key ${key} finite`, Number.isFinite(g[key]) || (key === 'elasticity' && worthless));
  close(`${tag}: price matches price()`, g.price, P(S0, K, T, sig, r, b, cp), 1e-14, 1e-14);

  // Richardson-extrapolated central differences: error O(h^4), so tolerances can be tight.
  const D1 = (fn, h) => { const d = (hh) => (fn(hh) - fn(-hh)) / (2 * hh); return (4 * d(h / 2) - d(h)) / 3; };
  const D2 = (fn, h) => { const f0 = fn(0); const d = (hh) => (fn(hh) - 2 * f0 + fn(-hh)) / (hh * hh); return (4 * d(h / 2) - d(h)) / 3; };
  const DX = (fn, h1, h2) => {   // mixed second derivative d2/dx dy
    const d = (a, c) => (fn(a, c) - fn(a, -c) - fn(-a, c) + fn(-a, -c)) / (4 * a * c);
    return (4 * d(h1 / 2, h2 / 2) - d(h1, h2)) / 3;
  };
  const scale = S0;               // dollar scale for absolute floors
  const hS = 2e-3 * S0, hs = 1e-3, hT = Math.min(5e-4, T / 20), hr = 1e-3, hK = 2e-3 * K;
  const f = (dS = 0, ds = 0, dT = 0, dr = 0, dK = 0) =>
    P(S0 + dS, K + dK, T + dT, sig + ds, r + dr, b + dr, cp);   // rho: b moves with r

  // first order, from the price
  close(`${tag}: delta`, g.delta, D1((h) => f(h), hS), 1e-7, 1e-10);
  close(`${tag}: vega`, g.vega, D1((h) => f(0, h), hs), 1e-7, 1e-9 * scale);
  close(`${tag}: theta`, g.theta, -D1((h) => f(0, 0, h), hT), 1e-7, 1e-9 * scale);
  close(`${tag}: rho`, g.rho, D1((h) => f(0, 0, 0, h), hr), 1e-7, 1e-9 * scale);
  close(`${tag}: dual_delta`, g.dual_delta, D1((h) => f(0, 0, 0, 0, h), hK), 1e-7, 1e-10);

  // second order, from the price
  close(`${tag}: gamma`, g.gamma, D2((h) => f(h), hS), 1e-6, 1e-10);
  close(`${tag}: volga`, g.volga, D2((h) => f(0, h), hs), 1e-6, 1e-8 * scale);
  close(`${tag}: dual_gamma`, g.dual_gamma, D2((h) => f(0, 0, 0, 0, h), hK), 1e-6, 1e-10);
  close(`${tag}: vanna`, g.vanna, DX((a, c) => f(a, c), hS, hs), 1e-5, 1e-9);

  // third order / cross, from analytic lower-order Greeks
  const ga = (dS = 0, ds = 0, dT = 0) => Gk(S0 + dS, K, T + dT, sig + ds, r, b, cp);
  close(`${tag}: charm`, g.charm, -D1((h) => ga(0, 0, h).delta, hT), 1e-6, 1e-9);
  close(`${tag}: veta`, g.veta, -D1((h) => ga(0, 0, h).vega, hT), 1e-6, 1e-8 * scale);
  close(`${tag}: speed`, g.speed, D1((h) => ga(h).gamma, hS), 1e-6, 1e-12);
  close(`${tag}: zomma`, g.zomma, D1((h) => ga(0, h).gamma, hs), 1e-6, 1e-11);
  close(`${tag}: color`, g.color, -D1((h) => ga(0, 0, h).gamma, hT), 1e-6, 1e-10);
  close(`${tag}: ultima`, g.ultima, D1((h) => ga(0, h).volga, hs), 1e-6, 1e-8 * scale);
  close(`${tag}: vanna (from delta)`, g.vanna, D1((h) => ga(0, h).delta, hs), 1e-7, 1e-10);

  // definitions
  if (worthless) truthy(`${tag}: elasticity NaN when worthless`, Number.isNaN(g.elasticity));
  else close(`${tag}: elasticity`, g.elasticity, g.delta * S0 / g.price, 1e-12, 1e-12);
  const [d1, d2] = G.d1d2(S0, K, T, sig, b);
  close(`${tag}: d1`, g.d1, d1, 1e-14, 1e-14);
  close(`${tag}: d2`, g.d2, d2, 1e-14, 1e-14);
  close(`${tag}: prob_itm`, g.prob_itm, G.normCdf((cp === 'C' ? 1 : -1) * d2), 1e-14, 1e-15);
  // dual_gamma / df is the risk-neutral density of S_T at K (lognormal here)
  const dens = Math.exp(-0.5 * d2 * d2) / (K * sig * Math.sqrt(T) * Math.sqrt(2 * Math.PI));
  close(`${tag}: dual_gamma = df * lognormal pdf`, g.dual_gamma / Math.exp(-r * T), dens, 1e-12, 1e-15);
}

// ----------------------------------------------------- put-call parity & symmetry
for (const K of [50, 90, 100, 115, 250]) for (const T of [0.01, 0.3, 3]) for (const sig of [0.05, 0.4, 2.5]) for (const { r, b, label } of carries) {
  const tag = `parity K=${K} T=${T} s=${sig} ${label}`;
  const c = Gk(S0, K, T, sig, r, b, 'C'), p = Gk(S0, K, T, sig, r, b, 'P');
  const carry = Math.exp((b - r) * T), disc = Math.exp(-r * T);
  close(`${tag}: C-P`, c.price - p.price, S0 * carry - K * disc, 1e-11, 1e-10);
  close(`${tag}: dC-dP`, c.delta - p.delta, carry, 1e-12, 1e-13);
  close(`${tag}: dualC-dualP`, c.dual_delta - p.dual_delta, -disc, 1e-12, 1e-13);
  for (const key of ['gamma', 'vega', 'vanna', 'volga', 'speed', 'zomma', 'color', 'veta', 'ultima', 'dual_gamma']) {
    close(`${tag}: ${key} call==put`, c[key], p[key], 1e-12, 1e-14);
  }
  close(`${tag}: probC+probP`, c.prob_itm + p.prob_itm, 1, 1e-14, 1e-14);
  // BSM PDE: theta + 1/2 s^2 S^2 gamma + b S delta - r V = 0
  for (const g of [c, p]) {
    close(`${tag}: BSM PDE`, g.theta + 0.5 * sig * sig * S0 * S0 * g.gamma + b * S0 * g.delta - r * g.price, 0, 1e-9, 1e-9 * S0);
  }
}

// ------------------------------------------------------------ implied vol round trip
{
  let n = 0, skipped = 0;
  for (const sig of [0.05, 0.12, 0.3, 0.8, 1.5, 3.0]) for (const T of [1 / 365, 7 / 365, 0.25, 1, 3]) for (const m of [0.3, 0.5, 0.8, 0.95, 1, 1.05, 1.25, 2, 3]) for (const df of [1, 0.97]) for (const cp of ['C', 'P']) {
    const F = 48000, K = F * m;
    const px = G.black76(F, K, T, sig, cp, df);
    const intrinsic = df * Math.max((cp === 'C' ? 1 : -1) * (F - K), 0);
    // Prices with no meaningful time value cannot be inverted in double precision.
    if (px - intrinsic < 1e-10 * F) { skipped++; continue; }
    const iv = G.impliedVolBlack76(px, F, K, T, cp, df);
    const back = G.black76(F, K, T, iv, cp, df);
    n++;
    close(`IV round trip ${cp} s=${sig} T=${T.toFixed(4)} K/F=${m} df=${df}`, back, px, 1e-8, 0);
    if ((px - intrinsic) > 1e-6 * F) close(`IV recovers sigma ${cp} s=${sig} T=${T.toFixed(4)} K/F=${m}`, iv, sig, 1e-6, 0);
  }
  truthy(`IV round trip ran on enough cases (${n} run, ${skipped} skipped)`, n > 300);
  // generalized-BSM form too
  for (const { r, b } of carries) for (const cp of ['C', 'P']) {
    const px = G.price(100, 105, 0.4, 0.33, r, b, cp);
    close(`impliedVol r=${r} b=${b} ${cp}`, G.impliedVol(px, 100, 105, 0.4, r, b, cp), 0.33, 1e-9, 0);
  }
  // no-arbitrage violations -> NaN
  truthy('IV below intrinsic is NaN', Number.isNaN(G.impliedVolBlack76(1.0, 100, 90, 0.5, 'C', 1)));
  truthy('IV above upper bound is NaN', Number.isNaN(G.impliedVolBlack76(101, 100, 90, 0.5, 'C', 1)));
  truthy('IV of zero price is NaN', Number.isNaN(G.impliedVolBlack76(0, 100, 90, 0.5, 'P', 1)));
  truthy('IV with T<=0 is NaN', Number.isNaN(G.impliedVolBlack76(2, 100, 100, 0, 'C', 1)));
  const vec = G.impliedVolVec([G.black76(100, 90, 0.5, 0.4, 'P'), -1, G.black76(100, 110, 0.5, 0.5, 'C')], 100, [90, 95, 110], 0.5, ['P', 'P', 'C']);
  close('impliedVolVec[0]', vec[0], 0.4, 1e-9, 0);
  truthy('impliedVolVec[1] NaN', Number.isNaN(vec[1]));
  close('impliedVolVec[2]', vec[2], 0.5, 1e-9, 0);
}

// ------------------------------------------------------------ delta tools
{
  for (const sig of [0.2, 0.6, 1.1]) for (const T of [2 / 365, 0.1, 1]) for (const dl of [0.05, 0.25, 0.5, 0.75, 0.95]) {
    const F = 1500;
    const Kc = G.strikeFromDelta(dl, F, T, sig, 'C');
    close(`strikeFromDelta call d=${dl}`, G.greeks(F, Kc, T, sig, 0, 0, 'C').delta, dl, 1e-10, 1e-12);
    const Kp = G.strikeFromDelta(-dl, F, T, sig, 'P');
    close(`strikeFromDelta put d=-${dl}`, G.greeks(F, Kp, T, sig, 0, 0, 'P').delta, -dl, 1e-10, 1e-12);
    // 25-delta put strike == 75-delta call strike
    if (dl === 0.25) close('25d put == 75d call strike', Kp, G.strikeFromDelta(0.75, F, T, sig, 'C'), 1e-12, 0);
    // forward (undiscounted) delta, as black.strike_from_delta: df is accepted but does not enter
    close(`strikeFromDelta ignores df d=${dl}`, G.strikeFromDelta(dl, F, T, sig, 'C', 0.98), Kc, 1e-15, 0);
    // a positive put delta is read as its magnitude
    close(`strikeFromDelta put magnitude d=${dl}`, G.strikeFromDelta(dl, F, T, sig, 'P'), Kp, 1e-15, 0);
  }
  truthy('strikeFromDelta out of range -> NaN', Number.isNaN(G.strikeFromDelta(1.2, 100, 0.5, 0.5, 'C')));

  for (const K of [30000, 48000, 70000]) for (const cp of ['C', 'P']) {
    const F = 48000, T = 0.2, sig = 0.55;
    const g = G.greeks(F, K, T, sig, 0, 0, cp);
    const inv = G.inverseDelta(F, K, T, sig, cp);
    close(`inverseDelta ${cp} K=${K}`, inv, g.delta - g.price / F, 1e-13, 1e-15);
    // FD definition: d(V_coin)/dF * F = dV/dF - V/F, i.e. the coin-margined hedge in coins
    const h = 1e-3 * F;
    const vc = (Fx) => G.black76(Fx, K, T, sig, cp) / Fx;
    const dvc = (hh) => (vc(F + hh) - vc(F - hh)) / (2 * hh);
    close(`inverseDelta FD ${cp} K=${K}`, inv, F * (4 * dvc(h / 2) - dvc(h)) / 3, 1e-7, 1e-10);
    if (cp === 'C') close(`inverse call delta = K/F N(d2) K=${K}`, inv, K / F * G.normCdf(g.d2), 1e-12, 1e-15);
  }
}

// ------------------------------------------------------------ SVI helpers
{
  const p = { a: 0.01, b: 0.1, rho: -0.4, m: 0.02, sigma: 0.15 };
  close('sviW at m', G.sviW(0.02, p), 0.01 + 0.1 * 0.15, 1e-14, 0);
  close('sviIv', G.sviIv(0.0, 0.5, p), Math.sqrt(G.sviW(0, p) / 0.5), 1e-14, 0);
  // g(k) vs finite-difference definition
  const k = -0.1, h = 1e-4;
  const w = G.sviW(k, p), w1 = (G.sviW(k + h, p) - G.sviW(k - h, p)) / (2 * h);
  const w2 = (G.sviW(k + h, p) - 2 * w + G.sviW(k - h, p)) / (h * h);
  const gFD = (1 - k * w1 / (2 * w)) ** 2 - (w1 * w1 / 4) * (1 / w + 0.25) + w2 / 2;
  close('sviG vs FD', G.sviG(k, p), gFD, 1e-6, 1e-8);
}

// ------------------------------------------------------------ degenerate inputs
{
  const c = G.greeks(100, 90, 0, 0.5, 0, 0, 'C');
  close('expired call price', c.price, 10, 0, 1e-12);
  close('expired call delta', c.delta, 1, 0, 0);
  close('expired call gamma', c.gamma, 0, 0, 0);
  const p = G.greeks(100, 90, 0, 0.5, 0, 0, 'P');
  close('expired put price', p.price, 0, 0, 0);
  close('expired put delta', p.delta, 0, 0, 0);
  truthy('cp accepts +1/-1', G.price(100, 100, 1, 0.2, 0, 0, 1) === G.price(100, 100, 1, 0.2, 0, 0, 'C'));
  truthy('cp accepts lower case', G.price(100, 100, 1, 0.2, 0, 0, 'p') === G.price(100, 100, 1, 0.2, 0, 0, -1));
  let threw = false;
  try { G.price(100, 100, 1, 0.2, 0, 0, 'X'); } catch (e) { threw = true; }
  truthy('bad cp throws', threw);
  truthy('snake_case aliases exist', G.implied_vol === G.impliedVol && G.inverse_delta === G.inverseDelta && G.strike_from_delta === G.strikeFromDelta && G.d1_d2 === G.d1d2);
}

// ------------------------------------------------------------ report
if (failures) {
  console.error(`FAIL: ${failures} of ${checks} checks failed`);
  for (const m of failMsgs) console.error('  - ' + m);
  process.exit(1);
} else {
  console.log(`OK: ${checks} checks passed`);
}
