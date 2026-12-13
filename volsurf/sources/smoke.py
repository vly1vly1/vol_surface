"""Live smoke test of every source for every asset in ``config.UNIVERSE``.

    .venv/bin/python -m volsurf.sources.smoke [--only BTC MU ...] [--asof-ratio]

One line per asset: HL mid, venue spot, #quotes, #two-sided, #expiries,
venue as_of, and ratio = HL mid / venue spot (for ETF proxies this is the
strike-mapping multiple; for CBOE single stocks over a weekend it includes the
off-hours move — the build uses the HL price *at* the venue as_of instead,
see ``--asof-ratio``). Cross-check chains (``spec.cross_checks``) get an
indented line. A failing source prints ``ErrorClass: message`` (messages carry
the URL path only — never headers) and the run continues. Exit status 1 if
anything failed.
"""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import timezone

from ..config import UNIVERSE
from . import fetch_chain_for, fetch_cross_check
from . import hyperliquid as hl


def _fmt(x, nd: int = 6) -> str:
    if x is None:
        return "-"
    if isinstance(x, float):
        return f"{x:.{nd}g}"
    return str(x)


def _iso(dt) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if dt else "-"


def _chain_stats(chain) -> tuple[int, int, int]:
    n = len(chain.quotes)
    two = sum(1 for q in chain.quotes if q.bid is not None and q.ask is not None)
    nexp = len({q.expiry for q in chain.quotes})
    return n, two, nexp


def _err(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"


HEADER = (f"{'asset':<7} {'hl_symbol':<11} {'HL mid':>10} {'venue':<8} {'sym':<5} {'venue spot':>10} "
          f"{'n':>5} {'2-sided':>7} {'exp':>4} {'as_of (UTC)':<21} {'HL/spot':>8}  notes")


def run(only: list[str] | None = None, asof_ratio: bool = False, out=sys.stdout) -> int:
    perps: dict[str, dict | Exception] = {}
    failures = 0
    print(HEADER, file=out)
    print("-" * len(HEADER), file=out)
    for spec in UNIVERSE:
        if only and spec.id not in only:
            continue
        notes: list[str] = []
        # --- Hyperliquid perp (one metaAndAssetCtxs call per dex, cached) ---
        if spec.hl_dex not in perps:
            try:
                perps[spec.hl_dex] = hl.fetch_perps(spec.hl_dex)
            except Exception as exc:  # noqa: BLE001 - smoke test: report and continue
                perps[spec.hl_dex] = exc
        snap = None
        got = perps[spec.hl_dex]
        if isinstance(got, Exception):
            notes.append(f"HL {_err(got)}")
        elif spec.hl_symbol not in got:
            notes.append(f"HL: {spec.hl_symbol} not listed on dex {spec.hl_dex or 'main'!r}")
        else:
            snap = got[spec.hl_symbol]
        hl_mid = snap.mid if snap is not None and snap.mid is not None else (snap.mark if snap else None)
        if snap is not None and snap.mid is None:
            notes.append("HL mid missing, using mark")

        # --- options chain ---
        chain = None
        try:
            chain = fetch_chain_for(spec)
        except Exception as exc:  # noqa: BLE001
            notes.append(f"{spec.venue} {_err(exc)}")
        if chain is not None:
            n, two, nexp = _chain_stats(chain)
            spot = chain.spot
            ratio = (hl_mid / spot) if (hl_mid and spot) else None
            if chain.venue == "cboe":
                notes.append(f"rule={chain.meta.get('as_of_rule')}")
                if chain.meta.get("dropped_roots"):
                    notes.append(f"dropped roots {chain.meta['dropped_roots']}")
            if asof_ratio and spot:
                px, used = hl.price_at(spec.hl_symbol, chain.as_of)
                notes.append(f"HL@as_of={_fmt(px)} ({used}) ratio@as_of={_fmt(px / spot if px else None)}")
            print(f"{spec.id:<7} {spec.hl_symbol:<11} {_fmt(hl_mid):>10} {spec.venue:<8} {spec.venue_symbol:<5} "
                  f"{_fmt(spot):>10} {n:>5} {two:>7} {nexp:>4} {_iso(chain.as_of):<21} {_fmt(ratio, 5):>8}  "
                  f"{'; '.join(notes)}", file=out)
        else:
            print(f"{spec.id:<7} {spec.hl_symbol:<11} {_fmt(hl_mid):>10} {spec.venue:<8} {spec.venue_symbol:<5} "
                  f"{'-':>10} {'-':>5} {'-':>7} {'-':>4} {'-':<21} {'-':>8}  {'; '.join(notes)}", file=out)
        if chain is None or snap is None:
            failures += 1

        # --- cross checks ---
        for venue, sym in spec.cross_checks:
            try:
                x = fetch_cross_check(venue, sym)
                n, two, nexp = _chain_stats(x)
                ratio = (hl_mid / x.spot) if (hl_mid and x.spot) else None
                print(f"  + cross {venue}:{sym:<6} {'':>16} spot {_fmt(x.spot):>10} {n:>5} {two:>7} {nexp:>4} "
                      f"{_iso(x.as_of):<21} {_fmt(ratio, 5):>8}", file=out)
            except Exception as exc:  # noqa: BLE001
                failures += 1
                print(f"  + cross {venue}:{sym}  ERROR {_err(exc)}", file=out)
    return 1 if failures else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m volsurf.sources.smoke", description=__doc__.split("\n\n")[0])
    ap.add_argument("--only", nargs="*", metavar="ID", help="asset ids to check (default: all)")
    ap.add_argument("--asof-ratio", action="store_true",
                    help="also fetch the HL candle price at the venue as_of and print that ratio")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.ERROR, format="%(levelname)s %(name)s: %(message)s")
    return run(only=args.only, asof_ratio=args.asof_ratio)


if __name__ == "__main__":
    sys.exit(main())
