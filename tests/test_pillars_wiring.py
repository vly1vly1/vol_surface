"""Headline smile pillars wired into the pipeline (review follow-up Q-svi-atm-underfit).

* ``surface.build_slice`` holds the SVI fit's ATM inside the ATM bid/ask band
  read off the quotes (``svi.market_atm``), and the arbitrage repair keeps it
  there (soft penalty);
* the published per-expiry ATM / RR / BF are ``interp.market_pillars``
  headline values (quotes where they bracket the pillar, SVI elsewhere), and
  straddle / implied move / 1-sd move use that headline ATM;
* cm30 interpolates the per-slice headline pillars (not the raw SVI);
* US trading time counts an NYSE early-close session as 3.5 / 6.5;
* the manifest's constant-horizon ``move7_pct`` (board column "Move 7d").
"""
from __future__ import annotations

import json
import math
import pathlib
from datetime import datetime, timezone

import numpy as np
import pytest

from volsurf import analytics, build, surface
from volsurf.config import UNIVERSE_BY_ID
from volsurf.core import interp
from volsurf.core.svi import SVIParams, atm_band_violation, svi_iv
from volsurf.sources import cboe, deribit
from volsurf.sources import hyperliquid as hl

FX = pathlib.Path(__file__).parent / "fixtures"
NOW = datetime(2026, 12, 13, 14, 25, tzinfo=timezone.utc)


def _load(name):
    return json.loads((FX / name).read_text())


@pytest.fixture(scope="module")
def chains():
    main = hl.parse_meta_and_ctxs(_load("hl_meta_and_ctxs_main.json"), as_of=NOW)
    xyz = hl.parse_meta_and_ctxs(_load("hl_meta_and_ctxs_xyz.json"), dex="xyz", as_of=NOW)
    btc = deribit.parse_book_summary(_load("deribit_book_summary_btc.json"), "BTC-", "BTC", "inverse", 47797.6)
    mu = cboe.parse_cboe(_load("cboe_MU.json"), "MU")
    return {"BTC": (btc, main["BTC"]), "MU": (mu, xyz["xyz:MU"])}


@pytest.fixture(scope="module")
def built(chains):
    out = {}
    for aid, (chain, perp) in chains.items():
        slices = surface.build_slices(chain, NOW)
        a = build.build_asset(UNIVERSE_BY_ID[aid], chain, perp, now=NOW)
        out[aid] = (slices, build.sanitize(a))
    return out


@pytest.mark.parametrize("aid", ["BTC", "MU"])
def test_svi_atm_held_inside_the_quoted_atm_band(built, aid):
    slices, _ = built[aid]
    n_band = 0
    for s in slices:
        band = s.info.get("atm_band")
        if band is None:
            continue
        n_band += 1
        # fit_svi pins exactly; the arbitrage repair only softly: allow 0.1 vol pt there
        tol = 1e-3 if s.info.get("arbfree_refit") else 1e-6
        assert atm_band_violation(s.params, s.T, band) <= tol, (s.label, band, float(svi_iv(0.0, s.T, s.params)))
    assert n_band >= 0.6 * len(slices)


@pytest.mark.parametrize("aid", ["BTC", "MU"])
def test_published_pillars_are_the_headline_pillars(built, aid):
    slices, a = built[aid]
    recs = a["expiries"]
    assert len(recs) == len(slices)
    n_mkt = 0
    for s, e in zip(slices, recs):
        kq, ivq, bq, aq = surface._rows_arrays(s.rows)
        mp = interp.market_pillars(kq, ivq, s.T, bq, aq, svi=s.params)
        head = mp["headline"]
        for key in ("atm_iv", "rr25", "bf25", "rr10", "bf10"):
            if math.isfinite(head[key]):
                assert e[key] == pytest.approx(head[key], abs=1e-5), (s.label, key)
        # the raw SVI ATM is published alongside; the headline sits within the tolerance of the quotes
        assert e["atm_iv_svi"] == pytest.approx(float(svi_iv(0.0, s.T, s.params)), abs=1e-5)
        if e["atm_iv_mkt"] is not None:
            tol = interp.pillar_tolerance(mp["atm"])
            assert abs(e["atm_iv"] - e["atm_iv_mkt"]) <= tol + 2e-5, s.label
            assert e["atm_half_spread"] is not None and e["atm_half_spread"] >= 0
        assert set(e["pillar_source"]) >= {"atm_iv", "iv25c", "iv25p"}
        assert set(e["pillar_source"].values()) <= {"fit", "market"}
        n_mkt += e["pillar_source"]["atm_iv"] == "market"
        # straddle / move / 1-sd move use the published ATM
        sd = e["atm_iv"] * math.sqrt(e["T"])
        assert e["sd_move_pct"] == pytest.approx(sd, abs=2e-5)
        assert e["implied_move_pct"] == pytest.approx(2 * math.erf(sd / (2 * math.sqrt(2))), abs=2e-5)
        assert e["straddle"] == pytest.approx(e["df"] * e["forward"] * 2 * math.erf(sd / (2 * math.sqrt(2))),
                                              rel=1e-4)
    assert n_mkt <= len(recs)          # informative only: 'market' wins where SVI misses the quotes


def test_slice_metrics_without_rows_is_the_raw_svi():
    p = SVIParams(0.01, 0.1, -0.4, 0.02, 0.15)
    T = 0.1
    m = surface.slice_metrics(T, 100.0, 0.999, p)
    assert m["atm_iv"] == pytest.approx(float(svi_iv(0.0, T, p)), rel=1e-12)
    assert m["atm_iv"] == m["atm_iv_svi"]
    assert math.isnan(m["atm_iv_mkt"]) and m["pillar_source"] is None


def test_slice_metrics_pulls_a_biased_fit_back_to_tight_quotes():
    """Quotes from one smile, a fitted SVI 0.6 vol pt too low at the money: the headline ATM is
    the quotes', the raw SVI one is kept as atm_iv_svi."""
    T = 30 / 365
    true = SVIParams(0.002, 0.06, -0.5, 0.01, 0.08)
    k = np.linspace(-0.25, 0.2, 31)
    iv = np.asarray(svi_iv(k, T, true), dtype=float)
    rows = [{"k": float(x), "mid_iv": float(v), "bid_iv": float(v) - 0.001, "ask_iv": float(v) + 0.001}
            for x, v in zip(k, iv)]
    w0 = float(svi_iv(0.0, T, true)) ** 2 * T
    low = float(svi_iv(0.0, T, true)) - 0.006
    biased = SVIParams(true.a - (w0 - low * low * T), true.b, true.rho, true.m, true.sigma)
    m = surface.slice_metrics(T, 100.0, 1.0, biased, rows)
    assert m["atm_iv_svi"] == pytest.approx(low, abs=1e-6)
    assert m["pillar_source"]["atm_iv"] == "market"
    assert m["atm_iv"] == pytest.approx(m["atm_iv_mkt"], abs=0.0011)
    assert abs(m["atm_iv"] - float(svi_iv(0.0, T, true))) < 0.0012
    assert m["implied_move_pct"] == pytest.approx(2 * math.erf(m["atm_iv"] * math.sqrt(T) / (2 * math.sqrt(2))))


def test_arbfree_refit_respects_the_atm_band():
    """A kinked slice that needs an arbitrage repair: unconstrained, the repair lifts the ATM
    1.8-5.7 vol pts out of the market; with atm_band it stays within 0.1 vol pt of the band, and
    the band never stops a repair from being found (it is a fixed-weight soft term)."""
    T = 7 / 365
    k = np.linspace(-0.15, 0.12, 28)
    grid = np.linspace(-0.3, 0.3, 301)
    for p0 in (SVIParams(0.0008, 0.05, -0.9, 0.0, 0.01), SVIParams(0.0006, 0.08, -0.8, 0.01, 0.006)):
        iv = np.asarray(svi_iv(k, T, p0), dtype=float)
        assert not surface.arb_check(p0, (-0.3, 0.3))["ok"]
        atm = float(svi_iv(0.0, T, p0))
        band = (atm - 0.0015, atm + 0.0015)
        free = surface.arbfree_refit(p0, k, iv, T, np.ones_like(k), grid)
        held = surface.arbfree_refit(p0, k, iv, T, np.ones_like(k), grid, atm_band=band)
        assert free is not None and held is not None
        assert atm_band_violation(free[0], T, band) > 0.01
        assert atm_band_violation(held[0], T, band) < 1e-3          # vs 1.8 and 5.7 vol pts free
        assert surface.arb_check(held[0], (-0.3, 0.3))["ok"]


@pytest.mark.parametrize("aid", ["BTC", "MU"])
def test_cm30_interpolates_the_headline_pillars(built, aid):
    slices, a = built[aid]
    Ts = [s.T for s in slices]
    T30 = 30 / 365
    atm = interp.constant_maturity_vol(T30, Ts, [s.metrics["atm_iv"] for s in slices])
    c = interp.constant_maturity_vol(T30, Ts, [s.metrics["iv25c"] for s in slices])
    p = interp.constant_maturity_vol(T30, Ts, [s.metrics["iv25p"] for s in slices])
    cm = a["cm30"]
    assert cm["atm_iv"] == pytest.approx(atm, abs=1e-5)
    assert cm["rr25"] == pytest.approx(c - p, abs=2e-5)
    assert cm["bf25"] == pytest.approx(0.5 * (c + p) - atm, abs=2e-5)


def test_cm30_falls_back_to_svi_when_pillars_are_missing(built):
    slices, _ = built["BTC"]
    stripped = []
    for s in slices:
        t = surface.Slice(**{**s.__dict__, "metrics": {k: v for k, v in s.metrics.items()
                                                        if k not in ("iv25c", "iv25p")}})
        stripped.append(t)
    cm = analytics.cm30_block(stripped)
    ref = interp.constant_maturity_delta(30 / 365, [(s.T, s.params) for s in slices], 0.25, "C")
    assert cm["iv25c"] == pytest.approx(ref, rel=1e-9)


def test_trading_time_counts_an_early_close_as_three_and_a_half_hours():
    et = cboe.ET
    full = analytics.trading_years(datetime(2026, 12, 23, 9, 30, tzinfo=et), datetime(2026, 12, 23, 16, 0, tzinfo=et))
    early = analytics.trading_years(datetime(2026, 12, 24, 9, 30, tzinfo=et), datetime(2026, 12, 24, 16, 0, tzinfo=et))
    assert full == pytest.approx(1 / 252, rel=1e-12)
    assert early == pytest.approx(3.5 / 6.5 / 252, rel=1e-12)
    # nothing trades after the 13:00 close
    assert analytics.trading_years(datetime(2026, 12, 24, 13, 0, tzinfo=et),
                                   datetime(2026, 12, 24, 16, 0, tzinfo=et)) == 0.0


def test_constant_move_matches_the_expiry_formula():
    recs = [{"T": 3 / 365, "atm_iv": 0.5}, {"T": 10 / 365, "atm_iv": 0.5}, {"T": 40 / 365, "atm_iv": 0.6}]
    m7 = analytics.constant_move(recs, 7)
    sd = 0.5 * math.sqrt(7 / 365)
    assert m7 == pytest.approx(2 * math.erf(sd / (2 * math.sqrt(2))), rel=1e-12)
    assert analytics.constant_move(recs, 30) > analytics.constant_move(recs, 10) > m7
    assert math.isnan(analytics.constant_move([], 7))
    assert math.isnan(analytics.constant_move([{"T": None, "atm_iv": None}], 7))


@pytest.mark.parametrize("aid", ["BTC", "MU"])
def test_manifest_and_history_carry_the_constant_7d_move(built, aid):
    _, a = built[aid]
    row = build.sanitize(build.manifest_row(UNIVERSE_BY_ID[aid], a))
    ref = analytics.constant_move(a["expiries"], 7)
    assert row["move7_pct"] == pytest.approx(ref, abs=1e-5)
    assert 0 < row["move7_pct"] < 0.5
    pt = build.history_point(a)
    assert pt["move7"] == pytest.approx(ref, abs=1e-5)
    assert build.manifest_row(UNIVERSE_BY_ID[aid], None)["move7_pct"] is None
    # the board reads funding against the dex's fixed baseline (main 0.1095/yr, xyz 0.05475/yr)
    assert row["funding_baseline_ann"] == pytest.approx(0.1095 if aid == "BTC" else 0.05475, rel=1e-9)


@pytest.mark.parametrize("n_nodes", [11, 21, 41])
def test_arbfree_refit_is_arbitrage_free_between_check_nodes(n_nodes):
    """The refit's contract holds on the dense grid arb_check uses, not just on the (possibly coarse)
    k_check nodes: g can dip below zero between nodes (a CI runner's BLAS once found such a dip that
    this machine's optimizer path happened to avoid). A coarse k_check makes that deterministic."""
    T = 7 / 365
    k = np.linspace(-0.15, 0.12, 28)
    coarse = np.linspace(-0.3, 0.3, n_nodes)
    for p0 in (SVIParams(0.0008, 0.05, -0.9, 0.0, 0.01), SVIParams(0.0006, 0.08, -0.8, 0.01, 0.006)):
        iv = np.asarray(svi_iv(k, T, p0), dtype=float)
        atm = float(svi_iv(0.0, T, p0))
        for kw in ({}, {"atm_band": (atm - 0.0015, atm + 0.0015)}):
            res = surface.arbfree_refit(p0, k, iv, T, np.ones_like(k), coarse, **kw)
            assert res is not None
            assert surface.arb_check(res[0], (-0.3, 0.3))["ok"]
