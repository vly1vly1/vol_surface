// Tests for the pure helpers of docs/assets/app.js (window.VSApp), loaded with
// common.js and greeks.js in a bare node vm context (no DOM, boot() never runs).
// Run: node tests/js/test_app_helpers.mjs      (no npm dependencies; exits non-zero on failure)
//
// Regression tests for the frontend review findings:
// * implied move = straddle / (DF F) = 2 (2N(sd/2) - 1) (and the front-expiry rule >= 2 days)
// * funding read against the dex's fixed baseline
// * Greeks explorer T measured from the build time, not from the venue's as_of
// * the 3-D surface: quoted-strike edges and the "Quoted strikes" clip
// * which pillars come from the quotes

import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import path from 'node:path';
import vm from 'node:vm';

const here = path.dirname(fileURLToPath(import.meta.url));
const assets = path.join(here, '..', '..', 'docs', 'assets');

const noop = () => {};
const documentStub = {
  readyState: 'loading', addEventListener: noop, getElementById: () => null,
  documentElement: { getAttribute: () => 'dark', setAttribute: noop },
};
const ctx = { console, Math, Date, Number, String, Array, Object, JSON, Map, Set, Intl, isFinite, parseFloat };
ctx.window = ctx;
ctx.document = documentStub;
ctx.addEventListener = noop;
vm.createContext(ctx);
for (const f of ['common.js', 'greeks.js', 'app.js']) {
  vm.runInContext(readFileSync(path.join(assets, f), 'utf8'), ctx, { filename: f });
}
const A = ctx.VSApp;
const G = ctx.Greeks;

let checks = 0, failures = 0;
const msgs = [];
function ok(name, cond) { checks++; if (!cond) { failures++; msgs.push(name); } }
function close(name, got, want, tol) {
  ok(`${name}: got ${got}, want ${want}`, Number.isFinite(got) && Number.isFinite(want) && Math.abs(got - want) <= tol);
}

// erf by Abramowitz-Stegun 7.1.26 is too coarse; use the series (converges fast for small x)
function erf(x) {
  let sum = 0, term = x, n = 0;
  while (Math.abs(term) > 1e-17 && n < 200) { sum += term / (2 * n + 1); n++; term *= -x * x / n; }
  return 2 / Math.sqrt(Math.PI) * sum;
}

// ---------------------------------------------------------------- implied move
for (const [sig, days] of [[0.19, 7], [0.61, 30], [1.0, 3], [0.5, 365]]) {
  const T = days / 365, sd = sig * Math.sqrt(T);
  const m = A.moveFromVol(sig, T);
  close(`move(${sig},${days}d) = 2 erf(sd/(2 sqrt2))`, m, 2 * erf(sd / (2 * Math.SQRT2)), 1e-9);
  close(`move(${sig},${days}d) = 2(2N(sd/2)-1)`, m, 2 * (2 * G.normCdf(sd / 2) - 1), 1e-12);
  if (sd < 0.3) ok(`1-sd move ~1.25x the expected move (${sig},${days}d)`, sd / m > 1.24 && sd / m < 1.27);
}
ok('move of a missing vol is NaN', Number.isNaN(A.moveFromVol(NaN, 0.1)) && Number.isNaN(A.moveFromVol(0.5, 0)));

// ---------------------------------------------------------------- front expiry rule (board KPI == desk note)
const exs = [
  { expiry: '2026-12-14', days: 0.68, implied_move_pct: 0.009 },
  { expiry: '2026-12-16', days: 2.7, implied_move_pct: 0.022 },
  { expiry: '2026-12-18', days: 4.7, implied_move_pct: 0.03 },
];
ok('front = first expiry >= 2 days out', A.frontExpiry(exs).expiry === '2026-12-16');
ok('front falls back to the first when all are < 2 days', A.frontExpiry([exs[0]]).expiry === '2026-12-14');
ok('front skips expiries without a move', A.frontExpiry([{ days: 3, implied_move_pct: null }, exs[2]]).expiry === '2026-12-18');
ok('front of nothing is null', A.frontExpiry([]) === null);

// ---------------------------------------------------------------- funding vs the fixed baseline
let f = A.fundingVsBase(0.1095, 0.1095);
ok(`main-dex funding at baseline -> "${f}"`, f[0] === 'baseline' && f[1] === 'at baseline (no premium)');
f = A.fundingVsBase(0.05475, 0.05475);
ok(`xyz funding at baseline -> "${f}"`, f[0] === 'baseline');
f = A.fundingVsBase(0.24945, 0.05475);
ok(`over baseline -> "${f}"`, f[0] === '+19.5 over' && f[1] === '+19.5 pts over baseline');
f = A.fundingVsBase(-0.13868, 0.1095);
ok(`under baseline -> "${f}"`, f[0] === '24.8 under' && f[1] === '24.8 pts under baseline');
f = A.fundingVsBase(0.1, null);
ok(`no baseline -> sign only "${f}"`, f[0] === '' && f[1] === 'longs pay shorts');
ok('no funding -> nothing', A.fundingVsBase(null, 0.1095).join('') === '');

// ---------------------------------------------------------------- Greeks explorer T (GOLD, Sunday build, Friday close)
const asset = { generated_at: '2026-12-13T16:51:13Z', as_of: '2026-12-11T21:00:00Z' };
const mon = { expiry: '2026-12-14', expiry_ts: '2026-12-14T21:00:00Z', T: 3 / 365, days: 3 };
const hours = (Date.parse(mon.expiry_ts) - Date.parse(asset.generated_at)) / 3600e3;
close('T from the build time, not the venue close', A.tFromBuild(asset, mon) * 365 * 24, hours, 1e-9);
ok('T from build < T from the venue as_of', A.tFromBuild(asset, mon) < mon.T - 1.5 / 365);
const noTs = { expiry: '2027-01-08', T: 28 / 365, days: 28 };
const gapD = (Date.parse(asset.generated_at) - Date.parse(asset.as_of)) / 86400e3;
close('fallback without expiry_ts: T - (built - as_of)', A.tFromBuild(asset, noTs) * 365, 28 - gapD, 1e-9);
const crypto = { generated_at: '2026-12-13T16:51:13Z', as_of: '2026-12-13T16:50:00Z' };
close('crypto: as_of ~ build time, T unchanged', A.tFromBuild(crypto, { expiry_ts: '2026-12-14T08:00:00Z', T: 0.0017, days: 0.63 }) * 365,
  (Date.parse('2026-12-14T08:00:00Z') - Date.parse(crypto.generated_at)) / 86400e3, 1e-9);

// ---------------------------------------------------------------- pillar sources
ok('all quotes', A.pillarSources({ atm_iv: 'market', iv25c: 'market', iv25p: 'market', iv10c: 'market', iv10p: 'market' }) === 'ATM quotes · 25Δ quotes · 10Δ quotes');
ok('mixed', A.pillarSources({ atm_iv: 'fit', iv25c: 'market', iv25p: 'fit', iv10c: 'fit', iv10p: 'fit' }) === 'ATM SVI · 25Δ mixed · 10Δ SVI');

// ---------------------------------------------------------------- surface: quoted edges and the "Quoted strikes" clip
// a 60%-vol name, two expiries; the 30d chain only quotes k in [-0.10, +0.08] (narrower than +-2.5 sd = +-0.43)
const svi = (T) => ({ a: 0.36 * T * 0.9, b: 0.1 * Math.sqrt(T), rho: -0.4, m: 0, sigma: 0.2 });
const mkEx = (days, kq) => {
  const T = days / 365;
  const p = svi(T);
  return {
    expiry: `d${days}`, days, T, atm_iv: G.sviIv(0, T, p), svi: p, k_valid: [-2, 2],
    quotes: kq.map((k) => ({ k, mid_iv: G.sviIv(k, T, p), cp: k < 0 ? 'P' : 'C', delta: k < 0 ? -0.3 : 0.3 })),
  };
};
const surfAsset = { expiries: [mkEx(30, [-0.10, -0.05, 0, 0.04, 0.08]), mkEx(90, [-0.6, -0.3, 0, 0.3, 0.5])] };
const fanSd = A.surfaceFan(surfAsset, [30, 90], false);
const fanQ = A.surfaceFan(surfAsset, [30, 90], true);
ok('fan built', fanSd && fanQ && fanSd.x.length === 2 && fanQ.x.length === 2);
if (fanSd && fanQ) {
  const sd30 = surfAsset.expiries[0].atm_iv * Math.sqrt(30 / 365);
  close('±2.5 sd row spans -2.5 sd', Math.log(fanSd.x[0][0]), -2.5 * sd30, 1e-9);
  close('±2.5 sd row spans +2.5 sd', Math.log(fanSd.x[0][fanSd.x[0].length - 1]), 2.5 * sd30, 1e-9);
  ok('the ±2.5 sd row reaches past the quotes (the review finding)', Math.log(fanSd.x[0][0]) < -0.10 && Math.log(fanSd.x[0][60]) > 0.08);
  close('edge line: lowest quoted strike', Math.log(fanSd.edges[0][1]), -0.10, 1e-12);
  close('edge line: highest quoted strike', Math.log(fanSd.edges[0][3]), 0.08, 1e-12);
  close('"Quoted strikes" clips the row low end', Math.log(fanQ.x[0][0]), -0.10, 1e-12);
  close('"Quoted strikes" clips the row high end', Math.log(fanQ.x[0][fanQ.x[0].length - 1]), 0.08, 1e-12);
  close('edge z is the surface value there', fanSd.edges[0][2], 100 * G.sviIv(-0.10, 30 / 365, svi(30 / 365)), 1e-9);
}
const qd = A.quotedDelta({ quotes: [{ cp: 'P', delta: -0.1 }, { cp: 'C', delta: 0.05 }, { cp: 'C', delta: 0.4 }] });
ok(`quoted delta range in call-delta terms ${qd}`, qd && Math.abs(qd[0] - 0.05) < 1e-12 && Math.abs(qd[1] - 0.9) < 1e-12);
ok('quoted k range needs 2 quotes', A.quotedK({ quotes: [{ k: 0.1 }] }) === null);

ok('stale threshold is a few hourly builds', A.STALE_HOURS >= 2 && A.STALE_HOURS <= 6);
ok('day label', A.dayLabel('2026-12-16') === 'Wed 16 Dec');

if (failures) {
  console.error(`FAIL: ${failures}/${checks} checks failed`);
  for (const m of msgs) console.error('  ' + m);
  process.exit(1);
}
console.log(`ok: ${checks} checks passed (app.js helpers)`);
