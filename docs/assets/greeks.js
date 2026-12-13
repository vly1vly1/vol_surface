/*
 * greeks.js — the JavaScript twin of volsurf/core/black.py.
 *
 * Generalized Black–Scholes–Merton with cost of carry b (Haug's formulation):
 *   b = r        stock without dividends
 *   b = r - q    continuous yield q (index, ETF, FX)
 *   b = 0        Black-76 on a forward/future (pass S = F); crypto with r = 0 too
 *
 *   d1 = [ln(S/K) + (b + sigma^2/2) T] / (sigma sqrt(T)),   d2 = d1 - sigma sqrt(T)
 *   C  = S e^{(b-r)T} N(d1) - K e^{-rT} N(d2)
 *   P  = K e^{-rT} N(-d2) - S e^{(b-r)T} N(-d1)
 *
 * UNITS (identical to DESIGN.md §4 and black.py):
 *   S, K, price ........ USD (per 1 unit of underlying)
 *   T .................. years (ACT/365);  sigma, r, b ... decimals per year
 *   delta .............. per $1 of S              gamma ...... per $1 per $1
 *   vega ............... USD per 1.00 vol (divide by 100 for per vol-point)
 *   theta .............. USD per YEAR of calendar time (divide by 365 for per day)
 *   rho ................ USD per 1.00 rate, with b moving 1:1 with r (b = r - q)
 *   vanna .............. dDelta/dsigma, per 1.00 vol
 *   volga (vomma) ...... dVega/dsigma, USD per vol^2
 *   charm .............. dDelta/dt, per year       veta ....... dVega/dt, per year
 *   speed .............. dGamma/dS, per $1^3       zomma ...... dGamma/dsigma
 *   color .............. dGamma/dt, per year       ultima ..... dVolga/dsigma, per vol^3
 *   dual_delta ......... dV/dK                     dual_gamma . d2V/dK2 (x 1/df = risk-neutral density)
 *   elasticity ......... delta * S / V (lambda, leverage)
 *   prob_itm ........... N(d2) for calls, N(-d2) for puts (risk-neutral)
 *
 * Works as a browser global (window.Greeks) and as a CommonJS module (node).
 * No dependencies.
 */
(function (root, factory) {
  'use strict';
  if (typeof module === 'object' && module && module.exports) {
    module.exports = factory();
  } else {
    root.Greeks = factory();
  }
}(typeof self !== 'undefined' ? self : this, function () {
  'use strict';

  var SQRT2PI = 2.5066282746310002;
  var EPS = 2.220446049250313e-16;

  /* ---------------------------------------------------------------- normal */

  function normPdf(x) {
    return Math.exp(-0.5 * x * x) / SQRT2PI;
  }

  /* Cumulative normal via erfc: N(x) = erfc(-x/sqrt2)/2, with W. J. Cody's
     rational Chebyshev approximations (Math. Comp. 1969; the CALERF routine
     behind most libm/scipy erf implementations). Full RELATIVE precision in
     the lower tail (measured vs scipy.special.ndtr: <= 4e-13 relative down to
     N = 1e-300, ~1e-16 near the centre), which matters for deep-OTM premiums
     and for keeping this file in step with black.py (tests/test_js_parity.py). */
  var CA = [3.16112374387056560e00, 1.13864154151050156e02, 3.77485237685302021e02,
            3.20937758913846947e03, 1.85777706184603153e-1];
  var CB = [2.36012909523441209e01, 2.44024637934444173e02, 1.28261652607737228e03,
            2.84423683343917062e03];
  var CC = [5.64188496988670089e-1, 8.88314979438837594e00, 6.61191906371416295e01,
            2.98635138197400131e02, 8.81952221241769090e02, 1.71204761263407058e03,
            2.05107837782607147e03, 1.23033935479799725e03, 2.15311535474403846e-8];
  var CD = [1.57449261107098347e01, 1.17693950891312499e02, 5.37181101862009858e02,
            1.62138957456669019e03, 3.29079923573345963e03, 4.36261909014324716e03,
            3.43936767414372164e03, 1.23033935480374942e03];
  var CP = [3.05326634961232344e-1, 3.60344899949804439e-1, 1.25781726111229246e-1,
            1.60837851487422766e-2, 6.58749161529837803e-4, 1.63153871373020978e-2];
  var CQ = [2.56852019228982242e00, 1.87295284992346725e00, 5.27905102951428412e-1,
            6.05183413124413191e-2, 2.33520497626869185e-3];
  var INV_SQRTPI = 5.6418958354775628695e-1;

  /* erf(y) for |y| < 0.5 */
  function erfSmall(y) {
    var ysq = y * y, xn = CA[4] * ysq, xd = ysq;
    for (var i = 0; i < 3; i++) { xn = (xn + CA[i]) * ysq; xd = (xd + CB[i]) * ysq; }
    return y * (xn + CA[3]) / (xd + CB[3]);
  }

  /* erfc(y) for y >= 0.5 (exp(-y^2) split in two factors to avoid cancellation) */
  function erfcPos(y) {
    var r, xn, xd, i;
    if (y <= 4) {
      xn = CC[8] * y; xd = y;
      for (i = 0; i < 7; i++) { xn = (xn + CC[i]) * y; xd = (xd + CD[i]) * y; }
      r = (xn + CC[7]) / (xd + CD[7]);
    } else {
      var z = 1 / (y * y);
      xn = CP[5] * z; xd = z;
      for (i = 0; i < 4; i++) { xn = (xn + CP[i]) * z; xd = (xd + CQ[i]) * z; }
      r = z * (xn + CP[4]) / (xd + CQ[4]);
      r = (INV_SQRTPI - r) / y;
    }
    var ysq = Math.trunc(y * 16) / 16, del = (y - ysq) * (y + ysq);
    return Math.exp(-ysq * ysq) * Math.exp(-del) * r;
  }

  function normCdf(x) {
    if (x !== x) return NaN;
    var y = -x / Math.SQRT2;
    if (Math.abs(y) < 0.5) return 0.5 * (1 - erfSmall(y));
    if (y > 0) return y > 26.6 ? 0 : 0.5 * erfcPos(y);
    return y < -6.1 ? 1 : 1 - 0.5 * erfcPos(-y);
  }

  /* Inverse cumulative normal: Acklam's rational approximation refined by one
     Halley step on the accurate normCdf (relative error ~1e-15). */
  var IA = [-3.969683028665376e+01, 2.209460984245205e+02, -2.759285104469687e+02,
            1.383577518672690e+02, -3.066479806614716e+01, 2.506628277459239e+00];
  var IB = [-5.447609879822406e+01, 1.615858368580409e+02, -1.556989798598866e+02,
            6.680131188771972e+01, -1.328068155288572e+01];
  var IC = [-7.784894002430293e-03, -3.223964580411365e-01, -2.400758277161838e+00,
            -2.549732539343734e+00, 4.374664141464968e+00, 2.938163982698783e+00];
  var ID = [7.784695709041462e-03, 3.224671290700398e-01, 2.445134137142996e+00,
            3.754408661907416e+00];

  function normInv(p) {
    if (!(p > 0 && p < 1)) {
      if (p === 0) return -Infinity;
      if (p === 1) return Infinity;
      return NaN;
    }
    var plow = 0.02425, q, r, x;
    if (p < plow) {
      q = Math.sqrt(-2 * Math.log(p));
      x = (((((IC[0] * q + IC[1]) * q + IC[2]) * q + IC[3]) * q + IC[4]) * q + IC[5]) /
          ((((ID[0] * q + ID[1]) * q + ID[2]) * q + ID[3]) * q + 1);
    } else if (p <= 1 - plow) {
      q = p - 0.5;
      r = q * q;
      x = (((((IA[0] * r + IA[1]) * r + IA[2]) * r + IA[3]) * r + IA[4]) * r + IA[5]) * q /
          (((((IB[0] * r + IB[1]) * r + IB[2]) * r + IB[3]) * r + IB[4]) * r + 1);
    } else {
      q = Math.sqrt(-2 * Math.log(1 - p));
      x = -(((((IC[0] * q + IC[1]) * q + IC[2]) * q + IC[3]) * q + IC[4]) * q + IC[5]) /
           ((((ID[0] * q + ID[1]) * q + ID[2]) * q + ID[3]) * q + 1);
    }
    // One Halley refinement step (uses the upper tail for p > 0.5 to keep precision).
    // normCdf(-x) is the upper tail computed without cancellation.
    var err = p > 0.5 ? (1 - p) - normCdf(-x) : normCdf(x) - p;
    var u = err * SQRT2PI * Math.exp(x * x / 2);
    x = x - u / (1 + x * u / 2);
    return x;
  }

  /* ------------------------------------------------------------- helpers */

  /** 'C'/'c'/'call'/+1 -> +1 ; 'P'/'p'/'put'/-1 -> -1 */
  function cpSign(cp) {
    if (cp === 1 || cp === -1) return cp;
    if (typeof cp === 'string' && cp.length) {
      var c = cp.charAt(0).toUpperCase();
      if (c === 'C') return 1;
      if (c === 'P') return -1;
    }
    throw new Error('cp must be "C"/"P" or +1/-1, got ' + String(cp));
  }

  function isDegenerate(T, sigma) {
    return !(T > 0) || !(sigma > 0) || sigma * Math.sqrt(T) < 1e-12;
  }

  /** [d1, d2] of the generalized BSM model. */
  function d1d2(S, K, T, sigma, b) {
    var v = sigma * Math.sqrt(T);
    var d1 = (Math.log(S / K) + (b + 0.5 * sigma * sigma) * T) / v;
    return [d1, d1 - v];
  }

  /* --------------------------------------------------------------- price */

  /** Option value (USD). cp: 'C'/'P' or +1/-1. */
  function price(S, K, T, sigma, r, b, cp) {
    var w = cpSign(cp);
    var carry = Math.exp((b - r) * T), disc = Math.exp(-r * T);
    if (isDegenerate(T, sigma)) {
      // Deterministic limit: discounted intrinsic on the carry-forward.
      return Math.max(w * (S * carry - K * disc), 0);
    }
    var dd = d1d2(S, K, T, sigma, b);
    return w * (S * carry * normCdf(w * dd[0]) - K * disc * normCdf(w * dd[1]));
  }

  /** Black-76 on a forward: df * undiscounted Black price. */
  function black76(F, K, T, sigma, cp, df) {
    if (df === undefined || df === null) df = 1.0;
    return df * price(F, K, T, sigma, 0, 0, cp);
  }

  /* ---------------------------------------------------------- implied vol */

  /* Brent's method (Numerical Recipes zbrent). Returns NaN if not bracketed. */
  function brent(f, a, b, tol, maxIter) {
    var fa = f(a), fb = f(b);
    if (!(isFinite(fa) && isFinite(fb))) return NaN;
    if (fa === 0) return a;
    if (fb === 0) return b;
    if (fa * fb > 0) return NaN;
    var c = a, fc = fa, d = b - a, e = d;
    for (var i = 0; i < maxIter; i++) {
      if (fb * fc > 0) { c = a; fc = fa; d = b - a; e = d; }
      if (Math.abs(fc) < Math.abs(fb)) { a = b; b = c; c = a; fa = fb; fb = fc; fc = fa; }
      var tol1 = 2 * EPS * Math.abs(b) + 0.5 * tol;
      var xm = 0.5 * (c - b);
      if (Math.abs(xm) <= tol1 || fb === 0) return b;
      if (Math.abs(e) >= tol1 && Math.abs(fa) > Math.abs(fb)) {
        var s = fb / fa, p, q, rr;
        if (a === c) {
          p = 2 * xm * s; q = 1 - s;
        } else {
          q = fa / fc; rr = fb / fc;
          p = s * (2 * xm * q * (q - rr) - (b - a) * (rr - 1));
          q = (q - 1) * (rr - 1) * (s - 1);
        }
        if (p > 0) q = -q;
        p = Math.abs(p);
        var min1 = 3 * xm * q - Math.abs(tol1 * q), min2 = Math.abs(e * q);
        if (2 * p < Math.min(min1, min2)) { e = d; d = p / q; } else { d = xm; e = d; }
      } else {
        d = xm; e = d;
      }
      a = b; fa = fb;
      b += Math.abs(d) > tol1 ? d : (xm >= 0 ? tol1 : -tol1);
      fb = f(b);
    }
    return b;
  }

  /* Undiscounted Black-76 value from sqrt(total variance). */
  function blackUndisc(F, K, sqrtw, w) {
    var d1 = (Math.log(F / K) + 0.5 * sqrtw * sqrtw) / sqrtw;
    return w * (F * normCdf(w * d1) - K * normCdf(w * (d1 - sqrtw)));
  }

  /*
   * Implied vol from an UNDISCOUNTED Black-76 price u (= price / df); the same
   * algorithm as black.py's _iv_undiscounted so the two agree to ~1e-9:
   * (1) reject u outside max(w(F-K),0) < u < (F call | K put); (2) convert an
   * in-the-money price to its out-of-the-money twin by parity (removes the
   * intrinsic value and its cancellation error); (3) Brent on
   * g(s) = ln black(s) - ln u_otm over [lo, hi]; (4) at most two guarded Newton
   * steps on g (g' = vega / price) to polish.
   */
  function ivUndiscounted(u, F, K, T, w, lo, hi, tol) {
    if (!(isFinite(u) && isFinite(F) && isFinite(K) && isFinite(T) && isFinite(lo) && isFinite(hi))) return NaN;
    if (!(F > 0 && K > 0 && T > 0 && u > 0 && lo > 0 && hi > lo)) return NaN;
    var intrinsic = Math.max(w * (F - K), 0), upper = w > 0 ? F : K;
    if (u <= intrinsic || u >= upper) return NaN;
    var uo = u, wo = w;
    if (w * (F - K) > 0) { uo = u - w * (F - K); wo = -w; }
    if (!(uo > 0) || uo >= (wo > 0 ? F : K)) return NaN;
    var sqT = Math.sqrt(T), logTarget = Math.log(uo);
    var g = function (s) { return Math.log(Math.max(blackUndisc(F, K, s * sqT, wo), 1e-300)) - logTarget; };
    var gLo = g(lo), gHi = g(hi);
    if (gLo === 0) return lo;
    if (gHi === 0) return hi;
    if (!(isFinite(gLo) && isFinite(gHi)) || gLo > 0 || gHi < 0) return NaN;
    var s = brent(g, lo, hi, tol, 200);
    if (!(s > 0)) return NaN;
    var gs = g(s);
    for (var i = 0; i < 2 && gs !== 0; i++) {
      var sw = s * sqT, model = blackUndisc(F, K, sw, wo);
      var d1 = (Math.log(F / K) + 0.5 * sw * sw) / sw;
      var vega = F * normPdf(d1) * sqT;
      if (!(model > 1e-300 && vega > 0)) break;
      var sNew = s - gs * model / vega;
      if (!(sNew >= lo && sNew <= hi)) break;
      var gNew = g(sNew);
      if (Math.abs(gNew) >= Math.abs(gs)) break;
      s = sNew; gs = gNew;
    }
    return s;
  }

  /**
   * Implied volatility (decimal) of a generalized-BSM price. Returns NaN when
   * the price is on/outside the no-arbitrage band (intrinsic < p < upper), for
   * T <= 0, or when the vol lies outside [lo, hi].
   * opts: {lo: 1e-4, hi: 10, tol: 1e-12}
   */
  function impliedVol(p, S, K, T, r, b, cp, opts) {
    opts = opts || {};
    var lo = opts.lo !== undefined ? opts.lo : 1e-4;
    var hi = opts.hi !== undefined ? opts.hi : 10.0;
    var tol = opts.tol !== undefined ? opts.tol : 1e-12;
    var w = cpSign(cp);
    if (!(isFinite(p) && isFinite(S) && isFinite(K) && isFinite(T) && isFinite(r) && isFinite(b)) || !(T > 0)) return NaN;
    var df = Math.exp(-r * T), F = S * Math.exp(b * T);
    return ivUndiscounted(p / df, F, K, T, w, lo, hi, tol);
  }

  /** IV from a (discounted) Black-76 price on forward F: price = df * black(F, K, T, sigma). */
  function impliedVolBlack76(p, F, K, T, cp, df, opts) {
    if (df === undefined || df === null) df = 1.0;
    if (!(df > 0) || !isFinite(df) || !isFinite(p)) return NaN;
    opts = opts || {};
    return ivUndiscounted(p / df, F, K, T, cpSign(cp),
      opts.lo !== undefined ? opts.lo : 1e-4, opts.hi !== undefined ? opts.hi : 10.0,
      opts.tol !== undefined ? opts.tol : 1e-12);
  }

  /** Vectorized (array) Black-76 IV; robust > fast. cp may be an array or scalar. */
  function impliedVolVec(prices, F, K, T, cp, df) {
    var out = new Array(prices.length);
    for (var i = 0; i < prices.length; i++) {
      var Ki = Array.isArray(K) ? K[i] : K;
      var ci = Array.isArray(cp) ? cp[i] : cp;
      var Ti = Array.isArray(T) ? T[i] : T;
      try { out[i] = impliedVolBlack76(prices[i], F, Ki, Ti, ci, df); } catch (e) { out[i] = NaN; }
    }
    return out;
  }

  /* --------------------------------------------------------------- greeks */

  var GREEK_KEYS = ['price', 'delta', 'gamma', 'vega', 'theta', 'rho', 'vanna', 'volga',
                    'charm', 'veta', 'speed', 'zomma', 'color', 'ultima', 'dual_delta',
                    'dual_gamma', 'elasticity', 'd1', 'd2', 'prob_itm'];

  /**
   * All Greeks of the generalized BSM model, units as documented at the top of
   * this file (theta/charm/veta/color are per YEAR of calendar time, vega etc.
   * per 1.00 vol, rho per 1.00 rate with b moving with r).
   */
  function greeks(S, K, T, sigma, r, b, cp) {
    var w = cpSign(cp);
    var carry = Math.exp((b - r) * T), disc = Math.exp(-r * T);
    var out = {};
    if (isDegenerate(T, sigma)) {
      // At expiry (or zero vol): deterministic payoff; higher Greeks vanish.
      var fwd = S * carry, itm = w * (fwd - K * disc) > 0;
      var v0 = Math.max(w * (fwd - K * disc), 0);
      for (var j = 0; j < GREEK_KEYS.length; j++) out[GREEK_KEYS[j]] = 0;
      out.price = v0;
      out.delta = itm ? w * carry : 0;
      out.dual_delta = itm ? -w * disc : 0;
      out.prob_itm = itm ? 1 : 0;
      out.d1 = out.d2 = itm ? w * Infinity : -w * Infinity;
      out.elasticity = v0 > 0 ? out.delta * S / v0 : NaN;
      return out;
    }
    var sqT = Math.sqrt(T), v = sigma * sqT;
    var dd = d1d2(S, K, T, sigma, b), d1 = dd[0], d2 = dd[1];
    var nd1 = normPdf(d1), nd2 = normPdf(d2);
    var Nwd1 = normCdf(w * d1), Nwd2 = normCdf(w * d2);
    var Sc = S * carry, Kd = K * disc;

    var p = w * (Sc * Nwd1 - Kd * Nwd2);
    var delta = w * carry * Nwd1;
    var gamma = carry * nd1 / (S * v);
    var vega = Sc * nd1 * sqT;
    var theta = -Sc * nd1 * sigma / (2 * sqT) - w * (b - r) * Sc * Nwd1 - w * r * Kd * Nwd2;
    var rho = w * K * T * disc * Nwd2;                       // b moves with r
    var vanna = -carry * nd1 * d2 / sigma;
    var volga = vega * d1 * d2 / sigma;
    var dd1dT = b / v - d2 / (2 * T);                        // d(d1)/dT
    var charm = -carry * (nd1 * dd1dT + w * (b - r) * Nwd1); // dDelta/dt = -dDelta/dT
    var veta = vega * (r - b + b * d1 / v - (1 + d1 * d2) / (2 * T));
    var speed = -gamma * (1 + d1 / v) / S;
    var zomma = gamma * (d1 * d2 - 1) / sigma;
    var color = gamma * (r - b + b * d1 / v + (1 - d1 * d2) / (2 * T));
    var ultima = vega / (sigma * sigma) * (d1 * d1 * d2 * d2 - d1 * d1 - d2 * d2 - d1 * d2);
    var dualDelta = -w * disc * Nwd2;
    var dualGamma = disc * nd2 / (K * v);

    out.price = p;
    out.delta = delta;
    out.gamma = gamma;
    out.vega = vega;
    out.theta = theta;
    out.rho = rho;
    out.vanna = vanna;
    out.volga = volga;
    out.charm = charm;
    out.veta = veta;
    out.speed = speed;
    out.zomma = zomma;
    out.color = color;
    out.ultima = ultima;
    out.dual_delta = dualDelta;
    out.dual_gamma = dualGamma;
    // Same threshold as black.py: leverage of a numerically worthless option is undefined.
    out.elasticity = p > 1e-12 * Math.max(S, K) ? delta * S / p : NaN;
    out.d1 = d1;
    out.d2 = d2;
    out.prob_itm = Nwd2;
    return out;
  }

  /* --------------------------------------------------------- delta tools */

  /**
   * Strike with a given FORWARD (undiscounted) Black delta, exactly as
   * black.strike_from_delta: call delta N(d1) in (0, 1), put delta N(d1) - 1
   * in (-1, 0); for puts a positive input is read as its magnitude (0.25 with
   * cp 'P' == -0.25). This is the delta convention of 25-delta risk reversals
   * and of the delta axis. `df` does not enter an undiscounted delta; it is
   * accepted for signature symmetry only.
   *   K = F exp(-d1 sigma sqrt(T) + sigma^2 T / 2),  d1 = N^-1(delta_call)
   */
  function strikeFromDelta(delta, F, T, sigma, cp, df) {   // eslint-disable-line no-unused-vars
    var w = cpSign(cp);
    var target = w > 0 ? delta : 1 - Math.abs(delta);  // N(d1)
    if (!(target > 0 && target < 1) || !(F > 0) || !(T > 0) || !(sigma > 0)) return NaN;
    var d1 = normInv(target);
    var v = sigma * Math.sqrt(T);
    return F * Math.exp(-d1 * v + 0.5 * v * v);
  }

  /**
   * Coin-margined (inverse, e.g. Deribit BTC) delta: premium-adjusted forward
   * delta = dV/dF - V/F, with V the USD Black-76 price (r = 0). Measured in
   * coins of underlying per option. For a call this equals (K/F) N(d2).
   */
  function inverseDelta(F, K, T, sigma, cp) {
    var w = cpSign(cp);
    var g = greeks(F, K, T, sigma, 0, 0, w);
    return g.delta - g.price / F;
  }

  /* --------------------------------------------------- SVI (raw) helpers */
  /* Not part of black.py, but shared by the dashboard and the learn page.
     p = {a, b, rho, m, sigma}; k = ln(K/F); w = total implied variance. */

  function sviW(k, p) {
    var x = k - p.m;
    return p.a + p.b * (p.rho * x + Math.sqrt(x * x + p.sigma * p.sigma));
  }

  function sviIv(k, T, p) {
    var w = sviW(k, p);
    return w > 0 && T > 0 ? Math.sqrt(w / T) : NaN;
  }

  /* Gatheral's butterfly factor g(k); g >= 0 everywhere <=> no butterfly arbitrage. */
  function sviG(k, p) {
    var x = k - p.m, s = Math.sqrt(x * x + p.sigma * p.sigma);
    var w = p.a + p.b * (p.rho * x + s);
    var w1 = p.b * (p.rho + x / s);
    var w2 = p.b * p.sigma * p.sigma / (s * s * s);
    if (!(w > 0)) return NaN;
    var t = 1 - k * w1 / (2 * w);
    return t * t - (w1 * w1 / 4) * (1 / w + 0.25) + w2 / 2;
  }

  return {
    // normal distribution
    normCdf: normCdf, normPdf: normPdf, normInv: normInv,
    // model
    cpSign: cpSign, d1d2: d1d2, price: price, black76: black76,
    impliedVol: impliedVol, impliedVolBlack76: impliedVolBlack76, impliedVolVec: impliedVolVec,
    greeks: greeks, GREEK_KEYS: GREEK_KEYS.slice(),
    strikeFromDelta: strikeFromDelta, inverseDelta: inverseDelta,
    brent: brent,
    // svi helpers
    sviW: sviW, sviIv: sviIv, sviG: sviG,
    // snake_case aliases matching black.py
    d1_d2: d1d2, implied_vol: impliedVol, implied_vol_black76: impliedVolBlack76,
    implied_vol_vec: impliedVolVec, strike_from_delta: strikeFromDelta,
    inverse_delta: inverseDelta, norm_cdf: normCdf, norm_pdf: normPdf, norm_inv: normInv
  };
}));
