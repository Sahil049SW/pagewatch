import httpx
import pytest

from pagewatch import core, hooks

pytest_plugins = ["pytester"]

PAGES = {None: ("c2", [1, 2]), "c2": ("c3", [3, 4]), "c3": (None, [5])}


def fake_api(request: httpx.Request) -> httpx.Response:
    """3-page API: /items?cursor=... -> {items, next_cursor}."""
    page = PAGES[request.url.params.get("cursor")]
    return httpx.Response(200, json={"items": page[1], "next_cursor": page[0]})


@pytest.fixture
def ledger():
    hooks.install()
    led = core.start()
    yield led
    core.stop()
    hooks.uninstall()
