"""Auto-generated desk note (DESIGN.md §8): 3-7 plain-English sentences, every
number taken from the asset payload. Neutral and explanatory — it describes
what the options market is pricing; it never recommends a trade.

Price levels are quoted in the Hyperliquid frame (what a Hyperliquid user
sees); dates are human ('Fri 18 Dec').
"""

from __future__ import annotations

import math
from datetime import date

from .config import HL_FUNDING_BASELINE_TOL_ANN

__all__ = ["desk_note", "human_date", "fmt_price", "term_shape"]


def _ok(x) -> bool:
    return x is not None and isinstance(x, (int, float)) and math.isfinite(x)


def human_date(label: str) -> str:
    """'2026-12-18' -> 'Fri 18 Dec'."""
    try:
        d = date.fromisoformat(label)
    except (TypeError, ValueError):
        return str(label)
    return f"{d:%a} {d.day} {d:%b}"


def fmt_price(x: float) -> str:
    """Readable price: 47,790 / 771.3 / 61.28 / 0.5432."""
    if not _ok(x):
        return "n/a"
    ax = abs(x)
    if ax >= 1000:
        return f"{x:,.0f}"
    if ax >= 100:
        return f"{x:,.1f}"
    if ax >= 1:
        return f"{x:,.2f}"
    return f"{x:.4f}"


def _pct(x: float, nd: int = 1) -> str:
    return f"{100.0 * x:.{nd}f}%"


def _pts(x: float) -> str:
    return f"{100.0 * x:+.1f} vol pts"


def _pick(expiries: list[dict], days: float, *, min_days: float = 0.0) -> dict | None:
    c = [e for e in expiries if _ok(e.get("days")) and e["days"] >= min_days and _ok(e.get("atm_iv"))]
    return min(c, key=lambda e: abs(e["days"] - days)) if c else None


def desk_note(a: dict) -> list[str]:
    """Build the desk note from an (unsanitized) asset payload dict. Never raises:
    a sentence whose inputs are missing is simply left out."""
    out: list[str] = []
    try:
        _expected_move(a, out)
        _skew(a, out)
        _term(a, out)
        _vrp(a, out)
        _carry(a, out)
        _weekend(a, out)
        _cross(a, out)
    except Exception as exc:  # noqa: BLE001 - narrative must never break a build
        out.append(f"(desk note incomplete: {type(exc).__name__})")
    return out[:7]


def _expected_move(a: dict, out: list[str]) -> None:
    ex = a.get("expiries") or []
    if not ex:
        return
    front = next((e for e in ex if _ok(e.get("days")) and e["days"] >= 2.0 and _ok(e.get("implied_move_pct"))), None)
    front = front or next((e for e in ex if _ok(e.get("implied_move_pct"))), None)
    if front is None:
        return
    e30 = _pick(ex, 30.0, min_days=front["days"] + 1.0)
    name = a.get("name") or a.get("id")
    s = (f"Options price an expected move of ±{_pct(front['implied_move_pct'])} in {name} by "
         f"{human_date(front['expiry'])} ({front['days']:.0f}d out")
    if _ok(front.get("forward_hl")) and _ok(front.get("atm_iv")) and _ok(front.get("T")):
        sd = front["atm_iv"] * math.sqrt(front["T"])
        lo, hi = front["forward_hl"] * math.exp(-sd), front["forward_hl"] * math.exp(sd)
        s += f"; 1-sd range about {fmt_price(lo)}–{fmt_price(hi)} on the Hyperliquid price"
        if (a.get("weekend") or {}).get("active"):
            # off-hours the range is centred on the forward at the venue close, not on today's perp price
            s += ", centred on the forward at the last close"
    s += ")"
    if e30 is not None and _ok(e30.get("implied_move_pct")):
        s += f" and ±{_pct(e30['implied_move_pct'])} by {human_date(e30['expiry'])} (~{e30['days']:.0f}d)"
    s += ". That is the ATM straddle's expected absolute move; a 1-sd move is about 1.25x larger."
    out.append(s)


def _skew(a: dict, out: list[str]) -> None:
    cm = a.get("cm30") or {}
    rr, bf = cm.get("rr25"), cm.get("bf25")
    if not _ok(rr):
        return
    if rr < -0.005:
        s = (f"30-day 25Δ risk reversal is {_pts(rr)}: puts trade over calls — the market pays up "
             f"for downside protection")
    elif rr > 0.005:
        s = (f"30-day 25Δ risk reversal is {_pts(rr)}: calls trade over puts — demand for upside "
             f"(call chasing or short-squeeze hedging)")
    else:
        s = f"30-day 25Δ risk reversal is {_pts(rr)}: the smile is close to symmetric"
    if _ok(bf):
        s += (f"; the 25Δ butterfly is {_pts(bf)}, the premium both wings carry over ATM "
              f"(how fat the market thinks the tails are)")
    out.append(s + ".")


#: a front-vs-back ATM gap smaller than max(TERM_FLAT_PTS, TERM_FLAT_REL * back vol) is "roughly flat":
#: 2 vol pts is noise on a 90 %-vol crypto curve, so the band scales with the vol level.
TERM_FLAT_PTS = 0.02
TERM_FLAT_REL = 0.05


def term_shape(front_iv: float, back_iv: float) -> str:
    """'inverted' | 'contango' | 'flat' for a front and a back ATM vol (decimals)."""
    band = max(TERM_FLAT_PTS, TERM_FLAT_REL * abs(back_iv))
    if front_iv > back_iv + band:
        return "inverted"
    if front_iv < back_iv - band:
        return "contango"
    return "flat"


def _term(a: dict, out: list[str]) -> None:
    ex = [e for e in (a.get("expiries") or []) if _ok(e.get("atm_iv"))]
    if len(ex) >= 2:
        front = next((e for e in ex if e["days"] >= 2.0), ex[0])
        back = _pick(ex, 90.0, min_days=front["days"] + 14.0)
        if back is not None:
            f, b = front["atm_iv"], back["atm_iv"]
            ev_after = any(str(e.get("from", "")) >= str(front["expiry"]) for e in (a.get("events") or []))
            kind = term_shape(f, b)
            if kind == "inverted":
                shape = "inverted (front above back) — near-term stress or a scheduled event is priced"
            elif kind == "contango":
                shape = ("in contango (front below back) — the front expiry settles before the event below"
                         if ev_after else "in contango (front below back) — a calm near term, the usual state")
            else:
                shape = (f"roughly flat (front and back within "
                         f"{100 * max(TERM_FLAT_PTS, TERM_FLAT_REL * abs(b)):.0f} vol pts)")
            out.append(f"The ATM term structure is {shape}: {_pct(f, 0)} for {human_date(front['expiry'])} vs "
                       f"{_pct(b, 0)} for {human_date(back['expiry'])} (~{back['days']:.0f}d).")
    evs = a.get("events") or []
    if evs:
        ev = max(evs, key=lambda e: e.get("implied_move_pct") or 0.0)
        if _ok(ev.get("fwd_vol")) and _ok(ev.get("implied_move_pct")):
            what = "earnings" if a.get("class") == "equity" else "a scheduled event"
            out.append(f"Forward vol jumps to {_pct(ev['fwd_vol'], 0)} between {human_date(ev['from'])} and "
                       f"{human_date(ev['to'])} — a kink consistent with {what}; the excess variance implies an "
                       f"event move of about ±{_pct(ev['implied_move_pct'])} (1-sd).")


def _vrp(a: dict, out: list[str]) -> None:
    iv = (a.get("cm30") or {}).get("atm_iv")
    rv = ((a.get("realized") or {}).get("cc") or {}).get("30d")
    vrp = a.get("vrp30")
    if not (_ok(iv) and _ok(rv) and _ok(vrp)):
        return
    if vrp > 0.01:
        verdict = "implied is rich to realized (the usual variance risk premium sellers collect)"
    elif vrp < -0.01:
        verdict = "implied is cheap to realized (the market expects calmer days than it just had)"
    else:
        verdict = "implied and realized roughly agree"
    s = (f"30-day implied {_pct(iv, 0)} vs {_pct(rv, 0)} realized on Hyperliquid over the last 30 days: "
         f"{verdict}, {_pts(vrp)}")
    if a.get("class") in ("equity", "index") or (a.get("venue") or {}).get("name") == "cboe":
        s += " (perp RV is diluted by quiet weekends)"
    out.append(s + ".")


def _carry(a: dict, out: list[str]) -> None:
    """Funding vs options carry. Hyperliquid funding has a fixed interest baseline per dex
    (``hl.funding_baseline_ann``); only the part above or below it says who pays up."""
    hl = a.get("hl") or {}
    f = hl.get("funding_ann")
    if not _ok(f):
        return
    s = f"Hyperliquid funding runs at {_pct(f)} annualized"
    g = a.get("greeks_atm") or {}
    ex = [e for e in (a.get("expiries") or []) if e.get("expiry") == g.get("expiry")]
    carry = (f"{_pct(ex[0]['carry'])} of carry implied by the {human_date(ex[0]['expiry'])} options forward"
             if ex and _ok(ex[0].get("carry")) else None)
    base = hl.get("funding_baseline_ann")
    if not _ok(base):
        s += f" ({'longs pay shorts' if f >= 0 else 'shorts pay longs'})"
        if carry:
            s += f", vs {carry}"
        out.append(s + ".")
        return
    if carry:
        s += f" (vs {carry})"
    if abs(f - base) <= HL_FUNDING_BASELINE_TOL_ANN:
        s += (": that is the venue's fixed baseline interest rate with no premium on top, so it says nothing "
              "about crowding either way")
    elif f > base:
        s += (f": {100 * (f - base):.1f} points above the {_pct(base)} baseline — longs pay a premium for "
              f"leverage (the perp trades above its oracle)")
    else:
        who = "longs still pay shorts, but less than the baseline" if f >= 0 else "shorts pay longs"
        s += (f": {100 * (base - f):.1f} points below the {_pct(base)} baseline — {who}; the perp trades below "
              f"its oracle, a sign of short demand")
    out.append(s + ".")


def _weekend(a: dict, out: list[str]) -> None:
    w = a.get("weekend")
    if not w or not w.get("active") or not _ok(w.get("move_pct")):
        return
    hours = w.get("hours") or 0.0
    s = (f"Since the listed market's last close ({hours:.0f}h ago) the 24/7 perp has moved "
         f"{100 * w['move_pct']:+.2f}%")
    if _ok(w.get("z")):
        s += (f", {w['z']:+.1f}σ against front implied vol (calendar-time vol overstates weekend variance, "
              f"so the move is more unusual than that)")
    out.append(s + "; options will reprice to it at the open.")


def _cross(a: dict, out: list[str]) -> None:
    for e in a.get("expiries") or []:
        cr = e.get("cross") or []
        pts = sorted((c["k"], c["iv"]) for c in cr if _ok(c.get("k")) and _ok(c.get("iv")))
        lo = [p for p in pts if p[0] <= 0]
        hi = [p for p in pts if p[0] >= 0]
        if not lo or not hi or not _ok(e.get("atm_iv")):
            continue
        (k0, v0), (k1, v1) = lo[-1], hi[0]
        atm_x = v0 if k1 == k0 else v0 + (v1 - v0) * (-k0) / (k1 - k0)
        venue = cr[0].get("venue", "the cross venue").capitalize()
        out.append(f"{venue} prices {human_date(e['expiry'])} ATM at {_pct(atm_x)} vs {_pct(e['atm_iv'])} on "
                   f"{(a.get('venue') or {}).get('name', 'the main venue').capitalize()} "
                   f"({100 * (atm_x - e['atm_iv']):+.1f} vol pts).")
        return
