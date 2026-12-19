import httpx
import respx

from conftest import fake_api

BASE = "https://api.test"


def test_respx_full_walk_and_early_exit(ledger):
    with respx.mock(base_url=BASE) as router:
        router.get("/items").mock(side_effect=fake_api)
        with httpx.Client() as c:
            c.get(f"{BASE}/items")
        assert len(ledger.unconsumed()) == 1  # stopped on page 1

        with httpx.Client() as c:
            r = c.get(f"{BASE}/items", params={"cursor": "c2"})
            assert r.json()["items"] == [3, 4]
            c.get(f"{BASE}/items", params={"cursor": "c3"})
    assert ledger.unconsumed() == []
