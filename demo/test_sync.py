"""The classic bug: a sync job that reads page 1 of 3 and calls it done.

Run `pytest demo` -> everything passes (the buggy tests lie).
Run `pytest demo --pagewatch` -> the two *_buggy tests fail.
"""
import pytest
from fastapi.testclient import TestClient

from crm_app import app, TOTAL


@pytest.fixture
def api():
    with TestClient(app, base_url="http://crm.test") as c:
        yield c


# --- v1: cursor in the body ----------------------------------------------------------
def sync_v1_buggy(api):
    return api.get("/contacts", params={"limit": 100}).json()["data"]  # forgot the loop


def sync_v1_fixed(api):
    out, cursor = [], None
    while True:
        params = {"limit": 100, **({"cursor": cursor} if cursor else {})}
        body = api.get("/contacts", params=params).json()
        out += body["data"]
        cursor = body["next_cursor"]
        if not cursor:
            return out


# --- v2: cursor in a Link header -----------------------------------------------------
def sync_v2_buggy(api):
    return api.get("/v2/contacts", params={"limit": 100}).json()["data"]


def sync_v2_fixed(api):
    out, r = [], api.get("/v2/contacts", params={"limit": 100})
    out += r.json()["data"]
    while "next" in r.links:
        r = api.get(r.links["next"]["url"])
        out += r.json()["data"]
    return out


def test_sync_v1_buggy(api):
    assert len(sync_v1_buggy(api)) > 0  # passes without --pagewatch, but only 100 of 250 synced


def test_sync_v2_buggy(api):
    assert len(sync_v2_buggy(api)) > 0


def test_sync_v1_fixed(api):
    assert len(sync_v1_fixed(api)) == TOTAL


def test_sync_v2_fixed(api):
    assert len(sync_v2_fixed(api)) == TOTAL
