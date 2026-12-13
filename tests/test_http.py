"""volsurf.http: retry/backoff budget, per-host circuit breaker, gzip decoding.

Everything runs against fakes or a local 127.0.0.1 server; no public network.
"""

from __future__ import annotations

import gzip
import json
import socket
import threading
import time
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from volsurf import http as vh
from volsurf.http import HttpError


@pytest.fixture(autouse=True)
def _clean_breaker():
    vh.reset_host_state()
    yield
    vh.reset_host_state()


class _FakeResp:
    def __init__(self, body: bytes, encoding: str | None = None):
        self._body = body
        self.headers = {"Content-Encoding": encoding} if encoding else {}

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _install(monkeypatch, script):
    """Replace the opener: ``script`` is a list of exceptions / _FakeResp, consumed per call."""
    calls = []

    def fake_open(req, timeout=None):
        calls.append((req.full_url, timeout, dict(req.header_items())))
        item = script.pop(0) if script else script_default[0]
        if isinstance(item, BaseException):
            raise item
        return item

    script_default = [urllib.error.URLError("refused")]
    monkeypatch.setattr(vh._OPENER, "open", fake_open)
    return calls


def _no_sleep(monkeypatch):
    sleeps = []
    monkeypatch.setattr(vh.time, "sleep", lambda s: sleeps.append(s))
    return sleeps


# --------------------------------------------------------------------------- retries / backoff

def test_no_sleep_after_the_final_attempt(monkeypatch):
    sleeps = _no_sleep(monkeypatch)
    calls = _install(monkeypatch, [urllib.error.URLError("refused")] * 4)
    with pytest.raises(HttpError, match="after 4 attempts"):
        vh.get_json("https://a.example.org/x", retries=4, timeout=5.0)
    assert len(calls) == 4
    assert sleeps == [0.75, 1.5, 3.0]          # between attempts only: no 6 s sleep before raising


def test_retryable_status_then_success(monkeypatch):
    sleeps = _no_sleep(monkeypatch)
    err = urllib.error.HTTPError("https://a.example.org/x", 503, "busy", {}, None)
    calls = _install(monkeypatch, [err, _FakeResp(b'{"ok": 1}')])
    assert vh.get_json("https://a.example.org/x") == {"ok": 1}
    assert len(calls) == 2 and sleeps == [0.75]


def test_non_retryable_status_raises_at_once(monkeypatch):
    sleeps = _no_sleep(monkeypatch)
    err = urllib.error.HTTPError("https://a.example.org/x", 404, "nope", {}, None)
    calls = _install(monkeypatch, [err])
    with pytest.raises(HttpError, match="HTTP 404"):
        vh.get_json("https://a.example.org/x")
    assert len(calls) == 1 and sleeps == []


def test_deadline_caps_a_tarpitting_server():
    """A server that accepts the connection and never answers: the old client
    spent 4 x timeout + 11.25 s of sleeps on it; now the overall deadline holds."""
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(8)
    held = []
    stop = threading.Event()

    def accept():
        srv.settimeout(0.2)
        while not stop.is_set():
            try:
                held.append(srv.accept()[0])
            except OSError:
                continue

    th = threading.Thread(target=accept, daemon=True)
    th.start()
    url = f"http://127.0.0.1:{srv.getsockname()[1]}/x"
    try:
        t0 = time.monotonic()
        with pytest.raises(HttpError, match="gave up"):
            vh.get_json(url, timeout=0.4, retries=4, deadline=1.5)
        elapsed = time.monotonic() - t0
        assert elapsed < 2.0, elapsed
        # the first give-up does not open the breaker; the second one does
        with pytest.raises(HttpError, match="gave up"):
            vh.get_json(url, timeout=0.4, retries=4, deadline=1.5)
        t1 = time.monotonic()
        with pytest.raises(HttpError, match="skipped"):
            vh.get_json(url + "?other=1", timeout=0.4, retries=4, deadline=1.5)
        assert time.monotonic() - t1 < 0.1          # fails fast, no network wait
    finally:
        stop.set()
        th.join(1.0)
        for c in held:
            c.close()
        srv.close()


def test_attempt_timeout_is_clipped_to_the_deadline(monkeypatch):
    """Simulated clock: each attempt burns its whole socket timeout (a tarpit).
    With timeout 25 s the default budget is 62.5 s: two full attempts, a third
    clipped to what is left, then give up — 62.5 s instead of 111.25 s."""
    clock = [100.0]
    timeouts, sleeps = [], []
    monkeypatch.setattr(vh.time, "monotonic", lambda: clock[0])

    def fake_sleep(s):
        sleeps.append(s)
        clock[0] += s

    def slow_open(req, timeout=None):
        timeouts.append(timeout)
        clock[0] += timeout
        raise TimeoutError("timed out")

    monkeypatch.setattr(vh.time, "sleep", fake_sleep)
    monkeypatch.setattr(vh._OPENER, "open", slow_open)
    with pytest.raises(HttpError, match="after 3 attempts"):
        vh.get_json("https://a.example.org/x", timeout=25.0, retries=4)
    assert timeouts[:2] == [25.0, 25.0] and timeouts[2] < 25.0
    assert clock[0] - 100.0 <= vh.DEADLINE_FACTOR * 25.0 + 1e-9     # never past the overall budget
    assert sleeps == [0.75, 1.5]


# --------------------------------------------------------------------------- circuit breaker

def test_breaker_opens_per_host_and_resets_on_success(monkeypatch):
    _no_sleep(monkeypatch)
    calls = _install(monkeypatch, [urllib.error.URLError("down")] * 8)
    for _ in range(vh.HOST_FAIL_LIMIT):
        with pytest.raises(HttpError, match="gave up"):
            vh.get_json("https://cdn.example.org/A.json", retries=2)
    n = len(calls)
    with pytest.raises(HttpError, match="skipped"):
        vh.get_json("https://cdn.example.org/B.json", retries=2)
    assert len(calls) == n                      # no request was made
    # another host is unaffected
    calls2 = _install(monkeypatch, [_FakeResp(b"[1]")])
    assert vh.get_json("https://api.example.org/x") == [1]
    assert len(calls2) == 1


def test_breaker_half_opens_after_cooldown(monkeypatch):
    _no_sleep(monkeypatch)
    clock = [1000.0]
    monkeypatch.setattr(vh.time, "monotonic", lambda: clock[0])
    _install(monkeypatch, [urllib.error.URLError("down")] * 4)
    for _ in range(vh.HOST_FAIL_LIMIT):
        with pytest.raises(HttpError):
            vh.get_json("https://cdn.example.org/A.json", retries=1)
    with pytest.raises(HttpError, match="skipped"):
        vh.get_json("https://cdn.example.org/A.json", retries=1)
    clock[0] += vh.HOST_COOLDOWN_S + 1.0
    calls = _install(monkeypatch, [_FakeResp(b'{"v": 2}')])
    assert vh.get_json("https://cdn.example.org/A.json", retries=1) == {"v": 2}
    assert len(calls) == 1
    # the success closed the breaker completely
    _install(monkeypatch, [urllib.error.URLError("down")])
    with pytest.raises(HttpError, match="gave up"):
        vh.get_json("https://cdn.example.org/A.json", retries=1)


def test_a_definite_http_error_does_not_trip_the_breaker(monkeypatch):
    _no_sleep(monkeypatch)
    e404 = urllib.error.HTTPError("u", 404, "nope", {}, None)
    _install(monkeypatch, [e404] * 5)
    for _ in range(5):
        with pytest.raises(HttpError, match="HTTP 404"):
            vh.get_json("https://cdn.example.org/missing.json")


# --------------------------------------------------------------------------- content encoding

def test_gzip_is_requested_and_decoded(monkeypatch):
    payload = {"data": {"options": [{"option": "MU270319P01220000"}] * 50}}
    calls = _install(monkeypatch, [_FakeResp(gzip.compress(json.dumps(payload).encode()), "gzip")])
    assert vh.get_json("https://cdn.example.org/MU.json") == payload
    sent = {k.lower(): v for k, v in calls[0][2].items()}
    assert sent["accept-encoding"] == "gzip"
    calls = _install(monkeypatch, [_FakeResp(json.dumps(payload).encode())])   # identity still fine
    assert vh.post_json("https://api.example.org/info", {"type": "x"}) == payload
    sent = {k.lower(): v for k, v in calls[0][2].items()}
    assert sent["accept-encoding"] == "gzip" and sent["content-type"] == "application/json"


def test_caller_headers_override_and_deflate_variants(monkeypatch):
    import zlib
    body = b'{"a": [1, 2, 3]}'
    raw_deflate = zlib.compressobj(wbits=-15)
    raw_deflate = raw_deflate.compress(body) + raw_deflate.flush()
    _install(monkeypatch, [_FakeResp(zlib.compress(body), "deflate"), _FakeResp(raw_deflate, "deflate")])
    assert vh.get_json("https://x.example.org/1") == {"a": [1, 2, 3]}
    assert vh.get_json("https://x.example.org/2") == {"a": [1, 2, 3]}
    calls = _install(monkeypatch, [_FakeResp(body)])
    vh.get_json("https://x.example.org/3", headers={"Accept-Encoding": "identity"})
    assert {k.lower(): v for k, v in calls[0][2].items()}["accept-encoding"] == "identity"


def test_corrupt_truncated_or_oversized_bodies_raise_httperror(monkeypatch):
    good = gzip.compress(b'{"k": "' + b"x" * 5000 + b'"}')
    _install(monkeypatch, [_FakeResp(good[: len(good) // 2], "gzip")])
    with pytest.raises(HttpError, match="corrupt gzip"):
        vh.get_json("https://x.example.org/t")
    _install(monkeypatch, [_FakeResp(b"not gzip at all", "gzip")])
    with pytest.raises(HttpError, match="corrupt gzip"):
        vh.get_json("https://x.example.org/c")
    _install(monkeypatch, [_FakeResp(b"{}", "br")])
    with pytest.raises(HttpError, match="unsupported Content-Encoding"):
        vh.get_json("https://x.example.org/b")
    monkeypatch.setattr(vh, "MAX_BODY_BYTES", 1000)
    _install(monkeypatch, [_FakeResp(good, "gzip")])
    with pytest.raises(HttpError, match="more than 1000 bytes"):
        vh.get_json("https://x.example.org/big")


def test_gzip_end_to_end_with_a_local_server():
    """Real urllib round trip: the server compresses only when asked to."""
    body = json.dumps({"rows": list(range(2000))}).encode()
    seen = []

    class H(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            ae = self.headers.get("Accept-Encoding", "")
            seen.append(ae)
            out, enc = (gzip.compress(body), "gzip") if "gzip" in ae else (body, None)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            if enc:
                self.send_header("Content-Encoding", enc)
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        url = f"http://127.0.0.1:{srv.server_address[1]}/data.json"
        assert vh.get_json(url, timeout=5.0) == {"rows": list(range(2000))}
        assert seen == ["gzip"]
    finally:
        srv.shutdown()
        srv.server_close()
