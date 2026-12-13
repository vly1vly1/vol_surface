"""Gate a data build before it is deployed (used by .github/workflows/refresh.yml).

    python scripts/check_build.py [docs/data]

Exit 0 when the folder is publishable, 1 otherwise. Publishable means:

* manifest.json parses and lists assets;
* at least ONE asset has status "ok" (a build where every live fetch failed
  must not be deployed silently; one or more failed assets are fine, the site
  shows them as stale/error);
* every "ok"/"stale" asset has a parseable <ID>.json with expiries;
* it is not synthetic data (build.version must not contain "mock");
* history.json, if present, is a JSON object of lists (so the next run can
  seed from the deployed copy; build.py refuses to overwrite an unreadable one);
* privacy: no file in the folder matches a key-material or personal-data
  pattern (private-key headers, token prefixes, JWTs, long hex / base58
  strings, seed phrases, e-mail addresses, home-directory and scratch paths,
  IPv4 addresses, GitHub / Telegram handles). Exception text reaches the JSON via manifest
  ``message`` / ``STALE:`` warnings, so this is the last gate before the
  generated data go public. Hits are reported as file:line only, never echoed.

Prints a one-line-per-asset summary. Reads only the given folder: no network,
no environment, no keys.
"""

from __future__ import annotations

import json
import pathlib
import re
import sys

# The same generic patterns as tests/test_no_secrets.py (KEY + PERSONAL; a test keeps the
# two lists identical), built from fragments so this file never matches itself. Never put a
# real personal value here.
PRIVACY_PATTERNS = [
    # --- key material ---
    re.compile(r"-----BEGIN [A-Z0-9 ]*" + "PRIVATE KEY( BLOCK)?-----"),
    re.compile(r"\b(sk|pk|rk)" + r"[-_](live_|test_|ant-)?[A-Za-z0-9_\-]{20,}"),
    re.compile(r"\bgh[pousr]" + r"_[A-Za-z0-9]{30,}|\bgithub_" + r"pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"\bxox[abprs]" + r"-[A-Za-z0-9\-]{10,}|hooks\.slack" + r"\.com/"),
    re.compile(r"\b(AKIA|ASIA)" + r"[0-9A-Z]{16}\b|\bAIza" + r"[0-9A-Za-z_\-]{35}\b"),
    re.compile(r"\beyJ" + r"[A-Za-z0-9_\-]{8,}\.eyJ[A-Za-z0-9_\-]{8,}\."),
    re.compile(r"\b\d{8,10}:AA" + r"[A-Za-z0-9_\-]{30,}\b"),
    re.compile(r"\b0x" + r"[0-9a-fA-F]{40,}\b|(?<![0-9A-Za-z])[0-9a-fA-F]{40,}(?![0-9A-Za-z])"),
    re.compile(r"(?<![1-9A-HJ-NP-Za-km-z])[1-9A-HJ-NP-Za-km-z]{64,}(?![1-9A-HJ-NP-Za-km-z])"),
    re.compile(r"(?i)\b(mnemonic|seed[ _]phrase|private[_ ]?key|secret[_ ]?key|api[_ ]?key|password|passwd)\b"
               r"\s*['\"]?\s*[:=]"),
    re.compile(r"""(['"])(?:[a-z]{3,8} ){11,23}[a-z]{3,8}\1|^\s*(?:[a-z]{3,8} ){11,23}[a-z]{3,8}\s*$"""),
    # --- personal data: e-mail, local paths, IPv4, account handles ---
    re.compile(r"\b[A-Za-z0-9._%+\-]+" + "@" + r"(?!(?:example\.(?:com|org)|anthropic\.com)\b)"
               r"[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b"),
    re.compile("/" + "home" + r"/[A-Za-z0-9_.\-]+|/" + "Users" + r"/[A-Za-z0-9_.\-]+"
               r"|(?i:\b[A-Z]:[\\/]+" + "Users" + r"[\\/])|(?<![\w.])/ro" + "ot/|/tmp/" + "claude-|/scratch" + "pad/"),
    re.compile(r"\b(?!127\.)(?!0\.0\.0\.0\b)(?:25[0-5]|2[0-4]\d|1?\d?\d)(?:\.(?:25[0-5]|2[0-4]\d|1?\d?\d)){3}\b"),
    re.compile(r"(?<![\w.\-])github" + r"\.com/(?!(?:actions|features|orgs|apps|marketplace|settings|login)\b)"
               r"[A-Za-z0-9\-]+|\b[a-z0-9\-]+\.github" + r"\.io\b|githubusercontent\.com/[A-Za-z0-9\-]+"
               r"|\bt\.me/"),
]
MAX_SCAN_BYTES = 64 * 1024 * 1024


def privacy_hits(paths) -> list[str]:
    """file:line [pattern prefix] for every privacy-pattern match in ``paths`` (files or
    folders, scanned recursively). Undecodable bytes are ignored; matches are never echoed."""
    files: list[pathlib.Path] = []
    for p in paths:
        p = pathlib.Path(p)
        files.extend(sorted(q for q in p.rglob("*") if q.is_file()) if p.is_dir() else [p] if p.is_file() else [])
    hits = []
    for f in files:
        try:
            if f.stat().st_size > MAX_SCAN_BYTES:
                hits.append(f"{f.name}: too large to scan")
                continue
            text = f.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for i, line in enumerate(text.splitlines(), 1):
            for pat in PRIVACY_PATTERNS:
                if pat.search(line):
                    hits.append(f"{f.name}:{i} [{pat.pattern[:24]}...]")
    return hits


def _printable(text) -> str:
    """A manifest message for the (public) CI log: withheld if it matches a privacy pattern."""
    t = str(text)
    if any(p.search(t) for p in PRIVACY_PATTERNS):
        return "<message withheld: matches a privacy pattern>"
    return t[:200]


def check(data_dir: pathlib.Path) -> tuple[bool, list[str]]:
    """Return (publishable, report lines)."""
    lines: list[str] = []
    man_path = data_dir / "manifest.json"
    try:
        manifest = json.loads(man_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return False, [f"FAIL manifest.json unreadable: {type(exc).__name__}"]
    assets = manifest.get("assets") if isinstance(manifest, dict) else None
    if not isinstance(assets, list) or not assets:
        return False, ["FAIL manifest.json lists no assets"]
    version = str((manifest.get("build") or {}).get("version", ""))
    ok = True
    if "mock" in version.lower():
        ok = False
        lines.append(f"FAIL build.version {version!r} is synthetic mock data, refusing to publish it")
    n_ok = 0
    for row in assets:
        aid = str(row.get("id", "?"))
        status = row.get("status")
        note = ""
        if status in ("ok", "stale"):
            try:
                asset = json.loads((data_dir / f"{aid}.json").read_text(encoding="utf-8"))
                n_exp = len(asset.get("expiries") or [])
                if asset.get("id") != aid or not n_exp:
                    ok = False
                    note = "  <- FAIL: file has no expiries or the wrong id"
                else:
                    note = f"  {n_exp} expiries"
            except (OSError, ValueError) as exc:
                ok = False
                note = f"  <- FAIL: {aid}.json unreadable ({type(exc).__name__})"
            if status == "ok":
                n_ok += 1
        else:
            note = f"  {_printable(row.get('message') or 'no data')}"
        lines.append(f"{aid:<7} {status!s:<6}{note}")
    if n_ok == 0:
        ok = False
        lines.append("FAIL no asset is 'ok' this build (every live fetch failed)")
    lines.append(f"{n_ok}/{len(assets)} ok, build {version or '?'}, generated {manifest.get('generated_at')}")
    hist = data_dir / "history.json"
    if hist.is_file():
        try:
            h = json.loads(hist.read_text(encoding="utf-8"))
            if not (isinstance(h, dict) and all(isinstance(v, list) for v in h.values())):
                ok = False
                lines.append("FAIL history.json is not an object of per-asset lists")
        except (OSError, ValueError):
            ok = False
            lines.append("FAIL history.json does not parse")
    hits = privacy_hits([data_dir])
    if hits:
        ok = False
        lines.append(f"FAIL privacy: {len(hits)} key-material / personal-data pattern match(es) in the data folder")
        lines.extend(f"  {h}" for h in hits[:20])
    return ok, lines


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    data_dir = pathlib.Path(args[0] if args else "docs/data")
    publishable, lines = check(data_dir)
    print("\n".join(lines))
    print("publishable" if publishable else "NOT publishable")
    return 0 if publishable else 1


if __name__ == "__main__":
    sys.exit(main())
