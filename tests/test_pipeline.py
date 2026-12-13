"""End-to-end pipeline on the offline fixtures (surface -> analytics -> narrative -> JSON).

Builds BTC (Deribit inverse), HYPE (Deribit linear + Bybit cross overlay) and MU
(CBOE American chain + Hyperliquid 1m candle at the close) exactly as the CLI
does, minus the network, and checks schema completeness (DESIGN.md §7), strict
JSON (no NaN/Infinity), sanity bounds and static no-arbitrage. Also covers
expiry selection, the sanitizer, history, stale/error fallback through
``build.run`` with a fake fetcher, event detection and the narrative helpers.
"""
from __future__ import annotations

import json
import math
import pathlib
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

from volsurf import analytics, build, narrative, surface
from volsurf.config import PARAMS, UNIVERSE_BY_ID
from volsurf.core.black import GREEK_KEYS
from volsurf.core.svi import SVIParams, svi_iv
from volsurf.sources import bybit, cboe, deribit
from volsurf.sources import hyperliquid as hl
from volsurf.types import Candle, OptionChain, OptionQuote

FX = pathlib.Path(__file__).parent / "fixtures"
NOW = datetime(2026, 12, 13, 14, 25, tzinfo=timezone.utc)
DAY_MS = 86_400_000
HOUR_MS = 3_600_000


def load(name):
    return json.loads((FX / name).read_text())


def synth_candles(n: int, interval_ms: int, end: datetime, s0: float, sigma: float, ppy: float, seed: int):
    """Completed GBM candles ending just before ``end``."""
    rng = np.random.default_rng(seed)
    end_ms = int(end.timestamp() * 1000) // interval_ms * interval_ms
    t0 = end_ms - n * interval_ms
    out, px = [], s0
    for i in range(n):
        steps = px * np.exp(np.cumsum(sigma * math.sqrt(1 / (ppy * 24)) * rng.standard_normal(24)))
        o, c = px, float(steps[-1])
        out.append(Candle(t=t0 + i * interval_ms, T=t0 + (i + 1) * interval_ms - 1, o=o,
                          h=float(max(o, steps.max())), l=float(min(o, steps.min())), c=c, v=1.0, n=1))
        px = c
    return out


@pytest.fixture(scope="module")
def inputs():
    main = hl.parse_meta_and_ctxs(load("hl_meta_and_ctxs_main.json"), as_of=NOW)
    xyz = hl.parse_meta_and_ctxs(load("hl_meta_and_ctxs_xyz.json"), dex="xyz", as_of=NOW)
    btc = deribit.parse_book_summary(load("deribit_book_summary_btc.json"), "BTC-", "BTC", "inverse", 47797.6)
    hype = deribit.parse_book_summary(load("deribit_book_summary_usdc.json"), "HYPE_USDC-", "HYPE", "linear", 61.3)
    mu = cboe.parse_cboe(load("cboe_MU.json"), "MU")
    by = bybit.parse_bybit(load("bybit_tickers_hype.json"))
    c1m = hl.candle_at(hl.parse_candles(load("hl_candles_xyz_MU_1m.json")), int(mu.as_of.timestamp() * 1000))
    return {
        "BTC": dict(chain=btc, perp=main["BTC"], kw={}),
        "HYPE": dict(chain=hype, perp=main["HYPE"], kw={"cross_chains": [by]}),
        "MU": dict(chain=mu, perp=xyz["xyz:MU"], kw={"px_at_asof": c1m.c, "px_interval": "1m"}),
    }


@pytest.fixture(scope="module")
def assets(inputs):
    out = {}
    for i, (aid, inp) in enumerate(inputs.items()):
        s0 = inp["perp"].mid
        daily = synth_candles(200, DAY_MS, NOW, s0, 0.6, 365, seed=10 + i)
        hourly = synth_candles(24 * 30, HOUR_MS, NOW, s0, 0.6, 365 * 24, seed=20 + i)
        a = build.build_asset(UNIVERSE_BY_ID[aid], inp["chain"], inp["perp"], now=NOW, daily=daily,
                              hourly=hourly, **inp["kw"])
        out[aid] = build.sanitize(a)
    return out


ASSET_KEYS = {"id", "name", "class", "status", "generated_at", "as_of", "blurb", "caveats", "warnings", "venue",
              "hl", "ratio", "weekend", "expiries", "term", "cm30", "events", "surface", "probabilities",
              "greeks_atm", "realized", "vrp30", "desk_note"}
VENUE_KEYS = {"name", "symbol", "spot", "settlement", "exercise", "iv30_venue"}
HL_KEYS = {"symbol", "mid", "mark", "oracle", "funding_hourly", "funding_ann", "open_interest", "day_ntl_vlm",
           "prev_day_px", "chg24h", "px_at_venue_asof"}
EXPIRY_KEYS = {"expiry", "expiry_ts", "T", "days", "forward", "forward_hl", "df", "r_implied", "fwd_method", "atm_iv",
               "rr25", "bf25", "rr10", "bf10", "skew_slope", "straddle", "implied_move_pct", "fwd_vol", "event",
               "fit_rmse_volpts", "n_quotes", "svi", "arb", "quotes", "fit", "density"}
QUOTE_KEYS = {"K", "K_hl", "k", "cp", "bid", "ask", "bid_iv", "mid_iv", "ask_iv", "venue_iv", "delta", "vega", "oi",
              "volume"}
TERM_KEYS = {"days", "T", "atm_iv", "fwd_vol", "rr25", "bf25", "implied_move_pct", "carry", "event"}
REALIZED_KEYS = {"history_days", "cc", "estimators_30d", "hourly_7d", "cone", "series"}
MANIFEST_ROW_KEYS = {"id", "name", "class", "status", "hl_symbol", "venue", "venue_symbol", "as_of", "hl_mid",
                     "chg24h", "funding_ann", "atm30", "rr25_30", "bf25_30", "rv30", "vrp30", "front_move_pct",
                     "n_expiries", "message"}


# ----------------------------------------------------------------------------
# schema and strict JSON
# ----------------------------------------------------------------------------
@pytest.mark.parametrize("aid", ["BTC", "HYPE", "MU"])
def test_asset_schema_complete(assets, aid):
    a = assets[aid]
    assert ASSET_KEYS <= set(a), ASSET_KEYS - set(a)
    assert a["id"] == aid and a["status"] == "ok"
    assert VENUE_KEYS <= set(a["venue"]) and HL_KEYS <= set(a["hl"])
    assert a["expiries"], "no expiries"
    for e in a["expiries"]:
        assert EXPIRY_KEYS <= set(e), EXPIRY_KEYS - set(e)
        assert {"a", "b", "rho", "m", "sigma"} == set(e["svi"])
        assert {"butterfly_ok", "min_g", "calendar_ok"} <= set(e["arb"])
        for q in e["quotes"]:
            assert QUOTE_KEYS <= set(q), QUOTE_KEYS - set(q)
        assert all(len(e["fit"][key]) == surface.FIT_POINTS for key in ("k", "K", "K_hl", "iv", "delta"))
        d = e["density"]
        assert {"K", "K_hl", "pdf", "cdf"} <= set(d)
        assert len(d["K"]) == len(d["K_hl"]) == len(d["pdf"]) == len(d["cdf"]) == PARAMS.density_points
    n = len(a["expiries"])
    assert TERM_KEYS <= set(a["term"])
    assert all(len(a["term"][key]) == n for key in TERM_KEYS)
    assert {"atm_iv", "rr25", "bf25"} <= set(a["cm30"])
    for grid, axis in (("moneyness", "k"), ("delta", "delta")):
        g = a["surface"][grid]
        assert len(g["iv"]) == len(g["days"]) and all(len(row) == len(g[axis]) for row in g["iv"])
    assert len(a["surface"]["moneyness"]["m"]) == len(a["surface"]["moneyness"]["k"])
    assert a["probabilities"] and {"expiry", "days", "range1sd_hl", "levels"} <= set(a["probabilities"][0])
    g = a["greeks_atm"]
    assert {"expiry", "days", "S", "K", "sigma", "r", "b", "call", "put"} <= set(g)
    assert set(GREEK_KEYS) <= set(g["call"]) and set(GREEK_KEYS) <= set(g["put"])
    assert REALIZED_KEYS <= set(a["realized"])
    assert {"windows", "min", "p25", "p50", "p75", "max", "current"} <= set(a["realized"]["cone"])
    assert 3 <= len(a["desk_note"]) <= 7 and all(isinstance(s, str) and s for s in a["desk_note"])
    row = build.manifest_row(UNIVERSE_BY_ID[aid], a, "ok")
    assert MANIFEST_ROW_KEYS <= set(row)
    assert row["n_expiries"] == n and row["atm30"] == a["cm30"]["atm_iv"]


@pytest.mark.parametrize("aid", ["BTC", "HYPE", "MU"])
def test_strict_json_roundtrip(assets, aid):
    s = build.dumps(assets[aid])                 # allow_nan=False: raises on any NaN/inf
    assert "NaN" not in s and "Infinity" not in s
    assert ": " not in s[:200]                   # compact separators
    back = json.loads(s)
    assert back["id"] == aid
    assert all(ts.endswith("Z") for ts in (back["generated_at"], back["as_of"]))


# ----------------------------------------------------------------------------
# sanity bounds
# ----------------------------------------------------------------------------
@pytest.mark.parametrize("aid", ["BTC", "HYPE", "MU"])
def test_sanity_bounds(assets, aid):
    a = assets[aid]
    ratio = a["ratio"]
    assert 0.95 < ratio < 1.05
    ex = a["expiries"]
    assert all(x["T"] < y["T"] for x, y in zip(ex, ex[1:]))
    for e in ex:
        assert 0.2 < e["atm_iv"] < 2.0, (e["expiry"], e["atm_iv"])
        assert -0.4 < e["rr25"] < 0.4 and -0.05 < e["bf25"] < 0.2
        assert e["fit_rmse_volpts"] < 3.0
        assert 0 < e["implied_move_pct"] < 0.5
        assert e["forward_hl"] == pytest.approx(e["forward"] * ratio, rel=1e-5)
        assert e["arb"]["butterfly_ok"] and e["arb"]["vertical_ok"]
        for q in e["quotes"]:
            assert q["K_hl"] == pytest.approx(q["K"] * ratio, rel=1e-5)
            assert q["bid_iv"] is None or q["ask_iv"] is None or q["bid_iv"] <= q["mid_iv"] <= q["ask_iv"]
            assert (0.0 <= q["delta"] <= 1.0) if q["cp"] == "C" else (-1.0 <= q["delta"] <= 0.0)
            assert q["vega"] >= 0
            assert (q["K"] >= e["forward"]) == (q["cp"] == "C")       # OTM only
        d = e["density"]
        pdf, cdf, K = np.array(d["pdf"]), np.array(d["cdf"]), np.array(d["K"])
        assert np.all(pdf >= 0) and np.all(np.diff(cdf) >= -1e-9) and 0 <= cdf[0] and cdf[-1] <= 1
        assert d["mass"] + d["tail_lo"] + d["tail_hi"] == pytest.approx(1.0, abs=1e-4)
        assert d["mass"] > 0.9
        # integrating the pdf over the grid recovers the body mass
        assert float(np.trapezoid(pdf, K)) == pytest.approx(d["mass"], abs=0.03)
    for p in a["probabilities"]:
        lv = p["levels"]
        assert all(x["level_hl"] < y["level_hl"] for x, y in zip(lv, lv[1:]))
        assert all(x["p_below"] <= y["p_below"] + 1e-9 for x, y in zip(lv, lv[1:]))
        for x in lv:
            assert x["p_above"] + x["p_below"] == pytest.approx(1.0, abs=1e-4)
            assert 0 <= x["p_touch_approx"] <= 1
        assert p["range1sd_hl"][0] < p["forward_hl"] < p["range1sd_hl"][1]
    # constant-maturity 30d sits inside the quoted term structure
    atms = [e["atm_iv"] for e in ex]
    assert min(atms) - 0.02 <= a["cm30"]["atm_iv"] <= max(atms) + 0.02
    # realized from the synthetic 60 % GBM history
    assert a["realized"]["cc"]["30d"] == pytest.approx(0.6, rel=0.35)
    assert a["vrp30"] == pytest.approx(a["cm30"]["atm_iv"] - a["realized"]["cc"]["30d"], abs=2e-5)


def test_crypto_and_equity_forwards(assets):
    for aid in ("BTC", "HYPE"):
        assert all(e["fwd_method"] == "venue" and e["df"] == 1 and e["r_implied"] is None
                   for e in assets["BTC"]["expiries"])
        assert assets[aid]["weekend"] is None
    mu = assets["MU"]
    assert all(e["fwd_method"] == "pcp_fixed_rate" for e in mu["expiries"])
    assert all(e["r_implied"] == pytest.approx(PARAMS.rate_fallback) for e in mu["expiries"])
    assert mu["venue"]["exercise"] == "american"
    w = mu["weekend"]
    assert w["active"] and w["hours"] > 24          # Friday close -> Sunday
    assert w["move_pct"] == pytest.approx(mu["hl"]["mid"] / mu["hl"]["px_at_venue_asof"] - 1, rel=1e-3)
    # MU: the settled 2026-12-11 expiry in the fixture is never used
    assert "2026-12-11" not in [e["expiry"] for e in mu["expiries"]]


def test_hype_bybit_cross_overlay(assets):
    rows = [r for e in assets["HYPE"]["expiries"] for r in e.get("cross") or []]
    assert rows, "no Bybit overlay rows"
    for r in rows:
        assert r["venue"] == "bybit" and r["cp"] in ("C", "P")
        assert 0.2 < r["iv"] < 3.0 and r["K_hl"] > 0


def test_greeks_atm_parity(assets):
    for aid, a in assets.items():
        g = a["greeks_atm"]
        S, K, r, b, T = g["S"], g["K"], g["r"], g["b"], g["T"]
        carry = math.exp((b - r) * T)
        # put-call parity of the generalized BSM prices and deltas
        assert g["call"]["price"] - g["put"]["price"] == pytest.approx(S * carry - K * math.exp(-r * T),
                                                                       rel=1e-3, abs=1e-3 * S)
        assert g["call"]["delta"] - g["put"]["delta"] == pytest.approx(carry, rel=1e-4)
        assert g["call"]["gamma"] == pytest.approx(g["put"]["gamma"], rel=1e-4)
        # the expiry nearest 30 days, ATM strike
        days = [e["days"] for e in a["expiries"]]
        assert abs(g["days"] - 30) == pytest.approx(min(abs(d - 30) for d in days), abs=0.01)
        assert abs(math.log(K / S)) < 0.1


def test_surface_grid_masks_unsupported_wings(inputs):
    w: list[str] = []
    sls = surface.build_slices(inputs["MU"]["chain"], NOW, warnings=w)
    grids = surface.surface_grids(sls)
    k = np.array(grids["moneyness"]["k"])
    S = [s for s in sls if s.days >= PARAMS.surface_min_days]
    for s, row in zip(S, grids["moneyness"]["iv"]):
        row = np.array([np.nan if v is None else v for v in row], dtype=float)
        lo, hi = s.k_valid
        assert np.all(np.isnan(row[(k < lo) | (k > hi)]))
        assert np.all(np.isfinite(row[(k >= lo) & (k <= hi)]))
    assert np.all(np.isfinite(np.array(grids["delta"]["iv"], dtype=float)))


# ----------------------------------------------------------------------------
# slices: arbitrage repair, density, quote filters, expiry selection
# ----------------------------------------------------------------------------
def test_arbfree_refit_repairs_wing_arbitrage():
    """A 3-day SPY-like smile fitted with its vertex beyond the last quote and a wing on
    Lee's bound: fine on the quotes, a negative density just outside them."""
    T = 0.00822
    bad = SVIParams(a=-0.001084, b=1.00463, rho=0.99079, m=0.0881, sigma=0.00909)
    k = np.linspace(-0.061, 0.033, 40)
    iv = np.asarray(svi_iv(k, T, bad), dtype=float)
    kv = surface.valid_k_range(bad, T, k.min(), k.max())
    assert not surface.arb_check(bad, kv)["ok"]
    res = surface.arbfree_refit(bad, k, iv, T, np.ones_like(k), np.linspace(*kv, 301))
    assert res is not None
    p2, rmse = res
    kv2 = surface.valid_k_range(p2, T, k.min(), k.max())
    chk = surface.arb_check(p2, (min(kv[0], kv2[0]), max(kv[1], kv2[1])))
    assert chk["ok"], chk
    assert rmse < 1.0                                     # vol pts: the repair barely moves the quotes
    assert p2.b * (1 + abs(p2.rho)) <= 2.0


def test_slice_density_is_a_distribution():
    T, F = 0.25, 100.0
    p = SVIParams(a=0.01, b=0.08, rho=-0.4, m=0.02, sigma=0.15)
    kv = surface.valid_k_range(p, T, -0.3, 0.25)
    d = surface.slice_density(p, F, kv, 241)
    assert np.all(d["pdf"] >= 0)
    assert d["mass"] + d["tail_lo"] + d["tail_hi"] == pytest.approx(1.0, abs=1e-12)
    assert d["mass"] > 0.96                                       # >= +-3 sd of a skewed smile
    assert d["mean_body"] == pytest.approx(F, rel=0.02)          # martingale: E[S_T] ~ F
    assert np.all(np.diff(d["cdf"]) >= 0)
    assert surface.svi_cdf(np.array([0.0]), p)[0] == pytest.approx(d["cdf"][np.argmin(np.abs(d["k"]))], abs=0.01)


def test_drop_price_floor_runs():
    def row(K, cp, bid, ask):
        return {"K": K, "cp": cp, "bid": bid, "ask": ask, "mid": 0.5 * (bid + ask)}
    rows = [row(80, "P", 0.02, 0.03), row(85, "P", 0.02, 0.03), row(90, "P", 0.10, 0.12), row(95, "P", 0.5, 0.6),
            row(105, "C", 0.6, 0.7), row(110, "C", 0.1, 0.14), row(115, "C", 0.02, 0.03), row(120, "C", 0.02, 0.03),
            row(125, "C", 0.02, 0.03)]
    kept = surface._drop_price_floor_runs(rows)
    assert [r["K"] for r in kept] == [85, 90, 95, 105, 110, 115]


def _chain_with_expiries(as_of: datetime, days: list[float], venue: str = "deribit") -> OptionChain:
    quotes = []
    for d in days:
        e = as_of + timedelta(days=d)
        for K in range(70, 135, 5):
            quotes.append(OptionQuote(venue=venue, symbol=f"X-{d}-{K}", underlying="X", expiry=e, strike=float(K),
                                      cp="P" if K < 100 else "C", bid=1.0, ask=1.1))
    return OptionChain(venue=venue, underlying="X", as_of=as_of, spot=100.0, quotes=quotes)


def test_select_expiries_priority_and_eligibility():
    as_of = datetime(2026, 12, 13, 8, 0, tzinfo=timezone.utc)          # a Sunday
    days = [0.1, 1, 2, 3, 4, 5, 6, 12, 19, 26, 47, 75, 103, 138, 194, 285, 376, 900]
    far = max(d for d in days if d <= PARAMS.max_years * 365)
    chain = _chain_with_expiries(as_of, days)
    order = surface.select_expiries(chain, as_of + timedelta(hours=1))
    got = [round((e - as_of).total_seconds() / 86400, 1) for e in order]
    assert 0.1 not in got                                    # below min_days / already settled
    assert 900 not in got                                    # beyond max_years
    assert len(got) == len(set(got))
    assert got[:3] == [1.0, 2.0, far]                        # tier 0: first two + furthest
    tier_dailies = got.index(3.0)
    assert all(got.index(d) < tier_dailies for d in (12.0, 19.0, 26.0))    # weeklies before dailies
    # too few two-sided quotes -> not eligible
    thin = _chain_with_expiries(as_of, [10])
    thin.quotes = thin.quotes[: 2 * PARAMS.min_quotes_per_slice - 1]
    assert surface.select_expiries(thin, as_of) == []


def test_is_monthly_conventions():
    from datetime import date
    assert surface.is_monthly(date(2027, 1, 15), "cboe")          # third Friday
    assert surface.is_monthly(date(2026, 12, 18), "cboe")
    assert not surface.is_monthly(date(2027, 1, 8), "cboe")
    assert surface.is_monthly(date(2027, 1, 29), "deribit")       # last Friday
    assert not surface.is_monthly(date(2027, 1, 15), "deribit")


# ----------------------------------------------------------------------------
# analytics
# ----------------------------------------------------------------------------
def test_detect_events_flags_the_kink_only():
    base = 0.5
    Ts = np.array([3, 5, 10, 17, 24, 31, 59]) / 365.0
    w = base * base * Ts
    w[2:] += 0.08 ** 2                       # an 8 % 1-sd event between T=5d and T=10d
    flags, fv, base_var = analytics.detect_events(list(Ts), list(w))
    assert flags == [False, False, True, False, False, False, False]
    assert math.sqrt(base_var) == pytest.approx(base, rel=1e-6)
    move = math.sqrt(max(0.0, (w[2] - w[1]) - base_var * (Ts[2] - Ts[1])))
    assert move == pytest.approx(0.08, rel=1e-6)
    # a flat term structure has no event; one depressed slice does not create one
    flags, _, _ = analytics.detect_events(list(Ts), list(base * base * Ts))
    assert not any(flags)
    w2 = base * base * Ts
    w2[3] *= 0.93
    assert not any(analytics.detect_events(list(Ts), list(w2))[0])


def test_trading_years_skips_nights_weekends_and_holidays():
    fri_close = datetime(2026, 12, 11, 21, 0, tzinfo=timezone.utc)    # 16:00 ET
    mon_close = datetime(2026, 12, 14, 21, 0, tzinfo=timezone.utc)
    assert analytics.trading_years(fri_close, mon_close) == pytest.approx(1 / 252)
    # Christmas Friday 2026-12-25 is a holiday: Thu close -> Mon close is one session
    thu = datetime(2026, 12, 24, 21, 0, tzinfo=timezone.utc)
    mon = datetime(2026, 12, 28, 21, 0, tzinfo=timezone.utc)
    assert analytics.trading_years(thu, mon) == pytest.approx(1 / 252)
    assert analytics.trading_years(mon, thu) == 0.0


def test_forward_vols_and_calendar_arbitrage_nan():
    fv = analytics.forward_vols([0.1, 0.2, 0.3], [0.004, 0.012, 0.010])
    assert fv[0] == pytest.approx(0.2) and fv[1] == pytest.approx(math.sqrt(0.08))
    assert math.isnan(fv[2])                 # total variance falls -> no forward vol


def test_weekend_block():
    as_of = datetime(2026, 12, 11, 21, 0, tzinfo=timezone.utc)
    now = as_of + timedelta(hours=40)
    assert analytics.weekend_block("deribit", as_of, now, 100.0, 101.0, 100.0, 0.5) is None
    w = analytics.weekend_block("cboe", as_of, now, 100.0, 102.0, 100.0, 0.5)
    assert w["active"] and w["hours"] == pytest.approx(40.0)
    assert w["move_pct"] == pytest.approx(0.02)
    assert w["z"] == pytest.approx(math.log(1.02) / (0.5 * math.sqrt(40 / 8760)))


# ----------------------------------------------------------------------------
# narrative
# ----------------------------------------------------------------------------
def test_human_date_and_note_robustness(assets):
    assert narrative.human_date("2026-12-18") == "Fri 18 Dec"
    assert narrative.human_date("2027-01-04") == "Mon 4 Jan"
    assert narrative.desk_note({}) == [] or isinstance(narrative.desk_note({}), list)
    note = " ".join(assets["MU"]["desk_note"])
    assert "Fri 18 Dec" in note and "±" in note
    assert "Micron" in note
    for s in assets["BTC"]["desk_note"]:
        assert "buy" not in s.lower().split() and "sell" not in s.lower().split()   # explains, never recommends


# ----------------------------------------------------------------------------
# sanitizer, history, run() with stale / error fallback
# ----------------------------------------------------------------------------
def test_sanitize_rounding_and_types():
    out = build.sanitize({"atm_iv": 0.123456789, "forward": 47797.61234, "x": float("nan"), "y": np.float64(2.5),
                          "n": np.int64(3), "flag": np.bool_(True), "cc": {"7d": 0.6123456},
                          "t": datetime(2026, 12, 13, 14, 0, tzinfo=timezone.utc), "z": [float("inf"), 1e-12]})
    assert out["atm_iv"] == 0.12346                 # vols: 5 decimals
    assert out["forward"] == 47797.6                # prices: 6 significant figures
    assert out["cc"]["7d"] == 0.61235               # nested under a vol key
    assert out["x"] is None and out["z"][0] is None
    assert type(out["y"]) is float and type(out["n"]) is int and out["flag"] is True
    assert out["t"] == "2026-12-13T14:00:00Z"
    with pytest.raises(TypeError):
        build.sanitize({"bad": object()})


def test_update_history_append_replace_cap():
    def asset(t, atm):
        return {"status": "ok", "generated_at": t, "hl": {"mid": 100.0}, "cm30": {"atm_iv": atm}, "expiries": []}
    h = build.update_history({}, {"BTC": asset("2026-12-13T10:00:00Z", 0.5)})
    h = build.update_history(h, {"BTC": asset("2026-12-13T10:30:00Z", 0.51)})     # < 45 min: replace
    assert len(h["BTC"]) == 1 and h["BTC"][0]["atm30"] == 0.51
    h = build.update_history(h, {"BTC": asset("2026-12-13T11:30:00Z", 0.52),
                                 "MU": {**asset("2026-12-13T11:30:00Z", 0.7), "status": "stale"}})
    assert len(h["BTC"]) == 2 and "MU" not in h                                     # stale never appended
    from volsurf.config import Params
    small = Params(history_max_points=3)
    for i in range(5):
        h = build.update_history(h, {"BTC": asset(f"2026-12-14T{10 + i:02d}:00:00Z", 0.5)}, small)
    assert len(h["BTC"]) == 3 and h["BTC"][-1]["t"] == "2026-12-14T14:00:00Z"


class FakeFetcher:
    """Serves the fixtures; anything for ``broken`` ids raises (simulated outage)."""

    def __init__(self, inputs, broken=()):
        self.inp, self.broken = inputs, set(broken)

    def _get(self, spec):
        if spec.id in self.broken or spec.id not in self.inp:
            raise ConnectionError(f"simulated outage for {spec.id}")
        return self.inp[spec.id]

    def perp(self, spec):
        return self._get(spec)["perp"]

    def chain_for(self, spec):
        return self._get(spec)["chain"]

    def chain(self, venue, symbol, **kw):
        if venue == "bybit":
            return self.inp["HYPE"]["kw"]["cross_chains"][0]
        raise ConnectionError("no such chain")

    def price_at(self, coin, ts):
        return self.inp["MU"]["kw"]["px_at_asof"], "1m"

    def candles(self, coin, interval, start_ms, end_ms):
        return []


def test_run_writes_files_and_falls_back(inputs, assets, tmp_path):
    out = tmp_path / "data"
    n_err = build.run(out, only=["BTC", "MU"], fetcher=FakeFetcher(inputs, broken={"MU"}), now=NOW)
    assert n_err == 1
    man = json.loads((out / "manifest.json").read_text())
    rows = {r["id"]: r for r in man["assets"]}
    assert rows["BTC"]["status"] == "ok" and rows["BTC"]["n_expiries"] > 0
    assert rows["MU"]["status"] == "error" and "simulated outage" in rows["MU"]["message"]
    assert man["errors"] == [{"id": "MU", "message": rows["MU"]["message"]}]
    assert (out / "BTC.json").is_file() and not (out / "MU.json").exists()
    hist = json.loads((out / "history.json").read_text())
    assert list(hist) == ["BTC"]
    for f in out.iterdir():
        json.loads(f.read_text(), parse_constant=lambda c: pytest.fail(f"{f.name} contains {c}"))

    # a previous good MU snapshot on disk -> status "stale", original as_of kept
    (out / "MU.json").write_text(build.dumps(assets["MU"]))
    n_err = build.run(out, only=["MU"], fetcher=FakeFetcher(inputs, broken={"MU"}), now=NOW, no_history=True)
    assert n_err == 0
    mu = json.loads((out / "MU.json").read_text())
    assert mu["status"] == "stale" and mu["as_of"] == assets["MU"]["as_of"]
    assert mu["warnings"][0].startswith("STALE:")
    man = json.loads((out / "manifest.json").read_text())
    rows = {r["id"]: r for r in man["assets"]}
    assert rows["MU"]["status"] == "stale" and rows["BTC"]["status"] == "ok"     # BTC row kept from run 1

    # synthetic (MOCK) data is never presented as a stale real snapshot
    mock = dict(assets["MU"], warnings=["MOCK DATA for UI development"])
    (out / "MU.json").write_text(build.dumps(mock))
    build.run(out, only=["MU"], fetcher=FakeFetcher(inputs, broken={"MU"}), now=NOW, no_history=True)
    rows = {r["id"]: r for r in json.loads((out / "manifest.json").read_text())["assets"]}
    assert rows["MU"]["status"] == "error"


def test_run_never_extends_mock_history(inputs, tmp_path):
    out = tmp_path / "data"
    out.mkdir()
    (out / "manifest.json").write_text(json.dumps({"build": {"version": "0.1.0-mock"}, "assets": []}))
    (out / "history.json").write_text(json.dumps({"BTC": [{"t": "2026-11-29T15:00:00Z", "atm30": 0.59}],
                                                  "ETH": [{"t": "2026-11-29T15:00:00Z", "atm30": 0.6}]}))
    build.run(out, only=["BTC"], fetcher=FakeFetcher(inputs), now=NOW)
    hist = json.loads((out / "history.json").read_text())
    assert list(hist) == ["BTC"] and len(hist["BTC"]) == 1 and hist["BTC"][0]["t"] == "2026-12-13T14:25:00Z"
    man = json.loads((out / "manifest.json").read_text())
    assert [r["id"] for r in man["assets"]] == ["BTC"]           # mock rows are not merged either


# ----------------------------------------------------------------------------
# review fixes: straddle = call + put, history seed rule, HL weight budget,
# funding baseline, flat-term wording, redaction
# ----------------------------------------------------------------------------
from volsurf.core.black import black76  # noqa: E402


@pytest.mark.parametrize("sigma,T,df", [(0.5, 30 / 365, 1.0), (0.2, 0.25, 0.99), (0.9, 1.0, 0.96),
                                        (0.6, 1 / 365, 1.0)])
def test_straddle_is_call_plus_put(sigma, T, df):
    F = 47_000.0
    p = SVIParams(a=sigma * sigma * T, b=0.0, rho=0.0, m=0.0, sigma=0.1)       # flat smile at sigma
    m = surface.slice_metrics(T, F, df, p)
    cp = float(black76(F, F, T, sigma, "C", df) + black76(F, F, T, sigma, "P", df))
    assert m["straddle"] == pytest.approx(cp, rel=1e-9)
    assert m["implied_move_pct"] == pytest.approx(cp / (df * F), rel=1e-9)
    assert m["sd_move"] == pytest.approx(sigma * math.sqrt(T), rel=1e-12)
    if sigma * math.sqrt(T) < 0.15:                 # E|X| = sqrt(2/pi) sd for small sd
        assert m["sd_move"] / m["implied_move_pct"] == pytest.approx(math.sqrt(math.pi / 2), rel=2e-3)


@pytest.mark.parametrize("aid", ["BTC", "HYPE", "MU"])
def test_fixture_straddles_price_both_legs(assets, aid):
    for e in assets[aid]["expiries"]:
        F, T, s, df = e["forward"], e["T"], e["atm_iv"], e["df"]
        cp = float(black76(F, F, T, s, "C", df) + black76(F, F, T, s, "P", df))
        assert e["straddle"] == pytest.approx(cp, rel=2e-4), e["expiry"]
        assert 1.2 < e["sd_move_pct"] / e["implied_move_pct"] < 1.27
    row = build.manifest_row(UNIVERSE_BY_ID[aid], assets[aid], "ok")
    assert row["front_move_pct"] == assets[aid]["expiries"][0]["implied_move_pct"]


def test_funding_baseline_key(assets):
    assert assets["BTC"]["hl"]["funding_baseline_ann"] == pytest.approx(0.1095)
    assert assets["HYPE"]["hl"]["funding_baseline_ann"] == pytest.approx(0.1095)
    assert assets["MU"]["hl"]["funding_baseline_ann"] == pytest.approx(0.05475)


def _carry_note(f, base, carry=0.023):
    a = {"hl": {"funding_ann": f, "funding_baseline_ann": base}, "greeks_atm": {"expiry": "2027-01-29"},
         "expiries": [{"expiry": "2027-01-29", "carry": carry}]}
    out: list[str] = []
    narrative._carry(a, out)
    return out[0]


def test_funding_note_separates_baseline_from_premium():
    at = _carry_note(0.1095, 0.1095)
    assert "baseline" in at and "no premium" in at and "longs pay shorts" not in at and "2.3%" in at
    assert "baseline" in _carry_note(0.0547501, 0.05475) and "no premium" in _carry_note(0.0547501, 0.05475)
    above = _carry_note(0.80, 0.05475)
    assert "74.5 points above the 5.5% baseline" in above and "premium" in above
    below = _carry_note(0.03639, 0.1095)
    assert "7.3 points below the 10.9% baseline" in below or "7.3 points below the 11.0% baseline" in below
    assert "longs still pay shorts" in below
    neg = _carry_note(-0.24952, 0.05475)
    assert "shorts pay longs" in neg and "below" in neg
    legacy = _carry_note(0.1095, None)              # unknown dex: old wording, no baseline claim
    assert "longs pay shorts" in legacy and "baseline" not in legacy


def test_term_shape_band_scales_with_vol_level():
    # HYPE 2026-12-13: 90.2 % vs 87.9 % is noise at a 90 %-vol level -> flat, not "stress"
    assert narrative.term_shape(0.902, 0.879) == "flat"
    assert narrative.term_shape(0.81, 0.78) == "flat"
    assert narrative.term_shape(0.64, 0.59) == "inverted"          # BTC: 5 pts on 59 %
    assert narrative.term_shape(1.16, 0.96) == "inverted"
    assert narrative.term_shape(0.16, 0.19) == "contango"          # SPX: 3 pts > the 2-pt floor
    assert narrative.term_shape(0.18, 0.19) == "flat"
    ex = [{"expiry": "2026-12-18", "days": 4.7, "atm_iv": 0.902}, {"expiry": "2027-03-26", "days": 103, "atm_iv": 0.879}]
    out: list[str] = []
    narrative._term({"expiries": ex, "events": []}, out)
    assert "roughly flat" in out[0] and "stress" not in out[0]


def test_redact_hides_local_paths_keeps_public_urls():
    home = "/" + "home" + "/someone/proj/docs/data/MU.json"
    msg = build.redact(f"OSError: [Errno 2] No such file or directory: '{home}'")
    assert "someone" not in msg and "<path>" in msg
    url = "HttpError: gave up on https://cdn.cboe.com/api/global/delayed_quotes/options/MU.json after 4 attempts"
    assert build.redact(url) == url
    assert "secret" not in build.redact("HttpError: HTTP 500 for https://x.example.com/a?token=secret")
    assert build.redact("C:" + "\\" + "Users" + "\\x\\file.txt boom").startswith("<path>")
    assert len(build.redact("x" * 1000)) == 300


# ---- history seed: only a 404 starts fresh; anything else aborts the build ----
import http.server  # noqa: E402
import threading  # noqa: E402


class _PagesStub(http.server.BaseHTTPRequestHandler):
    routes: dict = {}
    seen: list = []

    def do_GET(self):  # noqa: N802
        _PagesStub.seen.append(self.path)
        status, body = _PagesStub.routes.get(self.path.split("?")[0], (404, b"<html>404</html>"))
        self.send_response(status)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


@pytest.fixture()
def pages():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _PagesStub)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    _PagesStub.seen = []
    deployed = {"BTC": [{"t": f"2026-12-{d:02d}T10:00:00Z", "atm30": 0.5} for d in range(1, 13)]}
    _PagesStub.routes = {"/data/history.json": (200, json.dumps(deployed).encode()),
                         "/data/html.json": (200, b"<html>Service unavailable</html>"),
                         "/data/list.json": (200, b"[1, 2]"),
                         "/data/err.json": (503, b"busy")}
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


def test_load_history_rules(pages, tmp_path, monkeypatch):
    import volsurf.http as vh
    monkeypatch.setattr(vh.time, "sleep", lambda s: None)       # skip retry backoff
    vh.reset_host_state()                                       # per-host circuit breaker: start clean
    local = tmp_path / "history.json"
    local.write_text(json.dumps({"ETH": [{"t": "2026-12-01T00:00:00Z"}]}))
    h = build.load_history(f"{pages}/data/history.json", local, NOW)
    assert len(h["BTC"]) == 12 and "ETH" not in h                 # the deployed copy, never the local one
    assert any(f"t={int(NOW.timestamp())}" in p for p in _PagesStub.seen)       # cache-busted
    assert build.load_history(f"{pages}/data/missing.json", local, NOW) == {}  # 404: first deploy
    for bad in ("html.json", "list.json", "err.json"):
        with pytest.raises(build.HistoryUnavailable):
            build.load_history(f"{pages}/data/{bad}", local, NOW)
    assert sum("err.json" in p for p in _PagesStub.seen) == build.HISTORY_RETRIES   # retried, then gave up
    with pytest.raises(build.HistoryUnavailable):
        build.load_history("http://127.0.0.1:1/history.json", local, NOW)        # connection refused
    with pytest.raises(build.HistoryUnavailable):                                # host breaker open: abort too
        build.load_history(f"{pages}/data/history.json", local, NOW)
    vh.reset_host_state()
    assert build.load_history(None, local, NOW) == {"ETH": [{"t": "2026-12-01T00:00:00Z"}]}
    assert build.load_history(None, local, NOW, allow_local=False) == {}


def test_unreadable_deployed_history_aborts_before_writing(pages, inputs, tmp_path, monkeypatch):
    import volsurf.http as vh
    monkeypatch.setattr(vh.time, "sleep", lambda s: None)
    vh.reset_host_state()
    out = tmp_path / "data"
    with pytest.raises(build.HistoryUnavailable):
        build.run(out, only=["BTC"], fetcher=FakeFetcher(inputs), now=NOW, history_url=f"{pages}/data/err.json")
    assert not out.exists() or not any(out.iterdir())             # nothing to deploy
    assert build.main(["--out", str(out), "--only", "BTC", "--quiet",
                       "--history-url", "http://127.0.0.1:1/history.json"]) == 2
    assert not any(out.iterdir())
    vh.reset_host_state()
    # reachable: the deployed series is extended; 404: a fresh one-point history
    build.run(out, only=["BTC"], fetcher=FakeFetcher(inputs), now=NOW, history_url=f"{pages}/data/history.json")
    assert len(json.loads((out / "history.json").read_text())["BTC"]) == 13
    build.run(out, only=["BTC"], fetcher=FakeFetcher(inputs), now=NOW, history_url=f"{pages}/nope/history.json")
    assert len(json.loads((out / "history.json").read_text())["BTC"]) == 1


# ---- Hyperliquid weight budget ----
class _FakeClock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        assert s > 0
        self.t += s


def test_fetcher_keeps_hyperliquid_weight_under_budget(monkeypatch):
    clock = _FakeClock()
    calls: list[tuple[float, str, int]] = []

    def fake_candles(coin, interval, start_ms, end_ms):
        iv = hl.INTERVAL_MS[interval]
        n = min(int(end_ms - start_ms) // iv + 1, 366)
        calls.append((clock.t, interval, n))
        if interval == "1m":
            return []                                  # outside 1m retention -> price_at falls back to 5m
        return [Candle(t=start_ms + i * iv, T=start_ms + (i + 1) * iv - 1, o=1, h=1, l=1, c=1, v=0, n=0)
                for i in range(n)]

    monkeypatch.setattr(hl, "fetch_candles", fake_candles)
    monkeypatch.setattr(hl, "fetch_perps", lambda dex="": calls.append((clock.t, "perps", 0)) or {})
    fx = build.Fetcher(clock=clock, sleep=clock.sleep)
    now_ms = int(NOW.timestamp() * 1000)
    fx.perps("")
    fx.perps("xyz")
    for _ in range(20):                                 # 20 assets: more than today's universe
        fx.price_at("xyz:MU", NOW - timedelta(days=2))
        fx.candles("xyz:MU", "1d", now_ms - 366 * DAY_MS, now_ms)
        fx.candles("xyz:MU", "1h", now_ms - build.HOURLY_RV_DAYS * DAY_MS, now_ms)
    weights = []
    for t, interval, n in calls:
        weights.append((t, 20 if interval in ("perps", "1m") else build.hl_candle_weight(n)))
    assert fx.hl_weight_total == sum(w for _, w in weights)
    worst = max(sum(w for tt, w in weights if t <= tt < t + build.HL_WEIGHT_WINDOW_S) for t, _ in weights)
    assert worst <= build.HL_WEIGHT_BUDGET < build.HL_WEIGHT_LIMIT
    gaps = [b[0] - a[0] for a, b in zip(calls, calls[1:])]
    assert min(gaps) >= build.HL_MIN_GAP_S - 1e-3      # price_at's fallback requests are spaced too
    assert sum(1 for c in calls if c[1] == "5m") == 20
    assert fx.hl_throttled_s > 0


def test_hourly_window_is_eight_days(inputs):
    seen = []

    class Rec(FakeFetcher):
        def candles(self, coin, interval, start_ms, end_ms):
            seen.append((interval, (end_ms - start_ms) / DAY_MS))
            return []

    build.fetch_inputs(UNIVERSE_BY_ID["BTC"], Rec(inputs), NOW)
    assert ("1h", float(build.HOURLY_RV_DAYS)) in seen and build.HOURLY_RV_DAYS >= 8
