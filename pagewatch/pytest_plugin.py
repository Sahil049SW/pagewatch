"""pytest plugin: `pytest --pagewatch` fails tests that leave pagination cursors unfollowed."""
from __future__ import annotations

import pytest

from . import core, hooks

MARKER = "pagewatch_allow_partial"


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("pagewatch")
    group.addoption("--pagewatch", action="store_true", default=False,
                    help="Fail tests that leave a pagination cursor unfollowed (httpx only).")
    parser.addini("pagewatch", "Enable pagewatch for every run.", type="bool", default=False)


def _enabled(config: pytest.Config) -> bool:
    return bool(config.getoption("pagewatch") or config.getini("pagewatch"))


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", f"{MARKER}: skip pagewatch's unconsumed-cursor check for this test")
    if _enabled(config):
        hooks.install()


def pytest_unconfigure(config: pytest.Config) -> None:
    if _enabled(config):
        hooks.uninstall()


@pytest.hookimpl(wrapper=True)
def pytest_runtest_call(item: pytest.Item):
    # Runs in the call phase only: fixture setup traffic is ignored, and a failing
    # test keeps its own error instead of being masked by ours.
    if not _enabled(item.config):
        return (yield)
    ledger = core.start()
    try:
        result = yield
    finally:
        core.stop()
    if item.get_closest_marker(MARKER) is None:
        ledger.check()
    return result
