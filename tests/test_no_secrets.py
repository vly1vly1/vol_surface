"""Guard rails for DESIGN.md §1: no env reads, no key material, no personal data.

What is scanned: every file git would commit — ``git ls-files -co
--exclude-standard`` (tracked plus untracked-but-not-ignored; falls back to a
directory walk without git) — whatever its extension, as long as it decodes as
UTF-8. That includes ``tests/fixtures/`` and this file itself (for the env
rules). Generated data (``docs/data``, gitignored) is checked at deploy time by
``scripts/check_build.py`` with the same KEY + PERSONAL patterns (a test keeps
the two lists identical).

Three layers:
* ENV_PATTERNS: line regexes for every way we know of to read the process
  environment from Python, Node/Deno/Vite or a workflow/shell script, including
  the indirect ones (from-imports, getattr, the os module dict, path expansion,
  proxy lookup, the default urllib opener, HTTP libraries that trust it,
  ``.env`` files, ``$VAR`` / ``secrets.`` in workflows).
* An AST pass over every Python file, which a regex cannot be fooled around
  (aliases, getattr on the os module, star-imported names).
* .gitignore checks: this guard and the sources must never be ignored (a
  ``*secret*`` pattern once hid this very file from the public repo), and local
  tool state / temp files must be.

Patterns are GENERIC on purpose (never a real personal value), and every
env-access name is assembled from fragments so that no repo file, this one
included, spells one out.
"""

from __future__ import annotations

import ast
import pathlib
import re
import shutil
import subprocess

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
THIS = pathlib.Path(__file__).resolve()
SKIP_DIRS = {".venv", "venv", ".git", "__pycache__", ".pytest_cache", "node_modules", ".cache", ".claude"}
MAX_BYTES = 8 * 1024 * 1024

# ---------------------------------------------------------------- name fragments
_E = "env" + "iron"                 # the os module's mapping (and its bytes twin + "b")
_G = "get" + "env"
_PUT, _UNSET = "put" + "env", "unset" + "env"
_D = "dot" + "env"
_X = "expand"
_LOOKUPS = [_X + "vars", _X + "user", "get" + "proxies", "proxy_bypass_" + _E + "ment", "get" + "user",
            "get" + "login", "get" + "hostname", "get" + "tempdir"]
_NET_LIBS = ["requests", "httpx", "urllib3", "aiohttp", "get" + "pass"]
_OPENERS = ["url" + "open", "install_" + "opener"]


# ------------------------------------------------------------------------ files
def _git(*args, cwd=ROOT, **kw):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, timeout=60, **kw)


def _walk() -> list[pathlib.Path]:
    out = []
    for p in ROOT.rglob("*"):
        rel = p.relative_to(ROOT)
        if p.is_file() and not any(part in SKIP_DIRS for part in rel.parts) \
                and not rel.as_posix().startswith("docs/data/"):
            out.append(p)
    return out


def _repo_files() -> list[pathlib.Path]:
    """Files git would commit (tracked + untracked, minus ignored); a walk without git."""
    try:
        res = _git("ls-files", "-co", "--exclude-standard", "-z")
        if res.returncode == 0:
            rels = [r for r in res.stdout.decode("utf-8", "replace").split("\0") if r]
            files = [ROOT / r for r in rels if not any(part in SKIP_DIRS for part in pathlib.PurePosixPath(r).parts)]
            return sorted(p for p in files if p.is_file())
    except (OSError, subprocess.SubprocessError):
        pass
    return sorted(_walk())


def _texts() -> list[tuple[pathlib.Path, str]]:
    out = []
    for p in _repo_files():
        try:
            if p.stat().st_size > MAX_BYTES:
                out.append((p, ""))          # reported by test_every_file_is_scannable
                continue
            out.append((p, p.read_bytes().decode("utf-8")))
        except UnicodeDecodeError:
            continue                          # binary (images etc.): nothing to grep
        except OSError:
            continue
    return out


# --------------------------------------------------------------------- patterns
ENV_PATTERNS = [
    # os / posix / nt module attributes: the mapping, its bytes twin, the getter and the setters
    re.compile(r"\b(os|posix|nt)\s*\.\s*(" + _E + r"b?|" + _G + r"b?|" + _PUT + "|" + _UNSET + r")\b"),
    re.compile(r"\bfrom\s+(os|posix|nt)\s+import\b[^\n]*\b(" + _E + r"b?|" + _G + r"b?|" + _PUT + "|"
               + _UNSET + r")\b"),
    re.compile(r"\b" + _G + r"b?\s*\("),                      # a from-imported or aliased getter called
    re.compile(r"\b" + _E + r"b?\s*[\[.]"),                   # the mapping indexed / .get / .copy ...
    re.compile(r"getattr\(\s*(os|posix|nt)\b|(vars\(\s*os\s*\)|os\s*\.\s*__dict__)\s*\["),
    # lookups that read HOME / USER / TMPDIR / *_proxy behind the scenes
    re.compile(r"\b(" + "|".join(_LOOKUPS) + r")\b|Path\s*\.\s*home\s*\(|platform\s*\.\s*(node|uname)\s*\("),
    # the default urllib opener and HTTP libraries read *_proxy (trust_env); volsurf/http.py builds
    # its own opener with an empty proxy map
    re.compile(r"\b(" + "|".join(_OPENERS) + r")\s*\(|\b(import|from)\s+(" + "|".join(_NET_LIBS) + r")\b"),
    re.compile(r"\b" + _D + r"\b"),                           # .env loader libraries
    # Node / Deno / Vite
    re.compile(r"\bprocess\s*(\.|\[\s*['\"])\s*" + "env" + r"\b|\{\s*" + "env" + r"\s*\}\s*=\s*process\b"
               r"|(require\(\s*|from\s+)['\"](node:)?process['\"]|\bDeno\s*\.\s*" + "env" + r"\b"
               r"|import\.meta\.\s*" + "env" + r"\b"),
    re.compile(r"""['"/][^'"\s]*\.""" + "env" + r"""(\.\w+)?['"]"""),   # a .env / .env.local path literal
]
#: only for workflow / shell files: $VAR / ${VAR} expansion, printenv, secrets./env. contexts, env: blocks
SHELL_ENV_PATTERNS = [
    re.compile(r"\bprint" + "env" + r"\b|\$\{?[A-Z_][A-Z0-9_]*\}?|\$\{\{\s*(secrets|" + "env" + r")\."
               r"|^\s*" + "env" + r"\s*:"),
]
SHELL_SUFFIXES = {".yml", ".yaml", ".sh", ".bash"}

KEY_PATTERNS = [
    re.compile(r"-----BEGIN [A-Z0-9 ]*" + "PRIVATE KEY( BLOCK)?-----"),          # PEM / OpenSSH / PGP
    re.compile(r"\b(sk|pk|rk)" + r"[-_](live_|test_|ant-)?[A-Za-z0-9_\-]{20,}"),   # sk-..., Stripe sk_live_...
    re.compile(r"\bgh[pousr]" + r"_[A-Za-z0-9]{30,}|\bgithub_" + r"pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"\bxox[abprs]" + r"-[A-Za-z0-9\-]{10,}|hooks\.slack" + r"\.com/"),
    re.compile(r"\b(AKIA|ASIA)" + r"[0-9A-Z]{16}\b|\bAIza" + r"[0-9A-Za-z_\-]{35}\b"),
    re.compile(r"\beyJ" + r"[A-Za-z0-9_\-]{8,}\.eyJ[A-Za-z0-9_\-]{8,}\."),          # JWT
    re.compile(r"\b\d{8,10}:AA" + r"[A-Za-z0-9_\-]{30,}\b"),                       # Telegram bot token
    re.compile(r"\b0x" + r"[0-9a-fA-F]{40,}\b|(?<![0-9A-Za-z])[0-9a-fA-F]{40,}(?![0-9A-Za-z])"),  # wallets, raw keys
    re.compile(r"(?<![1-9A-HJ-NP-Za-km-z])[1-9A-HJ-NP-Za-km-z]{64,}(?![1-9A-HJ-NP-Za-km-z])"),    # base58 secrets
    re.compile(r"(?i)\b(mnemonic|seed[ _]phrase|private[_ ]?key|secret[_ ]?key|api[_ ]?key|password|passwd)\b"
               r"\s*['\"]?\s*[:=]"),
    # a 12-24 word seed phrase: quoted, or alone on a line
    re.compile(r"""(['"])(?:[a-z]{3,8} ){11,23}[a-z]{3,8}\1|^\s*(?:[a-z]{3,8} ){11,23}[a-z]{3,8}\s*$"""),
]

PERSONAL_PATTERNS = [
    # e-mail addresses, except obvious non-personal ones (a noreply GitHub address embeds the handle)
    re.compile(r"\b[A-Za-z0-9._%+\-]+" + "@" + r"(?!(?:example\.(?:com|org)|anthropic\.com)\b)"
               r"[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b"),
    # local paths: home directories (Linux, macOS, Windows), root, agent scratch space
    re.compile("/" + "home" + r"/[A-Za-z0-9_.\-]+|/" + "Users" + r"/[A-Za-z0-9_.\-]+"
               r"|(?i:\b[A-Z]:[\\/]+" + "Users" + r"[\\/])|(?<![\w.])/ro" + "ot/|/tmp/" + "claude-|/scratch" + "pad/"),
    # IPv4 addresses, except loopback and 0.0.0.0
    re.compile(r"\b(?!127\.)(?!0\.0\.0\.0\b)(?:25[0-5]|2[0-4]\d|1?\d?\d)(?:\.(?:25[0-5]|2[0-4]\d|1?\d?\d)){3}\b"),
    # account handles: github.com/<user> (not docs./api. subdomains or GitHub's own paths), <user>.github.io,
    # raw content of a user's repo, Telegram links
    re.compile(r"(?<![\w.\-])github" + r"\.com/(?!(?:actions|features|orgs|apps|marketplace|settings|login)\b)"
               r"[A-Za-z0-9\-]+|\b[a-z0-9\-]+\.github" + r"\.io\b|githubusercontent\.com/[A-Za-z0-9\-]+"
               r"|\bt\.me/"),
]


def _scan(patterns, files=None, shell_only=False):
    hits = []
    for p, text in files if files is not None else _texts():
        if shell_only and p.suffix.lower() not in SHELL_SUFFIXES:
            continue
        for i, line in enumerate(text.splitlines(), 1):
            for pat in patterns:
                if pat.search(line):
                    # Report location only — never echo the matched content.
                    hits.append(f"{p.relative_to(ROOT).as_posix()}:{i} [{pat.pattern[:30]}...]")
    return hits


@pytest.fixture(scope="module")
def texts():
    return _texts()


def _not_this(texts):
    return [(p, t) for p, t in texts if p.resolve() != THIS]


# ------------------------------------------------------------------------ tests
def test_scan_covers_the_repo(texts):
    names = {p.relative_to(ROOT).as_posix() for p, _ in texts}
    for must in ("tests/test_no_secrets.py", "volsurf/http.py", "docs/assets/app.js", "docs/index.html",
                 ".github/workflows/refresh.yml", "README.md", "DESIGN.md", "scripts/check_build.py",
                 "tests/fixtures/cboe_MU.json"):
        assert must in names, must
    assert not any(n.startswith("docs/data/") and n.endswith(".json") for n in names)


def test_every_file_is_scannable(texts):
    assert [p.relative_to(ROOT).as_posix() for p, t in texts if t == "" and p.stat().st_size > MAX_BYTES] == []


def test_no_environment_variable_reads(texts):
    # this file too: every name in it is assembled from fragments
    assert _scan(ENV_PATTERNS, texts) == []
    assert _scan(SHELL_ENV_PATTERNS, texts, shell_only=True) == []


def test_no_environment_access_in_python_ast(texts):
    """Belt and braces for Python: attribute access, from-imports, bare names and getattr on
    the os module, path-expansion / proxy lookups and env-trusting HTTP libraries."""
    env_names = {_E, _E + "b", _G, _G + "b", _PUT, _UNSET}
    lookups = set(_LOOKUPS) | set(_OPENERS)
    hits = []
    for p, text in texts:
        if p.suffix != ".py":
            continue
        try:
            tree = ast.parse(text)
        except SyntaxError:
            hits.append(f"{p.name}: does not parse")
            continue
        rel = p.relative_to(ROOT).as_posix()
        for node in ast.walk(tree):
            bad = None
            if isinstance(node, ast.Attribute) and (node.attr in env_names or node.attr in lookups):
                bad = "attribute"
            elif isinstance(node, ast.Name) and (node.id in env_names or node.id in lookups):
                bad = "name"
            elif isinstance(node, ast.ImportFrom):
                mod = (node.module or "").split(".")[0]
                names = {a.name for a in node.names}
                if (mod in {"os", "posix", "nt"} and names & (env_names | {"*"})) or names & lookups \
                        or mod in set(_NET_LIBS) | {_D}:
                    bad = "import from"
            elif isinstance(node, ast.Import):
                if {a.name.split(".")[0] for a in node.names} & (set(_NET_LIBS) | {_D}):
                    bad = "import"
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in {"getattr", "vars"} \
                    and node.args and isinstance(node.args[0], ast.Name) and node.args[0].id in {"os", "posix", "nt"}:
                bad = "getattr/vars on os"
            elif isinstance(node, ast.Attribute) and node.attr == "__dict__" and isinstance(node.value, ast.Name) \
                    and node.value.id in {"os", "posix", "nt"}:
                bad = "os.__dict__"
            if bad:
                hits.append(f"{rel}:{getattr(node, 'lineno', '?')} [{bad}]")
    assert hits == []


def test_no_key_material(texts):
    assert _scan(KEY_PATTERNS, _not_this(texts)) == []


def test_no_personal_identifiers(texts):
    assert _scan(PERSONAL_PATTERNS, _not_this(texts)) == []


# ------------------------------------------------- the patterns catch what they should
_BAD_ENV = [
    "x = os." + _E + "['A']", "x = os." + _G + "('A')", "from os import " + _E, "x = " + _E + ".get('A')",
    "from os import " + _G + " as g", "x = getattr(" + "os, 'env' + 'iron')", "x = os." + _E + "b[b'A']",
    "x = posix." + _E, "x = os." + "__dict__['k']", "x = vars(" + "os)['k']", "p = os.path." + _X + "vars('~')",
    "p = os.path." + _X + "user('~')", "p = pathlib.Path." + "home()", "u = getpass.get" + "user()",
    "p = urllib.request.get" + "proxies()", "urllib.request.url" + "open(url)", "import " + "requests",
    "const x = process." + "env.X;", "const x = process['" + "env'].X;", "const x = require('pro" + "cess')." + "env;",
    "import { " + "env } from 'node:pro" + "cess';", "const { " + "env } = process;", "Deno." + "env.get('X')",
    "const x = import.meta." + "env.X;", "require('" + _D + "').config()", "open('." + "env')",
    "pathlib.Path('." + "env').read_text()", "open('config/." + "env.local')",
]
_BAD_SHELL = ["run: echo $" + "HOME", 'run: curl -H "x: ${' + 'TOKEN}" u', "token: ${{ " + "secrets.T }}",
              "run: print" + "env", "    " + "env:"]
_BAD_KEY = [
    "-----BEGIN RSA " + "PRIVATE KEY-----", "-----BEGIN PGP " + "PRIVATE KEY BLOCK-----",
    "sk-" + "a1B2c3D4e5F6g7H8i9J0kLmN", "sk_live_" + "a1B2c3D4e5F6g7H8i9J0kLmN", "github_" + "pat_" + "1" * 30,
    "ghp_" + "a1B2c3D4e5F6g7H8i9J0kLmNoPqRsTuVwXyZ", "AKIA" + "ABCDEFGHIJKLMNOP", "AIza" + "B" * 35,
    "eyJ" + "hbGciOiJIUzI1NiJ9.eyJ" + "zdWIiOiIxMjM0NTY3ODkwIn0.abc", "0x" + "ab" * 20, "k = '" + "ab" * 32 + "'",
    "https://hooks.slack" + ".com/services/T/B/X", "123456789:" + "AA" + "h" * 33, "private_key: abc",
    "api_key = 'abc'", "pass" + "word = 'x'", "m = '" + " ".join(["abandon"] * 11 + ["about"]) + "'",
    "4" + "Z" * 87,
]
_BAD_PERSONAL = [
    "me" + "@" + "gmail.com", "1234+someone" + "@" + "users.noreply.github.com", "/" + "home/someone/x",
    "/" + "home/john.doe", "/tmp/" + "claude-1000/x", "/ro" + "ot/.config", "/" + "Users/someone/x",
    "C:\\" + "Users\\someone", "C:/" + "Users/someone", "10.0.0." + "12", "https://github" + ".com/someone/repo",
    "https://someone" + ".github.io/x", "t.me/" + "someone",
]
_GOOD = [
    "see docs.github" + ".com/en/actions", "uses: actions/checkout@v4", "http://127.0.0.1:8000/x",
    "version 2.35.2 and 0.16.11", "${{ steps.pages.outputs.base_url }}", "opener.open(req, timeout=t)",
    "the market pricing a move of about two percent", "https://<user>.github.io/vol_surface/",
    "No API keys and no accounts.", "environment:", "noreply" + "@" + "anthropic.com",
]


@pytest.mark.parametrize("line", _BAD_ENV)
def test_env_patterns_catch(line):
    assert any(p.search(line) for p in ENV_PATTERNS), line


@pytest.mark.parametrize("line", _BAD_SHELL)
def test_shell_env_patterns_catch(line):
    assert any(p.search(line) for p in SHELL_ENV_PATTERNS), line


@pytest.mark.parametrize("line", _BAD_KEY)
def test_key_patterns_catch(line):
    assert any(p.search(line) for p in KEY_PATTERNS), line


@pytest.mark.parametrize("line", _BAD_PERSONAL)
def test_personal_patterns_catch(line):
    assert any(p.search(line) for p in PERSONAL_PATTERNS), line


@pytest.mark.parametrize("line", _GOOD)
def test_patterns_spare_ordinary_lines(line):
    pats = KEY_PATTERNS + PERSONAL_PATTERNS + [p for p in ENV_PATTERNS]
    if line.startswith("${{") or line == "environment:":
        pats += SHELL_ENV_PATTERNS
    assert not any(p.search(line) for p in pats), line


# ------------------------------------------------------------------- .gitignore
@pytest.fixture(scope="module")
def ignore_repo(tmp_path_factory):
    """A scratch git repo holding only this project's .gitignore, so the checks see the committed
    rules alone (not this clone's .git/info/exclude or a global excludes file)."""
    if shutil.which("git") is None:
        pytest.skip("git not installed")
    d = tmp_path_factory.mktemp("ignore_repo")
    if _git("init", "-q", cwd=d).returncode != 0:
        pytest.skip("git init failed")
    shutil.copy(ROOT / ".gitignore", d / ".gitignore")
    return d


def _ignored(repo, paths) -> set[str]:
    res = _git("-c", "core.excludesFile=" + str(repo / "none"), "check-ignore", "--no-index", "--stdin",
               cwd=repo, input="\n".join(paths).encode())
    return {x for x in res.stdout.decode().splitlines() if x}


def test_the_guard_and_the_sources_are_not_gitignored(ignore_repo):
    must_ship = ["tests/test_no_secrets.py", ".gitignore", "README.md", "DESIGN.md", "requirements.txt",
                 ".github/workflows/refresh.yml", "docs/data/.gitkeep"]
    for top in ("volsurf", "tests", "scripts", "docs"):
        for p in (ROOT / top).rglob("*"):
            rel = p.relative_to(ROOT).as_posix()
            if p.is_file() and "__pycache__" not in rel and not rel.startswith("docs/data/"):
                must_ship.append(rel)
    assert sorted(_ignored(ignore_repo, must_ship)) == []


def test_local_state_and_temp_files_are_gitignored(ignore_repo):
    must_ignore = ["." + "env", "." + "env.local", "id_rsa", "x.pem", ".claude/settings.local.json",
                   ".claude/scheduled_tasks.lock", ".claude/settings.json", "docs/data/BTC.json",
                   "docs/data/BTC.json.tmp", "docs/data/manifest.json", ".venv/bin/python", "a/__pycache__/x.pyc"]
    assert sorted(set(must_ignore) - _ignored(ignore_repo, must_ignore)) == []
