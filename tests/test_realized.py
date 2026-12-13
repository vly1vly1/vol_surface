"""Realized-vol estimators (volsurf/realized.py) on synthetic GBM paths — offline."""
from __future__ import annotations

import math
from datetime import datetime, timezone

import numpy as np
import pytest

from volsurf import realized as R
from volsurf.types import Candle

DAY_MS = 86_400_000
HOUR_MS = 3_600_000
T0 = int(datetime(2025, 1, 1, tzinfo=timezone.utc).timestamp() * 1000)


def gbm_ohlc(n_bars: int, sigma: float, ppy: float, steps: int = 400, seed: int = 7, s0: float = 100.0):
    """OHLC bars of a driftless (martingale) GBM sampled ``steps`` times per bar.
    Returns arrays o, h, l, c (bar i opens at the previous close)."""
    rng = np.random.default_rng(seed)
    dt = 1.0 / (ppy * steps)
    z = rng.standard_normal((n_bars, steps))
    inc = sigma * math.sqrt(dt) * z - 0.5 * sigma * sigma * dt
    logp = math.log(s0) + np.cumsum(inc.ravel()).reshape(n_bars, steps)
    opens = np.concatenate(([math.log(s0)], logp[:-1, -1]))
    path = np.concatenate((opens[:, None], logp), axis=1)
    return np.exp(opens), np.exp(path.max(axis=1)), np.exp(path.min(axis=1)), np.exp(logp[:, -1])


def to_candles(o, h, l, c, interval_ms: int, t0: int = T0) -> list[Candle]:
    return [Candle(t=t0 + i * interval_ms, T=t0 + (i + 1) * interval_ms - 1, o=float(o[i]), h=float(h[i]),
                   l=float(l[i]), c=float(c[i]), v=1.0, n=1) for i in range(len(c))]


SIGMA = 0.60
PPY = 365.0


@pytest.fixture(scope="module")
def daily_path():
    return gbm_ohlc(1500, SIGMA, PPY, steps=400, seed=11)


def test_close_to_close_recovers_sigma(daily_path):
    o, h, l, c = daily_path
    r = R.log_returns(c)
    assert r.size == c.size - 1
    est = R.cc_vol(r, PPY)
    # standard error ~ sigma / sqrt(2 n) ~ 1.1 %
    assert est == pytest.approx(SIGMA, rel=0.05)
    assert R.cc_vol(r, PPY, demean=True) == pytest.approx(SIGMA, rel=0.05)


@pytest.mark.parametrize("name", ["parkinson", "garman_klass", "rogers_satchell", "yang_zhang"])
def test_range_estimators_recover_sigma(daily_path, name):
    o, h, l, c = daily_path
    if name == "parkinson":
        est = R.parkinson(h, l, PPY)
    else:
        est = getattr(R, name)(o, h, l, c, PPY)
    # range estimators see a discretely sampled path (400 steps/bar), whose high/low
    # under-shoot the continuous extremes by ~0.58 sigma sqrt(dt): a few % low bias.
    assert 0.90 * SIGMA < est < 1.04 * SIGMA, (name, est)


def test_range_estimators_more_efficient_than_close_close():
    """Across independent short (30-bar) samples, Garman-Klass scatters less than close-to-close."""
    cc, gk = [], []
    for seed in range(60):
        o, h, l, c = gbm_ohlc(31, SIGMA, PPY, steps=200, seed=100 + seed)
        cc.append(R.cc_vol(R.log_returns(c), PPY))
        gk.append(R.garman_klass(o[1:], h[1:], l[1:], c[1:], PPY))
    assert np.std(gk) < 0.75 * np.std(cc)


def test_estimators_degrade_to_nan():
    assert math.isnan(R.cc_vol(np.array([0.01]), PPY))
    assert math.isnan(R.cc_vol(np.array([np.nan, np.nan, np.nan]), PPY))
    assert math.isnan(R.parkinson(np.array([]), np.array([]), PPY))


def test_rolling_and_cone_shapes(daily_path):
    c = daily_path[3][:400]
    r = R.log_returns(c)
    roll = R.rolling_cc(r, 30, PPY)
    assert roll.shape == r.shape
    assert np.all(np.isnan(roll[:29])) and np.all(np.isfinite(roll[29:]))
    assert roll[-1] == pytest.approx(R.cc_vol(r[-30:], PPY), rel=1e-10)
    cone = R.vol_cone(r, (7, 30, 90), PPY)
    assert cone["windows"] == [7, 30, 90]
    for i in range(3):
        q = [cone[k][i] for k in ("min", "p25", "p50", "p75", "max")]
        assert all(a <= b + 1e-12 for a, b in zip(q, q[1:]))
        assert q[0] <= cone["current"][i] <= q[-1]
    # cone narrows with the window (sampling noise ~ 1/sqrt(window))
    assert cone["max"][0] - cone["min"][0] > cone["max"][2] - cone["min"][2]
    # too short a history -> nan entries, not a crash
    short = R.vol_cone(r[:5], (7,), PPY)
    assert math.isnan(short["p50"][0])


def test_rolling_tolerates_sparse_nans():
    r = np.full(40, 0.02)
    r[35] = np.nan                       # 1 of 30 missing -> still computed
    out = R.rolling_cc(r, 30, PPY)
    assert out[-1] == pytest.approx(0.02 * math.sqrt(PPY))
    r[20:35] = np.nan                    # half missing -> nan
    assert math.isnan(R.rolling_cc(r, 30, PPY)[-1])


def test_candles_to_arrays_filters_and_gaps():
    o, h, l, c = gbm_ohlc(10, SIGMA, PPY, steps=50, seed=3)
    cs = to_candles(o, h, l, c, DAY_MS)
    del cs[4]                                            # a missing day -> gap of 2
    bad = Candle(t=T0 + 20 * DAY_MS, T=T0 + 21 * DAY_MS - 1, o=10.0, h=9.0, l=8.0, c=9.5, v=0, n=0)  # h < o
    now_ms = cs[-1].T                                    # the last candle is still in progress
    arr = R.candles_to_arrays(cs + [bad, cs[2]], interval_ms=DAY_MS, now_ms=now_ms)
    assert arr["c"].size == 8                            # 9 complete, one missing; dup + bad + live dropped
    assert list(arr["gap"]) == [1, 1, 1, 1, 2, 1, 1, 1]  # day 4 is missing
    r = R.log_returns(arr["c"], arr["gap"])
    i = 4                                                # return across the gap is scaled by 1/sqrt(2)
    assert r[i - 1] == pytest.approx(math.log(arr["c"][i] / arr["c"][i - 1]) / math.sqrt(2))
    empty = R.candles_to_arrays(None, interval_ms=DAY_MS)
    assert empty["c"].size == 0


def test_detect_splits_forward_reverse_and_no_false_positive():
    base = np.array([100.0, 101.0, 99.5, 100.5])
    fwd = np.concatenate((base, base[-1] / 10 * np.array([1.02, 1.01, 1.03])))    # 10:1 + a 2 % move
    assert R.detect_splits(fwd) == [(4, pytest.approx(0.1))]
    rev = np.concatenate((base, base[-1] * 5 * np.array([0.97, 0.98])))          # 1:5 reverse - 3 %
    assert R.detect_splits(rev) == [(4, pytest.approx(5.0))]
    crash = np.concatenate((base, base[-1] * np.array([0.60, 0.62])))           # genuine -40 % day
    assert R.detect_splits(crash) == []
    drop30 = np.concatenate((base, base[-1] * np.array([0.70])))
    assert R.detect_splits(drop30) == []
    assert R.detect_splits(base) == []


def test_realized_block_on_gbm_with_split():
    n = 200
    o, h, l, c = gbm_ohlc(n, SIGMA, PPY, steps=200, seed=21)
    k = 150                                   # 10:1 split before bar 150
    o, h, l, c = (np.where(np.arange(n) >= k, x / 10.0, x) for x in (o, h, l, c))
    o[k] = c[k - 1] / 10.0 * (o[k] / (c[k - 1] / 10.0))   # opens continue the split-adjusted path
    daily = to_candles(o, h, l, c, DAY_MS)
    ho, hh, hl_, hc = gbm_ohlc(30 * 24, SIGMA, 24 * PPY, steps=30, seed=22)
    t_h0 = T0 + (n - 30) * DAY_MS
    hourly = to_candles(ho, hh, hl_, hc, HOUR_MS, t0=t_h0)
    now = datetime.fromtimestamp((T0 + n * DAY_MS) / 1000, tz=timezone.utc)

    raw = R.realized_block(daily, hourly, now, split_adjust=False)
    adj = R.realized_block(daily, hourly, now, split_adjust=True)
    assert raw["cc"]["90d"] > 2.0                           # the split poisons the unadjusted series
    assert adj["splits"] and adj["splits"][0]["ratio"] == "10:1" and adj["splits"][0]["factor"] == pytest.approx(0.1)
    assert adj["history_days"] == n
    for w in ("30d", "60d", "90d"):
        assert adj["cc"][w] == pytest.approx(SIGMA, rel=0.30)
    for name, v in adj["estimators_30d"].items():
        assert 0.35 < v < 0.95, (name, v)
    assert adj["hourly_7d"] == pytest.approx(SIGMA, rel=0.15)
    ser = adj["series"]
    assert len(ser["t"]) == len(ser["close"]) == len(ser["rv30"]) == n
    assert math.isnan(ser["rv30"][0]) and math.isfinite(ser["rv30"][-1])
    assert ser["t"][0] == "2025-01-01"
    assert max(ser["close"]) / min(ser["close"]) < 5          # adjusted closes are continuous
    assert adj["annualization_days"] == 365
    assert set(adj["cone"]) == {"windows", "min", "p25", "p50", "p75", "max", "current"}


def test_realized_block_never_raises_on_bad_input():
    now = datetime(2026, 12, 13, tzinfo=timezone.utc)
    out = R.realized_block(None, None, now)
    assert out["history_days"] == 0 and out["series"] is None
    assert all(math.isnan(v) for v in out["cc"].values())
    assert math.isnan(out["hourly_7d"])
    o, h, l, c = gbm_ohlc(12, SIGMA, PPY, steps=20, seed=5)
    out = R.realized_block(to_candles(o, h, l, c, DAY_MS), [], now)
    assert out["history_days"] == 12
    assert math.isfinite(out["cc"]["7d"]) and math.isnan(out["cc"]["30d"])
    assert all(math.isnan(v) for v in out["estimators_30d"].values())


def test_hourly_7d_needs_only_the_eight_days_the_build_fetches():
    """build.py fetches HOURLY_RV_DAYS (8) days of 1h candles, not 30 (Hyperliquid weight:
    +1 per 60 rows). hourly_7d must be complete from that window, in progress candle included."""
    from volsurf import build
    n = build.HOURLY_RV_DAYS * 24 + 1                     # what an 8-day window returns
    o, h, l, c = gbm_ohlc(n, SIGMA, PPY * 24, steps=50, seed=5)
    hourly = to_candles(o, h, l, c, HOUR_MS)
    now = datetime.fromtimestamp((hourly[-1].t + HOUR_MS // 2) / 1000, tz=timezone.utc)   # last one in progress
    blk = R.realized_block(None, hourly, now)
    assert blk["hourly_7d"] == pytest.approx(SIGMA, rel=0.2)
    short = R.realized_block(None, hourly[-(24 * 5):], now)           # < 5 days of returns: not enough
    assert math.isnan(short["hourly_7d"])
