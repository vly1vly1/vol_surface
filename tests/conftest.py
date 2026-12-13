"""Pytest config. Live (network) tests are opt-in with `--live` — a CLI flag,
never an environment variable (project rule: no env reads, DESIGN.md §1)."""

import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def pytest_addoption(parser):
    parser.addoption("--live", action="store_true", default=False,
                     help="run tests that hit public market-data APIs")


def pytest_configure(config):
    config.addinivalue_line("markers", "live: hits public network APIs (opt-in with --live)")


def pytest_collection_modifyitems(config, items):
    if config.getoption("--live"):
        return
    skip = pytest.mark.skip(reason="network test; pass --live to run")
    for item in items:
        if "live" in item.keywords:
            item.add_marker(skip)
