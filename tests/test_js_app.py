"""Run tests/js/test_app_helpers.mjs (the pure helpers of docs/assets/app.js) under pytest.

Skipped when node is not installed; CI also runs it directly."""
from __future__ import annotations

import pathlib
import shutil
import subprocess

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
NODE = shutil.which("node")


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_app_helpers():
    res = subprocess.run([NODE, str(ROOT / "tests" / "js" / "test_app_helpers.mjs")],
                         capture_output=True, text=True, timeout=120, cwd=ROOT)
    assert res.returncode == 0, res.stdout[-3000:] + res.stderr[-3000:]
    assert "checks passed" in res.stdout
