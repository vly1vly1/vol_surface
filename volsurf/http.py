"""Minimal stdlib HTTP client for public, unauthenticated market-data endpoints.

Deliberately tiny: GET/POST JSON with retries and backoff. No sessions, no
cookies, no auth headers, no environment lookups (proxies included — urllib's
default opener would consult *_proxy environment variables, so we build an
opener with an explicit empty ProxyHandler to keep the "no env reads" rule
literal).

Failure budget (a stalled venue must not eat the CI job):

* ``retries`` is the number of ATTEMPTS. Backoff sleeps (0.75 s, 1.5 s, 3 s,
  ... capped at 10 s) happen only BETWEEN attempts, never after the last one.
* Every request has an overall ``deadline`` (default ``DEADLINE_FACTOR`` x
  ``timeout``): no attempt or sleep starts that would run past it, and each
  attempt's socket timeout is clipped to the time left.
* Per-host circuit breaker: after ``HOST_FAIL_LIMIT`` consecutive requests to
  one host gave up on connection errors / timeouts / retryable statuses, further
  requests to that host fail at once (``HttpError``) for ``HOST_COOLDOWN_S``.
  A success, or any definite HTTP answer such as a 404, resets the count. So a
  tarpitting CDN costs about two deadlines per build instead of one per symbol.

Responses are requested with ``Accept-Encoding: gzip`` (the CBOE chains shrink
about 7x) and decoded here, with a cap on the decoded size.
"""

from __future__ import annotations

import http.client
import json
import logging
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib

from .config import HTTP_TIMEOUT_S, USER_AGENT

log = logging.getLogger("volsurf.http")

# Explicit empty proxy map => urllib never reads proxy settings from the environment.
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

RETRY_STATUS = {429, 500, 502, 503, 504, 521, 522, 524}
DEADLINE_FACTOR = 2.5            # default overall budget per request = this x the socket timeout
MIN_ATTEMPT_S = 1.0              # do not start an attempt with less time than this left
HOST_FAIL_LIMIT = 2              # consecutive give-ups before a host is skipped ...
HOST_COOLDOWN_S = 600.0          # ... for this long (seconds)
MAX_BODY_BYTES = 256 * 1024 * 1024   # decoded-size cap (the largest real payload is ~6 MB)


class HttpError(RuntimeError):
    pass


# host -> [consecutive give-ups, monotonic time of the last one]
_HOST_FAILS: dict[str, list] = {}
_LOCK = threading.Lock()


def reset_host_state() -> None:
    """Forget every host's failure count (tests; a long-lived process starting a new build)."""
    with _LOCK:
        _HOST_FAILS.clear()


def _host(url: str) -> str:
    try:
        return (urllib.parse.urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""


def _check_breaker(host: str, short: str) -> None:
    with _LOCK:
        st = _HOST_FAILS.get(host)
        if not st or st[0] < HOST_FAIL_LIMIT:
            return
        left = HOST_COOLDOWN_S - (time.monotonic() - st[1])
        if left <= 0:
            return                          # cooled down: let one request through (half-open)
        n = st[0]
    raise HttpError(f"skipped {short}: {host} failed {n} requests in a row "
                    f"(retrying the host in {left:.0f} s)")


def _record(host: str, ok: bool) -> None:
    with _LOCK:
        if ok:
            _HOST_FAILS.pop(host, None)
        else:
            st = _HOST_FAILS.setdefault(host, [0, 0.0])
            st[0] += 1
            st[1] = time.monotonic()


def _decode(raw: bytes, encoding: str | None, short: str) -> bytes:
    """Undo a gzip/deflate Content-Encoding (bounded); identity passes through."""
    enc = (encoding or "identity").strip().lower()
    if enc in ("", "identity"):
        return raw
    if enc in ("gzip", "x-gzip"):
        wbits_options = (16 + zlib.MAX_WBITS,)
    elif enc == "deflate":                  # zlib-wrapped per the RFC; some servers send raw deflate
        wbits_options = (zlib.MAX_WBITS, -zlib.MAX_WBITS)
    else:
        raise HttpError(f"unsupported Content-Encoding {enc!r} from {short}")
    last: Exception | None = None
    for wbits in wbits_options:
        try:
            d = zlib.decompressobj(wbits)
            out = d.decompress(raw, MAX_BODY_BYTES + 1)
            if len(out) > MAX_BODY_BYTES or d.unconsumed_tail:
                raise HttpError(f"response from {short} decodes to more than {MAX_BODY_BYTES} bytes")
            out += d.flush()
            if not d.eof:
                raise zlib.error("truncated stream")
            return out
        except zlib.error as exc:
            last = exc
    raise HttpError(f"corrupt {enc} body from {short}: {last}")


def _request(url: str, data: bytes | None, headers: dict, timeout: float, retries: int,
             deadline: float | None = None) -> bytes:
    """Raw response body (Content-Encoding already decoded). ``retries`` = attempts;
    ``deadline`` = overall seconds for all attempts and sleeps (default
    DEADLINE_FACTOR x timeout). Raises HttpError."""
    short = url.split("?")[0]
    host = _host(url)
    _check_breaker(host, short)
    budget = float(deadline) if deadline is not None else DEADLINE_FACTOR * float(timeout)
    t_end = time.monotonic() + budget
    attempts = max(1, int(retries))
    last: Exception | None = None
    tried = 0
    for attempt in range(attempts):
        left = t_end - time.monotonic()
        if attempt > 0 and left < MIN_ATTEMPT_S:
            break
        tried += 1
        req = urllib.request.Request(url, data=data, headers=headers,
                                     method="POST" if data is not None else "GET")
        try:
            with _OPENER.open(req, timeout=max(0.1, min(float(timeout), left))) as resp:
                raw = resp.read()
                encoding = resp.headers.get("Content-Encoding")
            _record(host, True)
            return _decode(raw, encoding, short)
        except urllib.error.HTTPError as exc:
            if exc.code not in RETRY_STATUS:
                _record(host, True)         # the host answered definitively: it is up
                raise HttpError(f"HTTP {exc.code} for {short}") from exc
            last = exc
            log.warning("HTTP %s from %s (attempt %d)", exc.code, short, attempt + 1)
        except (OSError, http.client.HTTPException) as exc:   # URLError, timeouts, resets, TLS
            last = exc
            log.warning("%s from %s (attempt %d)", type(exc).__name__, short, attempt + 1)
        if attempt == attempts - 1:
            break                           # no sleep after the final attempt
        pause = min(10.0, 0.75 * 2 ** attempt)
        if time.monotonic() + pause + MIN_ATTEMPT_S > t_end:
            break                           # the next attempt would not fit in the deadline
        time.sleep(pause)
    _record(host, False)
    raise HttpError(f"gave up on {short} after {tried} attempt{'s' if tried != 1 else ''}: {last}")


def _call(url: str, data: bytes | None, h: dict, timeout: float, retries: int,
          deadline: float | None) -> bytes:
    # Pass ``deadline`` only when given, so a 5-argument stand-in for _request still works.
    if deadline is None:
        return _request(url, data, h, timeout, retries)
    return _request(url, data, h, timeout, retries, deadline=deadline)


def _parse(raw: bytes, url: str) -> object:
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HttpError(f"non-JSON response from {url.split('?')[0]}") from exc


def get_json(url: str, *, headers: dict | None = None, timeout: float = HTTP_TIMEOUT_S,
             retries: int = 4, deadline: float | None = None) -> object:
    h = {"User-Agent": USER_AGENT, "Accept": "application/json", "Accept-Encoding": "gzip"}
    if headers:
        h.update(headers)
    return _parse(_call(url, None, h, timeout, retries, deadline), url)


def post_json(url: str, body: dict, *, headers: dict | None = None, timeout: float = HTTP_TIMEOUT_S,
              retries: int = 4, deadline: float | None = None) -> object:
    h = {"User-Agent": USER_AGENT, "Accept": "application/json", "Content-Type": "application/json",
         "Accept-Encoding": "gzip"}
    if headers:
        h.update(headers)
    return _parse(_call(url, json.dumps(body).encode("utf-8"), h, timeout, retries, deadline), url)
