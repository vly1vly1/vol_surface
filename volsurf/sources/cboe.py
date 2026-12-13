"""CBOE delayed US option chains (equities and ETFs; 15-minute delayed).

Public ``GET https://cdn.cboe.com/api/global/delayed_quotes/options/{TICKER}.json``.
No keys, but the CDN answers 403 unless the request looks like it comes from
the cboe.com quote page: a browser User-Agent (``config.BROWSER_USER_AGENT``)
**and** ``Referer``/``Origin: https://www.cboe.com``. The CDN then answers
with a 30x to ``cdn-api.cboe.com``; urllib's default opener follows it and
re-sends our headers (verified: final URL ``cdn-api.cboe.com``, HTTP 200).

Facts this module relies on (verified 2026-12-13, see DESIGN.md §3):

* ``data`` = underlying fields (``current_price, close, prev_day_close, bid,
  ask, iv30`` (percent), ``last_trade_time`` = America/New_York *local* time,
  e.g. ``2026-12-11T15:59:59``) + ``options`` (list of rows).
* ``current_price`` keeps moving after the 16:00 close (it was above the day's
  high on 2026-12-11 for MU), while ``close`` is the regular-session close
  that the closing option quotes refer to — hence the as_of/spot rule below.
* Option rows: ``option`` (OCC symbol), ``bid, ask, bid_size, ask_size, iv,
  open_interest, volume, delta, gamma, vega, theta, rho, theo, last_trade_time``.
  ``iv`` is already a **decimal** (MU ATM ~1.03 while ``iv30`` = 78.7 percent;
  CBOE's own ``theo`` reproduces with it). ``bid``/``ask``/``iv``/``theo`` of 0
  mean "none" -> ``None``. CBOE ``vega`` is per 1 vol point and ``theta`` per
  calendar day (checked against Black-Scholes by hand); stored as-is in the
  ``venue_*`` fields.
* OCC symbol = ROOT + YYMMDD + C|P + strike*1000 (8 digits). Parse from the
  RIGHT (the last 15 chars), the root is whatever is left. The feed also
  carries non-vanilla roots — e.g. ``B1MU``/``B1SPY``: $1 binary contracts
  (C+P theo == 1.00, zero OI) — so only ``root == ticker`` is kept by default
  (override with ``roots=``); dropped roots are counted in
  ``meta['dropped_roots']``.
* Expiry instant: the session close on the date, America/New_York (DST-aware):
  16:00 ET = 21:00Z in winter, 20:00Z in summer; 13:00 ET on NYSE early-close
  days (:func:`is_early_close`: the day after Thanksgiving, 24 Dec and 3 Jul
  when they are regular weekday sessions), when equity options stop trading at
  13:00 too. Same-day expired rows are in the feed -> dropped.
* US equity options are **American**; see DESIGN.md §3 for how we treat that.

Known limitation: a ``last_trade_time`` before 09:30 ET is handled as
"pre-market" (quotes are the previous session's) — see :func:`as_of_and_spot`.
"""

from __future__ import annotations

import logging
from collections import Counter
from datetime import date, datetime, time, timedelta, timezone, tzinfo

from ..config import BROWSER_USER_AGENT
from ..http import get_json
from ..types import OptionChain, OptionQuote
from . import SourceError, num, pos

log = logging.getLogger("volsurf.sources.cboe")

VENUE = "cboe"
URL_TEMPLATE = "https://cdn.cboe.com/api/global/delayed_quotes/options/{ticker}.json"
HEADERS = {
    "User-Agent": BROWSER_USER_AGENT,
    "Referer": "https://www.cboe.com/",
    "Origin": "https://www.cboe.com",
}
TIMEOUT_S = 15.0     # per socket operation; a gzip'd chain (<1 MB) arrives in well under a second

SESSION_OPEN = time(9, 30)
SESSION_CLOSE = time(16, 0)
CLOSED_AFTER = time(15, 59)      # last_trade_time at/after this => the session has closed
EARLY_CLOSE = time(13, 0)        # NYSE early-close days (stocks and equity options)
EARLY_CLOSED_AFTER = time(12, 59)


class _USEastern(tzinfo):
    """Fallback America/New_York rules (since 2007) if the tz database is missing:
    DST from the 2nd Sunday of March 02:00 to the 1st Sunday of November 02:00 local."""

    @staticmethod
    def _bounds(year: int) -> tuple[datetime, datetime]:
        mar1, nov1 = datetime(year, 3, 1, 2), datetime(year, 11, 1, 2)
        start = mar1 + timedelta(days=(6 - mar1.weekday()) % 7 + 7)
        end = nov1 + timedelta(days=(6 - nov1.weekday()) % 7)
        return start, end

    def dst(self, dt):
        if dt is None:
            return timedelta(0)
        start, end = self._bounds(dt.year)
        return timedelta(hours=1) if start <= dt.replace(tzinfo=None) < end else timedelta(0)

    def utcoffset(self, dt):
        return timedelta(hours=-5) + self.dst(dt)

    def tzname(self, dt):
        return "EDT" if self.dst(dt) else "EST"


def _load_et() -> tzinfo:
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo("America/New_York")
    except Exception:  # noqa: BLE001 - missing tzdata on exotic systems
        log.warning("zoneinfo America/New_York unavailable; using built-in US DST rules")
        return _USEastern()


ET = _load_et()


def et_to_utc(local: datetime) -> datetime:
    """Naive America/New_York wall time -> tz-aware UTC (aware inputs are just converted)."""
    if local.tzinfo is None:
        local = local.replace(tzinfo=ET)
    return local.astimezone(timezone.utc)


def _thanksgiving(year: int) -> date:
    nov1 = date(year, 11, 1)
    return nov1 + timedelta(days=(3 - nov1.weekday()) % 7 + 21)      # 4th Thursday


def is_early_close(d: date) -> bool:
    """NYSE 13:00 ET early close (rule-based, every year):

    * the Friday after Thanksgiving;
    * 24 December when it falls Monday-Thursday (a Friday 24 Dec is the observed
      Christmas holiday, a weekend one is no session);
    * 3 July when it falls Monday-Thursday (Independence Day on Tuesday-Friday;
      a Friday 3 Jul is the observed holiday).
    E.g. 2025-07-03, 2025-11-28, 2025-12-24, 2026-11-27, 2026-12-24, 2027-11-26,
    2028-07-03, 2028-11-24.
    """
    if d.month == 11:
        return d == _thanksgiving(d.year) + timedelta(days=1)
    if (d.month, d.day) in ((12, 24), (7, 3)):
        return d.weekday() <= 3
    return False


def session_close(d: date) -> time:
    """Regular-session close (ET wall time) of US stocks and equity options on ``d``."""
    return EARLY_CLOSE if is_early_close(d) else SESSION_CLOSE


def expiry_instant(d: date) -> datetime:
    """US listed option settlement instant: the session close on ``d`` (16:00
    America/New_York, 13:00 on early-close days), in UTC."""
    return et_to_utc(datetime.combine(d, session_close(d)))


def parse_occ(symbol: str) -> tuple[str, date, str, float]:
    """OCC symbol -> (root, expiry date, 'C'|'P', strike USD). Parsed from the right.

    'MU270319P01220000' -> ('MU', 2027-03-19, 'P', 1220.0);
    'B1MU261218C00740000' -> ('B1MU', ...); padded roots ('MU    2612...') are stripped.
    """
    s = (symbol or "").strip()
    if len(s) < 16:
        raise ValueError(f"not an OCC symbol: {symbol!r}")
    root, tail = s[:-15].strip(), s[-15:]
    ymd, cp, strike = tail[:6], tail[6].upper(), tail[7:]
    if not (ymd.isdigit() and strike.isdigit() and cp in ("C", "P") and root):
        raise ValueError(f"not an OCC symbol: {symbol!r}")
    d = date(2000 + int(ymd[:2]), int(ymd[2:4]), int(ymd[4:6]))
    k = int(strike) / 1000.0
    if k <= 0:
        raise ValueError(f"non-positive strike in {symbol!r}")
    return root, d, cp, k


def _parse_local(s) -> datetime | None:
    """CBOE local timestamp string -> naive ET datetime (aware input converted to ET)."""
    if not s or not isinstance(s, str):
        return None
    try:
        dt = datetime.fromisoformat(s.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(ET).replace(tzinfo=None)
    return dt


def _previous_session_date(before: date, options: list) -> date:
    """Most recent date < ``before`` on which any option traded; else the previous weekday."""
    best: date | None = None
    for r in options:
        lt = _parse_local(r.get("last_trade_time")) if isinstance(r, dict) else None
        if lt is not None and lt.date() < before and (best is None or lt.date() > best):
            best = lt.date()
    if best is not None:
        return best
    d = before - timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


def as_of_and_spot(data: dict) -> tuple[datetime, float | None, str]:
    """The instant the chain's quotes refer to, the underlying price at that instant, and the rule used.

    ``last_trade_time`` (ET local, ``ltt``):
    * time-of-day >= 15:59 -> session closed: ``spot = close``, ``as_of = date 16:00 ET``  ('close')
    * time-of-day <  09:30 -> pre-market: option quotes are the previous session's:
      ``spot = close``, ``as_of = previous session 16:00 ET``                              ('premarket')
    * otherwise             -> intraday: ``spot = current_price``, ``as_of = ltt``          ('intraday')
    On an NYSE early-close day (:func:`is_early_close`) the session ends at 13:00:
    the 'close' threshold is 12:59 and the close instant 13:00 ET, so the
    after-hours ``current_price`` is never taken for a frozen 13:00 chain.
    If the preferred price is missing the other one is used (rule gets a '+fallback' suffix).
    """
    close, cur = pos(data.get("close")), pos(data.get("current_price"))
    options = data.get("options") or []
    ltt = _parse_local(data.get("last_trade_time"))
    rule_suffix = ""
    if ltt is None:
        # No underlying timestamp: use the latest option trade as a proxy.
        stamps = [_parse_local(r.get("last_trade_time")) for r in options if isinstance(r, dict)]
        stamps = [s for s in stamps if s is not None]
        if not stamps:
            raise SourceError("cboe: no last_trade_time for the underlying or any option")
        ltt, rule_suffix = max(stamps), "+ltt_from_options"
    tod = ltt.time()
    closed_after = EARLY_CLOSED_AFTER if is_early_close(ltt.date()) else CLOSED_AFTER
    if tod >= closed_after:
        spot, alt, rule = close, cur, "close"
        as_of = expiry_instant(ltt.date())
    elif tod < SESSION_OPEN:
        spot, alt, rule = close, cur, "premarket"
        as_of = expiry_instant(_previous_session_date(ltt.date(), options))
    else:
        spot, alt, rule = cur, close, "intraday"
        as_of = et_to_utc(ltt)
    if spot is None and alt is not None:
        spot, rule = alt, rule + "+fallback"
    return as_of, spot, rule + rule_suffix


def default_roots(ticker: str) -> set[str]:
    return {ticker.upper()}


def parse_cboe(raw, ticker: str, *, roots: set[str] | None = None) -> OptionChain:
    """CBOE delayed-quotes JSON -> :class:`OptionChain` (USD per share, decimal vols, UTC).

    Keeps vanilla rows of ``roots`` (default ``{ticker}``) whose expiry is after
    ``as_of``; see :func:`as_of_and_spot` for ``as_of``/``spot``. A malformed
    row is skipped and counted, never fatal. ``meta`` carries
    ``iv30_venue`` (decimal), ``venue_close``, ``current_price``,
    ``last_trade_time_et``, ``as_of_rule``, ``dropped_roots`` and counters.
    """
    if not isinstance(raw, dict) or not isinstance(raw.get("data"), dict):
        raise ValueError("unexpected CBOE payload (want {'data': {...}})")
    d = raw["data"]
    ticker = ticker.upper()
    accept = {r.upper() for r in roots} if roots else default_roots(ticker)
    options = d.get("options") or []
    if not isinstance(options, list):
        raise ValueError("unexpected CBOE payload: data.options is not a list")

    as_of, spot, rule = as_of_and_spot(d)

    quotes: list[OptionQuote] = []
    skipped: Counter = Counter()
    dropped_roots: Counter = Counter()
    for r in options:
        if not isinstance(r, dict):
            skipped["bad_row"] += 1
            continue
        sym = r.get("option")
        try:
            root, exp_date, cp, strike = parse_occ(sym)
        except (ValueError, TypeError):
            skipped["bad_symbol"] += 1
            continue
        if root.upper() not in accept:
            dropped_roots[root] += 1
            continue
        expiry = expiry_instant(exp_date)
        if expiry <= as_of:
            skipped["expired"] += 1
            continue
        iv = pos(r.get("iv"))
        has_iv = iv is not None   # CBOE greeks are 0.0 placeholders when it has no IV
        quotes.append(OptionQuote(
            venue=VENUE,
            symbol=str(sym).strip(),
            underlying=ticker,
            expiry=expiry,
            strike=strike,
            cp=cp,
            bid=pos(r.get("bid")),
            ask=pos(r.get("ask")),
            mark=pos(r.get("theo")),
            venue_iv=iv,
            open_interest=num(r.get("open_interest")),
            volume=num(r.get("volume")),
            bid_size=num(r.get("bid_size")),
            ask_size=num(r.get("ask_size")),
            venue_delta=num(r.get("delta")) if has_iv else None,
            venue_gamma=num(r.get("gamma")) if has_iv else None,
            venue_vega=num(r.get("vega")) if has_iv else None,     # per 1 vol point
            venue_theta=num(r.get("theta")) if has_iv else None,   # per calendar day
        ))

    quotes.sort(key=lambda q: (q.expiry, q.strike, q.cp))
    iv30 = pos(d.get("iv30"))
    ltt = _parse_local(d.get("last_trade_time"))
    return OptionChain(
        venue=VENUE, underlying=ticker, as_of=as_of, spot=spot, quotes=quotes,
        settlement="equity", exercise="american", forwards={},
        meta={
            "iv30_venue": iv30 / 100.0 if iv30 is not None else None,
            "venue_close": pos(d.get("close")),
            "current_price": pos(d.get("current_price")),
            "prev_day_close": pos(d.get("prev_day_close")),
            "underlying_bid": pos(d.get("bid")),
            "underlying_ask": pos(d.get("ask")),
            "last_trade_time_et": ltt.isoformat() if ltt else None,
            "as_of_rule": rule,
            "cboe_timestamp": raw.get("timestamp"),
            "roots": sorted(accept),
            "dropped_roots": dict(dropped_roots),
            "n_raw": len(options),
            "n_quotes": len(quotes),
            "n_skipped": dict(skipped),
        },
    )


def fetch_chain(ticker: str, *, roots: set[str] | None = None) -> OptionChain:
    """Live delayed chain for ``ticker`` ('MU', 'GLD', ...). Raises on HTTP failure or an empty chain."""
    ticker = ticker.upper()
    url = URL_TEMPLATE.format(ticker=ticker)
    raw = get_json(url, headers=HEADERS, timeout=TIMEOUT_S)
    chain = parse_cboe(raw, ticker, roots=roots)
    if not chain.quotes:
        raise SourceError(f"cboe: no live {ticker} options in the feed")
    chain.meta["source_url"] = url
    return chain
