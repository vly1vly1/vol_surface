"""Offline tests for the market-data adapters (fixtures = trimmed real snapshots),
plus one opt-in live test per source (``pytest --live``).

What is pinned down here is the UNIT CONTRACT of volsurf/types.py: USD premiums
per 1 unit of underlying, USD venue-frame strikes, decimal vols, tz-aware UTC
datetimes and exact settlement instants.
"""

from __future__ import annotations

import copy
import io
import json
import math
import pathlib
import statistics
from datetime import date, datetime, timedelta, timezone

import pytest

from volsurf import config
from volsurf import sources
from volsurf.http import HttpError
from volsurf.sources import SourceError, bybit, cboe, deribit, num, pos
from volsurf.sources import hyperliquid as hl
from volsurf.types import Candle, OptionChain, OptionQuote, PerpSnapshot

FX = pathlib.Path(__file__).resolve().parent / "fixtures"
UTC = timezone.utc


def load(name: str):
    return json.loads((FX / name).read_text())


# --- a tiny local Black-76 (r = 0, undiscounted); deliberately independent of volsurf.core ---

def _ncdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def b76(F: float, K: float, T: float, sigma: float, cp: str) -> float:
    v = sigma * math.sqrt(T)
    d1 = (math.log(F / K) + 0.5 * v * v) / v
    d2 = d1 - v
    return F * _ncdf(d1) - K * _ncdf(d2) if cp == "C" else K * _ncdf(-d2) - F * _ncdf(-d1)


def b76_vega(F: float, K: float, T: float, sigma: float) -> float:
    v = sigma * math.sqrt(T)
    d1 = (math.log(F / K) + 0.5 * v * v) / v
    return F * math.sqrt(T) * math.exp(-0.5 * d1 * d1) / math.sqrt(2.0 * math.pi)


def year_frac(t0: datetime, t1: datetime) -> float:
    return (t1 - t0).total_seconds() / (365.0 * 86400.0)


# =============================================================================
# shared helpers
# =============================================================================

def test_num_and_pos_helpers():
    assert num("1.5") == 1.5 and num(2) == 2.0 and num(0) == 0.0
    for bad in (None, "", "NaN", "inf", "abc", True, [1]):
        assert num(bad) is None
    assert pos(0) is None and pos("0") is None and pos(-1) is None and pos("0.25") == 0.25


# =============================================================================
# Hyperliquid
# =============================================================================

AS_OF = datetime(2026, 12, 13, 14, 0, tzinfo=UTC)


def test_hl_parse_main_dex():
    raw = load("hl_meta_and_ctxs_main.json")
    perps = hl.parse_meta_and_ctxs(raw, dex="", as_of=AS_OF)
    assert {"BTC", "ETH", "SOL", "HYPE", "PAXG"} <= set(perps)
    assert "MATIC" not in perps                      # delisted -> skipped
    btc = perps["BTC"]
    assert isinstance(btc, PerpSnapshot) and btc.symbol == "BTC" and btc.dex == ""
    ctx = raw[1][[u["name"] for u in raw[0]["universe"]].index("BTC")]
    assert btc.mid == float(ctx["midPx"]) and btc.mark == float(ctx["markPx"])
    assert btc.oracle == float(ctx["oraclePx"])
    assert btc.funding_hourly == float(ctx["funding"])            # hourly, stored as-is
    assert abs(btc.funding_hourly) < 0.01                          # sanity: decimal per hour
    assert btc.impact_bid == float(ctx["impactPxs"][0]) and btc.impact_ask == float(ctx["impactPxs"][1])
    assert btc.max_leverage == 40.0
    assert btc.as_of == AS_OF and btc.as_of.tzinfo is not None
    for p in perps.values():
        assert p.mid is None or p.mid > 0


def test_hl_parse_xyz_dex_names_are_prefixed():
    perps = hl.parse_meta_and_ctxs(load("hl_meta_and_ctxs_xyz.json"), dex="xyz", as_of=AS_OF)
    assert "xyz:MU" in perps and "MU" not in perps
    assert "xyz:VIX" not in perps                    # delisted
    assert all(p.dex == "xyz" and p.symbol.startswith("xyz:") for p in perps.values())
    mu = perps["xyz:MU"]
    assert 100 < mu.mid < 5000 and mu.open_interest > 0 and mu.day_ntl_vlm > 0


def test_every_universe_hl_symbol_is_in_the_snapshot():
    main = hl.parse_meta_and_ctxs(load("hl_meta_and_ctxs_main.json"), "", AS_OF)
    xyz = hl.parse_meta_and_ctxs(load("hl_meta_and_ctxs_xyz.json"), "xyz", AS_OF)
    for spec in config.UNIVERSE:
        book = xyz if spec.hl_dex == "xyz" else main
        assert spec.hl_symbol in book, spec.id
        assert hl.dex_of(spec.hl_symbol) == spec.hl_dex


def test_hl_parse_bad_shapes_and_rows():
    with pytest.raises(ValueError):
        hl.parse_meta_and_ctxs({"universe": []}, "", AS_OF)
    with pytest.raises(ValueError):
        hl.parse_meta_and_ctxs([{"universe": [{"name": "A"}]}, []], "", AS_OF)   # misaligned
    raw = [{"universe": [{"name": "A", "maxLeverage": 3}, {"maxLeverage": 5}, {"name": "C"}]},
           [{"midPx": None, "markPx": "1.5", "impactPxs": None, "funding": "bad"},
            {"midPx": "2"},
            {"midPx": "3", "impactPxs": ["2.9"]}]]
    perps = hl.parse_meta_and_ctxs(raw, "", AS_OF)
    assert set(perps) == {"A", "C"}                  # nameless entry skipped, not fatal
    assert perps["A"].mid is None and perps["A"].mark == 1.5 and perps["A"].funding_hourly is None
    assert perps["A"].impact_bid is None and perps["C"].impact_ask is None


def test_hl_parse_candles_and_candle_at_boundary():
    candles = hl.parse_candles(load("hl_candles_xyz_MU_1m.json"))
    assert len(candles) == 31 and all(isinstance(c, Candle) for c in candles)
    assert [c.t for c in candles] == sorted(c.t for c in candles)
    assert all(c.T - c.t == 60_000 - 1 for c in candles)
    assert all(c.l <= min(c.o, c.c) <= max(c.o, c.c) <= c.h for c in candles)
    close_ms = int(datetime(2026, 12, 11, 21, 0, tzinfo=UTC).timestamp() * 1000)   # 16:00 ET
    c = hl.candle_at(candles, close_ms)
    # exactly on a boundary -> the candle that ENDS there (last trade before 16:00:00 ET)
    assert c.t == close_ms - 60_000 and c.c == 756.72
    assert hl.candle_at(candles, close_ms + 30_000).t == close_ms
    assert hl.candle_at(candles, candles[0].t - 120_000) is None


def _fake_candle_api(t_first: int, n: int, iv: int, cap: int = 5000, newest_first_cap: bool = True):
    """A fake candleSnapshot: candles with open time in [start, end], capped at `cap`
    (returning the NEWEST `cap` rows of a too-wide window — the worst case for naive paging)."""
    calls = []

    def req(coin, interval, start_ms, end_ms):
        calls.append((start_ms, end_ms))
        ts = [t_first + i * iv for i in range(n) if start_ms <= t_first + i * iv <= end_ms]
        if len(ts) > cap:
            ts = ts[-cap:] if newest_first_cap else ts[:cap]
        return [{"t": t, "T": t + iv - 1, "o": "1", "h": "2", "l": "0.5", "c": "1.5", "v": "3", "n": 1}
                for t in ts]
    return req, calls


def test_hl_fetch_candles_paginates_without_gaps(monkeypatch):
    iv = hl.INTERVAL_MS["1m"]
    t0 = 1_797_000_000_000 - (1_797_000_000_000 % iv)
    req, calls = _fake_candle_api(t0, 12_000, iv)
    monkeypatch.setattr(hl, "_candle_request", req)
    out = hl.fetch_candles("BTC", "1m", t0, t0 + 11_999 * iv)
    assert len(out) == 12_000 and len({c.t for c in out}) == 12_000
    assert out[0].t == t0 and out[-1].t == t0 + 11_999 * iv
    assert len(calls) == math.ceil(12_000 / 4_999)
    assert all(s2 == e1 + 1 for (_, e1), (s2, _) in zip(calls, calls[1:]))   # contiguous, no overlap
    with pytest.raises(ValueError):
        hl.fetch_candles("BTC", "7m", t0, t0 + iv)
    assert hl.fetch_candles("BTC", "1m", t0 + iv, t0) == []


def test_hl_price_at_from_fixture(monkeypatch):
    rows = load("hl_candles_xyz_MU_1m.json")

    def req(coin, interval, start_ms, end_ms):
        return [r for r in rows if r["i"] == interval and start_ms <= r["t"] <= end_ms]
    monkeypatch.setattr(hl, "_candle_request", req)
    px, used = hl.price_at("xyz:MU", datetime(2026, 12, 11, 21, 0, tzinfo=UTC))
    assert (px, used) == (756.72, "1m")
    # naive datetimes are taken as UTC
    assert hl.price_at("xyz:MU", datetime(2026, 12, 11, 21, 0)) == (756.72, "1m")


def test_hl_price_at_falls_back_to_coarser_intervals(monkeypatch):
    ts = datetime(2026, 12, 11, 21, 0, 10, tzinfo=UTC)
    ts_ms = int(ts.timestamp() * 1000)
    seen = []

    def fake_fetch(coin, interval, start_ms, end_ms):
        seen.append(interval)
        iv = hl.INTERVAL_MS[interval]
        if interval == "1m":                           # beyond 1m retention: empty
            return []
        if interval == "5m":                           # a candle, but not one containing ts
            t = ts_ms - ts_ms % iv - 3 * iv
            return [Candle(t=t, T=t + iv - 1, o=1, h=1, l=1, c=41.0, v=1, n=1)]
        t = ts_ms - ts_ms % iv
        return [Candle(t=t, T=t + iv - 1, o=1, h=1, l=1, c=42.0, v=1, n=1)]
    monkeypatch.setattr(hl, "fetch_candles", fake_fetch)
    assert hl.price_at("xyz:GOLD", ts) == (42.0, "15m")
    assert seen == ["1m", "5m", "15m"]
    monkeypatch.setattr(hl, "fetch_candles", lambda *a, **k: [])
    assert hl.price_at("xyz:GOLD", ts) == (None, "none")
    # an HTTP failure (e.g. unknown coin -> HTTP 500 after retries) stops the search at once
    seen.clear()

    def failing(coin, interval, start_ms, end_ms):
        seen.append(interval)
        raise HttpError("gave up on https://api.hyperliquid.xyz/info after 4 attempts")
    monkeypatch.setattr(hl, "fetch_candles", failing)
    assert hl.price_at("NOPE", ts) == (None, "none") and seen == ["1m"]


# =============================================================================
# Deribit
# =============================================================================

def test_deribit_instrument_names():
    root, exp, k, cp = deribit.parse_instrument("BTC-18DEC26-50000-C")
    assert (root, exp, k, cp) == ("BTC", datetime(2026, 12, 18, 8, 0, tzinfo=UTC), 50000.0, "C")
    assert deribit.parse_instrument("BTC-1JAN27-100000-P")[1] == datetime(2027, 1, 1, 8, tzinfo=UTC)
    assert deribit.parse_instrument("XRP_USDC-25DEC26-2d5-C")[2] == 2.5
    assert deribit.parse_instrument("TRX_USDC-15DEC26-0d26-P")[2] == 0.26
    for bad in ("BTC-PERPETUAL", "BTC-18DEC26", "BTC-18XYZ26-50000-C", "BTC-18DEC26-50000-X", "BTC-18DEC26-0-C"):
        with pytest.raises(ValueError):
            deribit.parse_instrument(bad)


def test_deribit_btc_inverse_to_usd():
    raw = load("deribit_book_summary_btc.json")
    rows = {r["instrument_name"]: r for r in raw["result"]}
    ch = deribit.parse_book_summary(raw, "BTC-", "BTC", "inverse", spot=47804.56)
    assert isinstance(ch, OptionChain) and ch.venue == "deribit" and ch.underlying == "BTC"
    assert ch.settlement == "inverse" and ch.exercise == "european" and ch.spot == 47804.56
    assert len(ch.quotes) == len(rows) == ch.meta["n_raw"]
    assert ch.as_of == datetime.fromtimestamp(max(r["creation_timestamp"] for r in rows.values()) / 1000, UTC)
    n_none_bid = 0
    for q in ch.quotes:
        r = rows[q.symbol]
        F = r["underlying_price"]
        assert q.expiry.tzinfo is not None and q.expiry.hour == 8 and q.expiry.minute == 0
        assert q.underlying_px == F
        assert q.mark == pytest.approx(r["mark_price"] * F, rel=1e-12)          # coin -> USD at the row's forward
        assert q.ask == pytest.approx(r["ask_price"] * F, rel=1e-12)
        if r["bid_price"]:
            assert q.bid == pytest.approx(r["bid_price"] * F, rel=1e-12)
        else:
            assert q.bid is None
            n_none_bid += 1
        assert q.venue_iv == pytest.approx(r["mark_iv"] / 100.0)                 # percent -> decimal
        assert 0.05 < q.venue_iv < 5
    assert n_none_bid == 3
    # premiums are now USD-sized (a coin price would be < 1)
    atm = min(ch.quotes, key=lambda q: abs(q.strike - q.underlying_px))
    assert atm.mark > 100
    # forwards: one per expiry = median underlying_price of that expiry's rows
    assert len(ch.forwards) == 3
    for e, f in ch.forwards.items():
        fs = [r["underlying_price"] for r in rows.values()
              if deribit.parse_instrument(r["instrument_name"])[1] == e]
        assert f == pytest.approx(statistics.median(fs))


def test_deribit_usdc_linear_prefix_filter():
    raw = load("deribit_book_summary_usdc.json")
    rows = {r["instrument_name"]: r for r in raw["result"]}
    ch = deribit.parse_book_summary(raw, "HYPE_USDC-", "HYPE", "linear", spot=61.2)
    assert ch.settlement == "linear" and ch.underlying == "HYPE"
    assert len(ch.quotes) == sum(1 for n in rows if n.startswith("HYPE_USDC-")) == 102
    assert all(q.symbol.startswith("HYPE_USDC-") and q.underlying == "HYPE" for q in ch.quotes)
    for q in ch.quotes:
        r = rows[q.symbol]
        assert q.mark == r["mark_price"]                                          # linear: no conversion
        assert (q.bid is None) == (not r["bid_price"])
        assert q.venue_iv == pytest.approx(r["mark_iv"] / 100.0)
    assert len(ch.forwards) == 2 and all(40 < f < 90 for f in ch.forwards.values())
    sol = deribit.parse_book_summary(raw, "SOL_USDC-", "SOL", "linear", spot=None)
    assert len(sol.quotes) == 6 and sol.spot is None


def test_deribit_d_strikes():
    ch = deribit.parse_book_summary(load("deribit_book_summary_usdc.json"), "XRP_USDC-", "XRP", "linear", None)
    strikes = sorted(q.strike for q in ch.quotes)
    assert strikes == [0.8, 0.9, 0.94, 0.95, 1.45, 1.75]


@pytest.mark.parametrize("fixture,prefix,base,settlement", [
    ("deribit_book_summary_btc.json", "BTC-", "BTC", "inverse"),
    ("deribit_book_summary_usdc.json", "HYPE_USDC-", "HYPE", "linear"),
])
def _deribit_residuals(ch: OptionChain, expiry_shift_h: float = 0.0, basis_days: float = 365.0):
    """Relative errors of USD mark vs local Black-76 (r=0) — raw, and after refitting ONE uniform
    forward shift per expiry (absorbs snapshot jitter in underlying_price; cannot absorb a wrong
    T, day basis, or discounting). Also returns the shifts and vol-pt mismatches."""
    by: dict = {}
    for q in ch.quotes:
        if q.mark is not None and q.mark >= 1e-6 * q.underlying_px and q.venue_iv:
            by.setdefault(q.expiry, []).append(q)
    raw, adj, shifts, dvol = [], [], [], []
    for e, qs in by.items():
        T = (e + timedelta(hours=expiry_shift_h) - ch.as_of).total_seconds() / (basis_days * 86400.0)
        xs = []
        for q in qs:
            F, s = q.underlying_px, q.venue_iv
            d1 = (math.log(F / q.strike) + 0.5 * s * s * T) / (s * math.sqrt(T))
            delta = _ncdf(d1) - (1.0 if q.cp == "P" else 0.0)
            if 0.2 < abs(delta) < 0.8:
                xs.append((q.mark - b76(F, q.strike, T, s, q.cp)) / (delta * F))
        x = statistics.median(xs) if xs else 0.0
        shifts.append(x)
        for q in qs:
            F, s = q.underlying_px, q.venue_iv
            model = b76(F, q.strike, T, s, q.cp)
            raw.append(abs(model / q.mark - 1.0))
            adj.append(abs(b76(F * (1.0 + x), q.strike, T, s, q.cp) / q.mark - 1.0))
            vega = b76_vega(F, q.strike, T, s)
            if vega > 1e-3 * F * math.sqrt(T):                       # vega-significant rows only
                dvol.append(abs(model - q.mark) / vega * 100.0)       # mismatch in vol points
    return raw, adj, shifts, dvol


@pytest.mark.parametrize("fixture,prefix,base,settlement", [
    ("deribit_book_summary_btc.json", "BTC-", "BTC", "inverse"),
    ("deribit_book_summary_usdc.json", "HYPE_USDC-", "HYPE", "linear"),
])
def test_deribit_pricing_convention_black76_r0(fixture, prefix, base, settlement):
    """Re-verify DESIGN.md §3: USD mark == Black76(F=underlying_price, K, T, mark_iv, r=0), 08:00 UTC, ACT/365.

    Measured on the fixtures: raw median rel. error 4e-4 (BTC) / 9e-4 (HYPE); the residual is a
    uniform 0.5–1.7 bp forward offset per expiry (Deribit's underlying_price is stamped a moment
    apart from the mark) — after refitting that one scalar per expiry, >80% of rows match within
    1e-3 and ~all within 5e-3 (the rest is mark_iv's 2-decimal rounding on far wings)."""
    ch = deribit.parse_book_summary(load(fixture), prefix, base, settlement, None)
    frac = lambda xs, tol: sum(v < tol for v in xs) / len(xs)   # noqa: E731
    raw, adj, shifts, dvol = _deribit_residuals(ch)
    assert len(raw) > 80
    assert statistics.median(raw) < 1e-3
    assert frac(raw, 1e-3) > 0.5                                   # most rows, even raw
    assert statistics.median(dvol) < 0.1                           # < 0.1 vol-pt typical mismatch
    assert all(abs(x) < 5e-4 for x in shifts)                      # jitter is tiny (< 5 bp)
    assert frac(adj, 1e-3) > 0.75 and frac(adj, 5e-3) > 0.97
    # the convention is sharp: a 16:00 expiry or an ACT/365.25 basis is clearly worse
    # even after refitting the forward
    for kw, factor in (({"expiry_shift_h": 8.0}, 3.0), ({"basis_days": 365.25}, 1.5)):
        _, adj_bad, _, _ = _deribit_residuals(ch, **kw)
        assert statistics.median(adj_bad) > factor * statistics.median(adj), kw


def test_deribit_degrades_on_bad_rows():
    raw = copy.deepcopy(load("deribit_book_summary_btc.json"))
    good = raw["result"][0]
    raw["result"] += [
        {**good, "instrument_name": "BTC-PERPETUAL"},                          # not an option
        {**good, "instrument_name": "BTC-11DEC26-50000-C"},                    # expired vs as_of
        {**good, "instrument_name": "BTC-25DEC26-51000-C", "underlying_price": None},  # cannot convert
        {**good, "instrument_name": "BTC-25DEC26-52000-C", "bid_price": None, "mark_iv": 0},
        "garbage",
    ]
    ch = deribit.parse_book_summary(raw, "BTC-", "BTC", "inverse", None)
    sk = ch.meta["n_skipped"]
    assert sk == {"bad_name": 1, "expired": 1, "no_underlying_px": 1}
    q = next(q for q in ch.quotes if q.symbol == "BTC-25DEC26-52000-C")
    assert q.bid is None and q.venue_iv is None
    with pytest.raises(ValueError):
        deribit.parse_book_summary(raw, "BTC-", "BTC", "coin", None)
    with pytest.raises(SourceError):
        deribit.parse_book_summary({"error": {"code": 1}}, "BTC-", "BTC", "inverse", None)


def test_deribit_fetch_chain_offline(monkeypatch):
    calls = []

    def fake_get(url, **kw):
        calls.append(url)
        if "get_book_summary_by_currency" in url:
            return load("deribit_book_summary_usdc.json" if "USDC" in url else "deribit_book_summary_btc.json")
        if "index_name=hype_usdc" in url:
            return {"result": {"index_price": 61.205}}
        if "index_name=btc_usd" in url:
            raise HttpError("HTTP 503 for https://www.deribit.com/api/v2/public/get_index_price")
        raise AssertionError(url)
    monkeypatch.setattr(deribit, "get_json", fake_get)
    ch = deribit.fetch_chain("USDC", "HYPE_USDC-", "HYPE")
    assert ch.settlement == "linear" and ch.spot == 61.205 and ch.meta["index_name"] == "hype_usdc"
    # index down -> spot from estimated_delivery_price, flagged
    ch = deribit.fetch_chain("BTC", "BTC-", "BTC")
    assert ch.settlement == "inverse" and ch.meta["spot_source"] == "estimated_delivery_price"
    assert ch.spot == pytest.approx(47811.44, rel=1e-3)
    with pytest.raises(SourceError):
        deribit.fetch_chain("USDC", "DOGE_USDC-", "DOGE")
    assert deribit.index_name_for("ETH", "inverse") == "eth_usd"
    assert deribit.index_name_for("SOL", "linear") == "sol_usdc"


# =============================================================================
# CBOE
# =============================================================================

def test_occ_symbols_parse_from_the_right():
    assert cboe.parse_occ("MU270319P01220000") == ("MU", date(2027, 3, 19), "P", 1220.0)
    assert cboe.parse_occ("MU261218C00742500") == ("MU", date(2026, 12, 18), "C", 742.5)
    assert cboe.parse_occ("B1MU261218C00740000")[0] == "B1MU"
    assert cboe.parse_occ("SPXW  261218C05000500") == ("SPXW", date(2026, 12, 18), "C", 5000.5)
    assert cboe.parse_occ("GLD1261218P00012500")[0] == "GLD1"            # adjusted root
    for bad in ("", "MU", "MU261218X00740000", "MU2612A8C00740000", "261218C00740000", None):
        with pytest.raises((ValueError, TypeError)):
            cboe.parse_occ(bad)


def test_cboe_expiry_is_1600_new_york_dst_aware():
    assert cboe.expiry_instant(date(2026, 12, 18)) == datetime(2026, 12, 18, 21, 0, tzinfo=UTC)   # EST
    assert cboe.expiry_instant(date(2027, 6, 18)) == datetime(2027, 6, 18, 20, 0, tzinfo=UTC)     # EDT
    # around the 2027 spring-forward (Sun 14 Mar) and fall-back (Sun 7 Nov)
    assert cboe.expiry_instant(date(2027, 3, 12)).hour == 21
    assert cboe.expiry_instant(date(2027, 3, 15)).hour == 20
    assert cboe.expiry_instant(date(2027, 11, 5)).hour == 20
    assert cboe.expiry_instant(date(2027, 11, 8)).hour == 21


def test_cboe_early_close_days_settle_and_freeze_at_1300():
    early = []
    d = date(2025, 1, 1)
    while d < date(2029, 1, 1):
        if cboe.is_early_close(d):
            early.append(d.isoformat())
        d += timedelta(days=1)
    # NYSE's published 13:00 closes; Fri 3 Jul 2026 and Fri 24 Dec 2027 are holidays, not early closes
    assert early == ["2025-07-03", "2025-11-28", "2025-12-24", "2026-11-27", "2026-12-24",
                     "2027-11-26", "2028-07-03", "2028-11-24"]
    assert cboe.session_close(date(2026, 12, 24)) == cboe.EARLY_CLOSE
    assert cboe.session_close(date(2026, 12, 23)) == cboe.SESSION_CLOSE
    # Christmas-week weeklies expire Thu 24 Dec 2026 at 13:00 ET = 18:00Z (not 21:00Z)
    assert cboe.expiry_instant(date(2026, 12, 24)) == datetime(2026, 12, 24, 18, 0, tzinfo=UTC)
    assert cboe.expiry_instant(date(2028, 7, 3)) == datetime(2028, 7, 3, 17, 0, tzinfo=UTC)     # EDT


def test_cboe_as_of_on_and_after_an_early_close():
    # on the day: a 12:59:59 last trade means the 13:00 session is over -> close, not intraday
    # (the after-hours current_price must not become spot for a chain frozen at 13:00)
    hdr = {"close": 700.0, "current_price": 703.5, "last_trade_time": "2026-12-24T12:59:59", "options": []}
    as_of, spot, rule = cboe.as_of_and_spot(hdr)
    assert (as_of, spot, rule) == (datetime(2026, 12, 24, 18, 0, tzinfo=UTC), 700.0, "close")
    # intraday on the same day is still intraday
    hdr = dict(hdr, last_trade_time="2026-12-24T11:15:00")
    assert cboe.as_of_and_spot(hdr) == (datetime(2026, 12, 24, 16, 15, tzinfo=UTC), 703.5, "intraday")
    # pre-market on the next session: the previous session closed at 13:00 ET
    hdr = {"close": 700.0, "current_price": 701.0, "last_trade_time": "2026-12-28T08:10:00",
           "options": [{"last_trade_time": "2026-12-24T12:58:00"}]}
    assert cboe.as_of_and_spot(hdr) == (datetime(2026, 12, 24, 18, 0, tzinfo=UTC), 700.0, "premarket")
    # a normal day keeps the 15:59 rule: 12:59 there is intraday
    hdr = {"close": 700.0, "current_price": 703.5, "last_trade_time": "2026-12-23T12:59:59", "options": []}
    assert cboe.as_of_and_spot(hdr)[2] == "intraday"


def test_cboe_fetch_uses_short_timeout(monkeypatch):
    seen = {}

    def fake_get(url, *, headers=None, timeout=None, **kw):
        seen.update(url=url, timeout=timeout, headers=headers)
        raise HttpError("HTTP 503 for " + url)

    monkeypatch.setattr(cboe, "get_json", fake_get)
    with pytest.raises(HttpError):
        cboe.fetch_chain("MU")
    assert seen["timeout"] == cboe.TIMEOUT_S <= 15.0
    assert seen["headers"]["Referer"] == "https://www.cboe.com/"


def test_cboe_builtin_dst_fallback_matches_tz_database():
    from zoneinfo import ZoneInfo
    ny, fb = ZoneInfo("America/New_York"), cboe._USEastern()
    d = date(2025, 1, 1)
    while d < date(2029, 1, 1):
        for hh, mm in ((9, 30), (16, 0)):
            local = datetime(d.year, d.month, d.day, hh, mm)
            assert local.replace(tzinfo=fb).utcoffset() == local.replace(tzinfo=ny).utcoffset(), local
        d += timedelta(days=1)


def test_cboe_parse_mu_closed_session():
    raw = load("cboe_MU.json")
    hdr = raw["data"]
    ch = cboe.parse_cboe(raw, "MU")
    assert ch.venue == "cboe" and ch.underlying == "MU"
    assert ch.settlement == "equity" and ch.exercise == "american" and ch.forwards == {}
    # last_trade_time 15:59:59 ET -> session closed: spot = close, as_of = 16:00 ET (21:00Z in December)
    assert hdr["last_trade_time"] == "2026-12-11T15:59:59"
    assert ch.as_of == datetime(2026, 12, 11, 21, 0, tzinfo=UTC)
    assert ch.spot == hdr["close"] == 756.75 and ch.meta["as_of_rule"] == "close"
    assert ch.meta["venue_close"] == 756.75 and ch.meta["current_price"] == hdr["current_price"]
    assert ch.meta["iv30_venue"] == pytest.approx(hdr["iv30"] / 100.0)
    # same-day (2026-12-11) rows expire exactly at as_of -> dropped; binaries (B1MU) -> dropped
    assert ch.meta["n_skipped"].get("expired") == 8
    assert ch.meta["dropped_roots"] == {"B1MU": 4}
    assert all(q.symbol.startswith("MU2") for q in ch.quotes)
    assert len(ch.quotes) == (84 + 2) + 26 + (36 + 2)        # incl. 4 zero-bid wing rows
    assert {q.expiry for q in ch.quotes} == {datetime(2026, 12, 18, 21, tzinfo=UTC),
                                            datetime(2027, 1, 15, 21, tzinfo=UTC),
                                            datetime(2027, 3, 19, 20, tzinfo=UTC)}   # March 19 is EDT
    rows = {r["option"]: r for r in hdr["options"]}
    for q in ch.quotes:
        r = rows[q.symbol]
        assert q.strike == int(q.symbol[-8:]) / 1000.0
        assert q.bid == (r["bid"] or None) and q.ask == (r["ask"] or None)       # 0 -> None
        assert q.venue_iv == (r["iv"] or None)
        if q.venue_iv is None:
            assert q.venue_delta is None and q.venue_vega is None
        else:
            assert 0.05 < q.venue_iv < 9                                        # decimals, not percent
    assert any(q.bid is None for q in ch.quotes)
    # CBOE ivs are decimals: ATM 1-week vol ~1.0 (earnings week) vs iv30 78.7 (percent)
    atm = [q for q in ch.quotes if q.expiry.day == 18 and abs(q.strike - 756.75) < 6]
    assert all(0.8 < q.venue_iv < 1.3 for q in atm)
    # CBOE vega is per vol point: ~F*sqrt(T)*phi(d1)/100
    T = year_frac(ch.as_of, atm[0].expiry)
    assert atm[0].venue_vega == pytest.approx(b76_vega(756.75, atm[0].strike, T, atm[0].venue_iv) / 100, rel=0.05)


def test_cboe_intraday_rule_uses_current_price_and_last_trade_time():
    raw = copy.deepcopy(load("cboe_MU.json"))
    raw["data"]["last_trade_time"] = "2026-12-11T14:32:10"
    ch = cboe.parse_cboe(raw, "MU")
    assert ch.meta["as_of_rule"] == "intraday"
    assert ch.as_of == datetime(2026, 12, 11, 19, 32, 10, tzinfo=UTC)
    assert ch.spot == raw["data"]["current_price"]
    assert ch.meta["n_skipped"].get("expired", 0) == 0          # the 16:00 same-day expiry is still alive
    # summer: EDT is UTC-4
    raw["data"]["last_trade_time"] = "2026-07-15T11:00:00"
    assert cboe.parse_cboe(raw, "MU").as_of == datetime(2026, 7, 15, 15, 0, tzinfo=UTC)


def test_cboe_premarket_and_fallback_rules():
    raw = copy.deepcopy(load("cboe_MU.json"))
    raw["data"]["last_trade_time"] = "2026-12-14T08:15:00"             # Monday pre-market
    ch = cboe.parse_cboe(raw, "MU")
    assert ch.meta["as_of_rule"] == "premarket"
    assert ch.as_of == datetime(2026, 12, 11, 21, 0, tzinfo=UTC)       # Friday close (from option trade dates)
    assert ch.spot == raw["data"]["close"]
    raw = copy.deepcopy(load("cboe_MU.json"))
    raw["data"]["close"] = 0
    ch = cboe.parse_cboe(raw, "MU")
    assert ch.meta["as_of_rule"] == "close+fallback" and ch.spot == raw["data"]["current_price"]
    raw["data"]["last_trade_time"] = None                               # proxy: latest option trade
    assert cboe.parse_cboe(raw, "MU").meta["as_of_rule"].endswith("+ltt_from_options")


def test_cboe_degrades_on_bad_rows_and_roots_override():
    raw = copy.deepcopy(load("cboe_MU.json"))
    raw["data"]["options"] += ["junk", {"option": "NOTANOCC"}, {"option": None}]
    ch = cboe.parse_cboe(raw, "MU")
    assert ch.meta["n_skipped"]["bad_symbol"] == 2 and ch.meta["n_skipped"]["bad_row"] == 1
    assert len(ch.quotes) == 150
    both = cboe.parse_cboe(raw, "MU", roots={"MU", "B1MU"})
    assert len(both.quotes) == 154 and both.meta["dropped_roots"] == {}
    with pytest.raises(ValueError):
        cboe.parse_cboe({"data": None}, "MU")


def test_cboe_fetch_sends_browser_headers(monkeypatch):
    seen = {}

    def fake_get(url, headers=None, **kw):
        seen["url"], seen["headers"] = url, headers
        return load("cboe_MU.json")
    monkeypatch.setattr(cboe, "get_json", fake_get)
    ch = cboe.fetch_chain("mu")
    assert seen["url"] == "https://cdn.cboe.com/api/global/delayed_quotes/options/MU.json"
    assert seen["headers"]["User-Agent"] == config.BROWSER_USER_AGENT
    assert seen["headers"]["Referer"] == "https://www.cboe.com/"
    assert seen["headers"]["Origin"] == "https://www.cboe.com"
    assert ch.meta["source_url"] == seen["url"] and len(ch.quotes) == 150


# =============================================================================
# Bybit
# =============================================================================

def test_bybit_symbols():
    assert bybit.parse_symbol("HYPE-29JAN27-45-P-USDT") == ("HYPE", datetime(2027, 1, 29, 8, tzinfo=UTC), 45.0, "P")
    assert bybit.parse_symbol("BTC-27MAR27-100000-C") == ("BTC", datetime(2027, 3, 27, 8, tzinfo=UTC), 100000.0, "C")
    for bad in ("HYPE-29JAN27-45", "HYPE-29JAN27-45-Q-USDT", "HYPEUSDT"):
        with pytest.raises(ValueError):
            bybit.parse_symbol(bad)


def test_bybit_parse_fixture_units():
    raw = load("bybit_tickers_hype.json")
    rows = {r["symbol"]: r for r in raw["result"]["list"]}
    ch = bybit.parse_bybit(raw, "HYPE")
    assert ch.venue == "bybit" and ch.settlement == "linear" and ch.exercise == "european"
    assert ch.as_of == datetime.fromtimestamp(raw["time"] / 1000, UTC)
    assert ch.spot == pytest.approx(statistics.median(float(r["indexPrice"]) for r in rows.values()))
    assert len(ch.quotes) == len(rows) and len(ch.forwards) == 2
    for q in ch.quotes:
        r = rows[q.symbol]
        assert q.expiry.hour == 8 and q.expiry.tzinfo is not None
        assert q.venue_iv == float(r["markIv"]) and 0.1 < q.venue_iv < 5        # already decimal
        assert q.bid == (float(r["bid1Price"]) or None) and q.ask == (float(r["ask1Price"]) or None)
        assert q.venue_bid_iv == (float(r["bid1Iv"]) or None)
        assert q.underlying_px == float(r["underlyingPrice"])
    assert any(q.ask is None for q in ch.quotes) and any(q.venue_ask_iv is None for q in ch.quotes)
    # convention: markPrice == Black76(underlyingPrice, K, T, markIv), r = 0
    dv = []
    for q in ch.quotes:
        T = year_frac(ch.as_of, q.expiry)
        vega = b76_vega(q.underlying_px, q.strike, T, q.venue_iv)
        if vega > 1e-3 * q.underlying_px * math.sqrt(T):
            dv.append(abs(b76(q.underlying_px, q.strike, T, q.venue_iv, q.cp) - q.mark) / vega * 100)
    assert statistics.median(dv) < 0.05


def test_bybit_errors_and_other_bases():
    with pytest.raises(SourceError):
        bybit.parse_bybit({"retCode": 10001, "retMsg": "params error"}, "HYPE")
    raw = copy.deepcopy(load("bybit_tickers_hype.json"))
    raw["result"]["list"].append({**raw["result"]["list"][0], "symbol": "SOL-29JAN27-50-C-USDT"})
    raw["result"]["list"].append({"symbol": "garbage"})
    ch = bybit.parse_bybit(raw, "HYPE")
    assert ch.meta["n_skipped"] == {"other_base": 1, "bad_symbol": 1}


# =============================================================================
# dispatcher + smoke
# =============================================================================

def test_dispatcher_routes_by_spec(monkeypatch):
    calls = []
    monkeypatch.setattr(deribit, "fetch_chain", lambda *a: calls.append(("deribit",) + a) or "D")
    monkeypatch.setattr(cboe, "fetch_chain", lambda *a: calls.append(("cboe",) + a) or "C")
    monkeypatch.setattr(bybit, "fetch_chain", lambda *a: calls.append(("bybit",) + a) or "B")
    U = config.UNIVERSE_BY_ID
    assert sources.fetch_chain_for(U["HYPE"]) == "D"
    assert sources.fetch_chain_for(U["BTC"]) == "D"
    assert sources.fetch_chain_for(U["GOLD"]) == "C"
    assert sources.fetch_cross_check("bybit", "HYPE") == "B"
    assert sources.fetch_venue_chain("deribit", "SOL") == "D"
    assert calls == [("deribit", "USDC", "HYPE_USDC-", "HYPE"), ("deribit", "BTC", "BTC-", "BTC"),
                     ("cboe", "GLD"), ("bybit", "HYPE"), ("deribit", "USDC", "SOL_USDC-", "SOL")]
    with pytest.raises(ValueError):
        sources.fetch_venue_chain("nasdaq", "MU")


def test_smoke_reports_failures_without_crashing(monkeypatch):
    from volsurf.sources import smoke

    snap = PerpSnapshot("BTC", "", AS_OF, 100.0, 100.0, 100.0, 1e-5, 1.0, 1.0, 99.0, 0.0, 99.9, 100.1, 40.0)

    def fake_perps(dex):
        if dex == "xyz":
            raise HttpError("HTTP 503 for https://api.hyperliquid.xyz/info")
        return {"BTC": snap}

    q = OptionQuote("deribit", "BTC-18DEC26-100-C", "BTC", datetime(2026, 12, 18, 8, tzinfo=UTC), 100.0, "C",
                    bid=1.0, ask=1.2)

    def fake_chain(spec):
        if spec.id == "BTC":
            return OptionChain("deribit", "BTC", AS_OF, 99.5, [q, q])
        raise SourceError("cboe: no live MU options in the feed")
    monkeypatch.setattr(smoke.hl, "fetch_perps", fake_perps)
    monkeypatch.setattr(smoke, "fetch_chain_for", fake_chain)
    out = io.StringIO()
    rc = smoke.run(only=["BTC", "MU"], out=out)
    text = out.getvalue()
    assert rc == 1
    assert "BTC" in text and "1.005" in text                      # ratio 100/99.5
    assert "HttpError: HTTP 503" in text and "SourceError: cboe: no live MU options" in text
    assert "Traceback" not in text


# =============================================================================
# live (opt-in: pytest --live)
# =============================================================================

@pytest.mark.live
def test_live_hyperliquid():
    main, xyz = hl.fetch_perps(""), hl.fetch_perps("xyz")
    for spec in config.UNIVERSE:
        book = xyz if spec.hl_dex == "xyz" else main
        assert spec.hl_symbol in book, spec.id
    assert main["BTC"].mid > 0 and xyz["xyz:MU"].mid > 0
    now = datetime.now(UTC)
    end = int(now.timestamp() * 1000)
    cs = hl.fetch_candles("BTC", "1h", end - 48 * 3_600_000, end)
    assert len(cs) >= 40
    px, used = hl.price_at("BTC", now - timedelta(minutes=10))
    assert px and px > 0 and used == "1m"


@pytest.mark.live
def test_live_deribit():
    btc = deribit.fetch_chain("BTC", "BTC-", "BTC")
    assert btc.settlement == "inverse" and btc.spot > 0 and len(btc.quotes) > 200 and len(btc.forwards) >= 4
    hype = deribit.fetch_chain("USDC", "HYPE_USDC-", "HYPE")
    assert hype.settlement == "linear" and hype.spot > 0 and len(hype.quotes) > 30
    assert hype.meta["spot_source"] == "index:hype_usdc"


@pytest.mark.live
def test_live_cboe():
    ch = cboe.fetch_chain("MU")
    assert len(ch.quotes) > 500 and ch.spot > 0 and ch.meta["iv30_venue"] > 0.05
    assert all(q.expiry > ch.as_of for q in ch.quotes)


@pytest.mark.live
def test_live_bybit():
    ch = bybit.fetch_chain("HYPE")
    assert len(ch.quotes) > 30 and ch.spot > 0 and ch.forwards
