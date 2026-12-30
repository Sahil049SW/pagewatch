import asyncio
import json
import threading

import httpx
import pytest

from pagewatch import core, hooks

from conftest import fake_api

BASE = "https://api.test"


def walk(client):
    out, cursor = [], None
    while True:
        r = client.get(f"{BASE}/items", params={"cursor": cursor} if cursor else None)
        data = r.json()
        out += data["items"]
        cursor = data["next_cursor"]
        if not cursor:
            return out


def test_full_walk_sync_is_clean(ledger):
    with httpx.Client(transport=httpx.MockTransport(fake_api)) as c:
        assert walk(c) == [1, 2, 3, 4, 5]
    assert ledger.unconsumed() == [] and ledger.requests_seen == 3


def test_break_after_first_page_leaves_one_open(ledger):
    with httpx.Client(transport=httpx.MockTransport(fake_api)) as c:
        c.get(f"{BASE}/items")
    (e,) = ledger.unconsumed()
    assert e.cursor.target == "c2"


def test_async_walk_and_early_exit(ledger):
    async def run(full):
        async with httpx.AsyncClient(transport=httpx.MockTransport(fake_api)) as c:
            cursor = None
            while True:
                r = await c.get(f"{BASE}/items", params={"cursor": cursor} if cursor else None)
                cursor = r.json()["next_cursor"]
                if not cursor or not full:
                    return

    asyncio.run(run(full=True))
    assert ledger.unconsumed() == []
    asyncio.run(run(full=False))  # page 1 again issues a new c2 that was not followed
    (e,) = ledger.unconsumed()
    assert e.cursor.target == "c2"


def test_async_early_exit_is_flagged(ledger):
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(fake_api)) as c:
            await c.get(f"{BASE}/items")

    asyncio.run(run())
    assert len(ledger.unconsumed()) == 1


def test_sync_failed_follow_leaves_cursor_unconsumed(ledger):
    def handler(request):
        if request.url.params.get("cursor") == "c2":
            raise httpx.ConnectError("boom")
        return httpx.Response(200, json={"next_cursor": "c2"})

    with httpx.Client(transport=httpx.MockTransport(handler)) as c:
        assert c.get(f"{BASE}/items").json()["next_cursor"] == "c2"
        with pytest.raises(httpx.ConnectError):
            c.get(f"{BASE}/items", params={"cursor": "c2"})
    (e,) = ledger.unconsumed()
    assert e.cursor.target == "c2"


def test_async_failed_follow_leaves_cursor_unconsumed(ledger):
    async def handler(request):
        if request.url.params.get("cursor") == "c2":
            raise httpx.ConnectError("boom")
        return httpx.Response(200, json={"next_cursor": "c2"})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            assert (await c.get(f"{BASE}/items")).json()["next_cursor"] == "c2"
            with pytest.raises(httpx.ConnectError):
                await c.get(f"{BASE}/items", params={"cursor": "c2"})

    asyncio.run(run())
    (e,) = ledger.unconsumed()
    assert e.cursor.target == "c2"


def test_async_cancelled_follow_leaves_cursor_unconsumed(ledger):
    async def run():
        started = asyncio.Event()

        async def handler(request):
            if request.url.params.get("cursor") == "c2":
                started.set()
                await asyncio.Event().wait()
            return httpx.Response(200, json={"next_cursor": "c2"})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            assert (await c.get(f"{BASE}/items")).json()["next_cursor"] == "c2"
            task = asyncio.create_task(c.get(f"{BASE}/items", params={"cursor": "c2"}))
            await started.wait()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    asyncio.run(run())
    (e,) = ledger.unconsumed()
    assert e.cursor.target == "c2"


def test_successful_follow_consumes_cursor(ledger):
    def handler(request):
        if request.url.params.get("cursor") == "c2":
            return httpx.Response(200, json={"items": [3]})
        return httpx.Response(200, json={"next_cursor": "c2"})

    with httpx.Client(transport=httpx.MockTransport(handler)) as c:
        c.get(f"{BASE}/items")
        c.get(f"{BASE}/items", params={"cursor": "c2"})
    assert ledger.unconsumed() == []


def test_refetched_page_requires_a_new_follow(ledger):
    def handler(request):
        if request.url.params.get("cursor") == "c2":
            return httpx.Response(200, json={"items": [3]})
        return httpx.Response(200, json={"next_cursor": "c2"})

    with httpx.Client(transport=httpx.MockTransport(handler)) as c:
        c.get(f"{BASE}/items")
        c.get(f"{BASE}/items", params={"cursor": "c2"})
        c.get(f"{BASE}/items")
    (e,) = ledger.unconsumed()
    assert e.cursor.target == "c2"


def test_duplicate_issue_followed_twice_is_consumed(ledger):
    follow_responses = iter([{"next_cursor": "c2"}, {"items": [3]}])

    def handler(request):
        if request.url.params.get("cursor") == "c2":
            return httpx.Response(200, json=next(follow_responses))
        return httpx.Response(200, json={"next_cursor": "c2"})

    with httpx.Client(transport=httpx.MockTransport(handler)) as c:
        c.get(f"{BASE}/items")
        c.get(f"{BASE}/items", params={"cursor": "c2"})
        c.get(f"{BASE}/items", params={"cursor": "c2"})
    assert ledger.unconsumed() == []
    assert next(iter(ledger.entries.values())).followed == 2


def test_non_2xx_follow_does_not_consume_cursor(ledger):
    def handler(request):
        if request.url.params.get("cursor") == "c2":
            return httpx.Response(500)
        return httpx.Response(200, json={"next_cursor": "c2"})

    with httpx.Client(transport=httpx.MockTransport(handler)) as c:
        c.get(f"{BASE}/items")
        assert c.get(f"{BASE}/items", params={"cursor": "c2"}).status_code == 500
    (e,) = ledger.unconsumed()
    assert e.cursor.target == "c2"


def test_retry_after_429_consumes_cursor_once(ledger):
    statuses = iter([429, 200])

    def handler(request):
        if request.url.params.get("cursor") == "c2":
            status = next(statuses)
            return httpx.Response(status, json={"items": [3]} if status == 200 else None)
        return httpx.Response(200, json={"next_cursor": "c2"})

    with httpx.Client(transport=httpx.MockTransport(handler)) as c:
        c.get(f"{BASE}/items")
        assert c.get(f"{BASE}/items", params={"cursor": "c2"}).status_code == 429
        assert c.get(f"{BASE}/items", params={"cursor": "c2"}).status_code == 200
    assert ledger.unconsumed() == []
    entry = next(iter(ledger.entries.values()))
    assert entry.issued == 1 and entry.followed == 1


def test_callers_still_get_the_body(ledger):
    with httpx.Client(transport=httpx.MockTransport(fake_api)) as c:
        r = c.get(f"{BASE}/items")
        assert r.json()["items"] == [1, 2] and r.text and r.content


def test_large_json_response_detects_cursor(ledger):
    def handler(request):
        return httpx.Response(200, json={"next_cursor": "c2", "pad": "x" * (6 * 1024 * 1024)})

    with httpx.Client(transport=httpx.MockTransport(handler)) as c:
        c.get(f"{BASE}/items")
    (e,) = ledger.unconsumed()
    assert e.cursor.target == "c2"


@pytest.mark.parametrize("headers", [
    {"content-type": "text/plain"},
    {},
], ids=["text/plain", "no-content-type"])
def test_json_cursor_detected_regardless_of_content_type(ledger, headers):
    def handler(request):
        return httpx.Response(200, content=b'{"next_cursor": "c2"}', headers=headers)

    with httpx.Client(transport=httpx.MockTransport(handler)) as c:
        c.get(f"{BASE}/items")
    (e,) = ledger.unconsumed()
    assert e.cursor.target == "c2"


@pytest.mark.parametrize("content", [
    b'{"next\\u005fcursor": "c2"}',
    b'\xef\xbb\xbf{"next_cursor": "c2"}',
    '{"next_cursor": "c2"}'.encode("utf-16"),
], ids=["escaped-key", "bom", "utf-16"])
def test_json_cursor_detected_with_escaped_key_or_encoding(ledger, content):
    def handler(request):
        return httpx.Response(200, content=content, headers={"content-type": "application/json"})

    with httpx.Client(transport=httpx.MockTransport(handler)) as c:
        c.get(f"{BASE}/items")
    (e,) = ledger.unconsumed()
    assert e.cursor.target == "c2"


def test_non_2xx_response_body_is_not_parsed(ledger, monkeypatch):
    calls = []
    real_loads = json.loads

    def counting_loads(*args, **kwargs):
        calls.append(1)
        return real_loads(*args, **kwargs)

    monkeypatch.setattr(hooks.json, "loads", counting_loads)

    def handler(request):
        return httpx.Response(
            500,
            content=b'{"next_cursor": "ignored"}',
            headers={"content-type": "application/json"},
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as c:
        assert c.get(f"{BASE}/items").status_code == 500
    assert calls == []


def test_plain_json_without_cursor_keys_skips_json_loads(ledger, monkeypatch):
    calls = []
    real_loads = json.loads

    def counting_loads(*args, **kwargs):
        calls.append(1)
        return real_loads(*args, **kwargs)

    monkeypatch.setattr(hooks.json, "loads", counting_loads)

    def handler(request):
        return httpx.Response(200, content=b'{"items": [1, 2, 3]}', headers={"content-type": "application/json"})

    with httpx.Client(transport=httpx.MockTransport(handler)) as c:
        c.get(f"{BASE}/items")
    assert calls == []


def test_streamed_response_is_untouched_and_link_header_still_caught(ledger):
    def handler(request):
        return httpx.Response(
            200,
            headers={"Link": f'<{BASE}/items?cursor=c2>; rel="next"', "content-type": "application/json"},
            content=b'{"next_cursor": "should-not-be-read"}',
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as c:
        with c.stream("GET", f"{BASE}/items") as r:
            assert b"".join(r.iter_bytes()) == b'{"next_cursor": "should-not-be-read"}'
    (e,) = ledger.unconsumed()
    assert e.cursor.kind == "link"  # body of a streamed response is never inspected


def test_link_header_walk_with_client_params_consumes(ledger):
    def handler(request):
        if request.url.params.get("cursor") == "c2":
            return httpx.Response(200, json={"items": [3]})
        return httpx.Response(200, json={"items": [1]}, headers={"Link": f'<{BASE}/items?cursor=c2>; rel="next"'})

    with httpx.Client(transport=httpx.MockTransport(handler)) as c:
        r = c.get(f"{BASE}/items")
        c.get(httpx.URL(r.links["next"]["url"]).copy_merge_params({"api_key": "k"}))  # extra param is fine
    assert ledger.unconsumed() == []


def test_post_body_cursor_consumes(ledger):
    def handler(request):
        import json

        after = json.loads(request.content).get("after") if request.content else None
        return httpx.Response(200, json={"next_cursor": None if after else "c2"})

    with httpx.Client(transport=httpx.MockTransport(handler)) as c:
        c.post(f"{BASE}/search", json={"q": "x"})
        c.post(f"{BASE}/search", json={"q": "x", "after": "c2"})
    assert ledger.unconsumed() == []


def test_post_json_body_without_content_type_consumes_cursor(ledger):
    def handler(request):
        if request.method == "POST":
            return httpx.Response(200, json={"items": [3]})
        return httpx.Response(200, json={"next_cursor": "abc"})

    with httpx.Client(transport=httpx.MockTransport(handler)) as c:
        c.get(f"{BASE}/items")
        c.post(f"{BASE}/items", content=b'{"cursor":"abc"}')
    assert ledger.unconsumed() == []


@pytest.mark.parametrize("token", ["b2ZmOjEwMA==", "a/b+c=="])
def test_form_post_percent_encoded_cursor_consumes(ledger, token):
    def handler(request):
        if request.method == "POST":
            return httpx.Response(200, json={"items": [3]})
        return httpx.Response(200, json={"next_cursor": token})

    with httpx.Client(transport=httpx.MockTransport(handler)) as c:
        c.get(f"{BASE}/items")
        c.post(f"{BASE}/items", data={"cursor": token})
    assert ledger.unconsumed() == []


def test_json_post_ascii_escaped_token_consumes(ledger):
    token = "café"

    def handler(request):
        if request.method == "POST":
            return httpx.Response(200, json={"items": [3]})
        return httpx.Response(200, json={"next_cursor": token})

    body = json.dumps({"cursor": token}, ensure_ascii=True).encode()
    with httpx.Client(transport=httpx.MockTransport(handler)) as c:
        c.get(f"{BASE}/items")
        c.post(f"{BASE}/items", content=body, headers={"content-type": "application/json"})
    assert ledger.unconsumed() == []


def test_redirect_followed_inside_send_uses_final_request(ledger):
    def handler(request):
        if request.url.path == "/old":
            return httpx.Response(307, headers={"location": f"{BASE}/items"})
        if request.url.params.get("cursor") == "c2":
            return httpx.Response(200, json={"items": [3]})
        return httpx.Response(200, json={"next_cursor": "c2"})

    with httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True) as c:
        c.get(f"{BASE}/old")
        c.get(f"{BASE}/items", params={"cursor": "c2"})
    assert ledger.unconsumed() == []


def test_allow_partial_exempts_cursors_issued_inside(ledger):
    with httpx.Client(transport=httpx.MockTransport(fake_api)) as c:
        with core.allow_partial():
            c.get(f"{BASE}/items")
    assert ledger.unconsumed() == []


def test_allow_partial_page_after_full_walk_stays_clean(ledger):
    with httpx.Client(transport=httpx.MockTransport(fake_api)) as c:
        assert walk(c) == [1, 2, 3, 4, 5]
        with core.allow_partial():
            c.get(f"{BASE}/items")
    assert ledger.unconsumed() == []


def test_allow_partial_page_before_full_walk_stays_clean(ledger):
    with httpx.Client(transport=httpx.MockTransport(fake_api)) as c:
        with core.allow_partial():
            c.get(f"{BASE}/items")
        assert walk(c) == [1, 2, 3, 4, 5]
    assert ledger.unconsumed() == []


def test_allow_partial_page_then_normal_page_leaves_one_unconsumed(ledger):
    with httpx.Client(transport=httpx.MockTransport(fake_api)) as c:
        with core.allow_partial():
            c.get(f"{BASE}/items")
        c.get(f"{BASE}/items")
    (e,) = ledger.unconsumed()
    assert e.cursor.target == "c2"


def test_malformed_json_and_errors_do_not_break_the_call(ledger):
    def handler(request):
        if request.url.path == "/bad":
            return httpx.Response(200, content=b"{oops", headers={"content-type": "application/json"})
        return httpx.Response(500, json={"next_cursor": "ignored"})

    with httpx.Client(transport=httpx.MockTransport(handler)) as c:
        assert c.get(f"{BASE}/bad").text == "{oops"
        assert c.get(f"{BASE}/err").status_code == 500
    assert ledger.entries == {}


def test_internal_bug_never_breaks_user_request(ledger, monkeypatch):
    monkeypatch.setattr(hooks, "detect", lambda *a, **k: 1 / 0)
    with httpx.Client(transport=httpx.MockTransport(fake_api)) as c:
        assert c.get(f"{BASE}/items").status_code == 200
    with pytest.raises(AssertionError, match="ZeroDivisionError: division by zero"):
        ledger.check()


def test_ledger_error_never_breaks_user_request(ledger, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("ledger broke")

    monkeypatch.setattr(ledger, "observe", boom)
    with httpx.Client(transport=httpx.MockTransport(fake_api)) as c:
        assert c.get(f"{BASE}/items").status_code == 200
    with pytest.raises(AssertionError, match="RuntimeError: ledger broke"):
        ledger.check()


def test_watch_warns_when_httpx_missing(monkeypatch):
    import sys
    import pagewatch

    monkeypatch.setitem(sys.modules, "httpx", None)
    with pytest.warns(UserWarning, match="nothing is being watched"):
        with pagewatch.watch():
            pass


def test_nothing_recorded_without_active_ledger():
    hooks.install()
    try:
        with httpx.Client(transport=httpx.MockTransport(fake_api)) as c:
            assert c.get(f"{BASE}/items").status_code == 200
        assert core.current() is None
    finally:
        hooks.uninstall()


def test_install_uninstall_idempotent():
    original = httpx.Client.send
    assert hooks.install() is True and hooks.install() is False
    assert httpx.Client.send is not original and hooks.is_installed()
    hooks.uninstall()
    hooks.uninstall()
    assert httpx.Client.send is original and not hooks.is_installed()


def test_overlapping_install_uninstall_across_threads():
    original = httpx.Client.send
    entered = threading.Event()
    second_installed = threading.Event()
    first_uninstalled = threading.Event()
    seen = {}

    def first():
        seen["first"] = hooks.install()
        entered.set()
        second_installed.wait()
        hooks.uninstall()
        first_uninstalled.set()

    def second():
        entered.wait()
        seen["second"] = hooks.install()
        second_installed.set()
        first_uninstalled.wait()
        seen["still_installed"] = hooks.is_installed()
        seen["still_patched"] = httpx.Client.send is not original
        hooks.uninstall()

    t1 = threading.Thread(target=first)
    t2 = threading.Thread(target=second)
    t1.start()
    t2.start()
    t1.join()
    t2.join()
    assert seen == {
        "first": True,
        "second": False,
        "still_installed": True,
        "still_patched": True,
    }
    assert httpx.Client.send is original and not hooks.is_installed()


def test_uninstall_leaves_later_patch_in_place():
    original = httpx.Client.send
    original_async = httpx.AsyncClient.send
    hooks.install()
    replacement = lambda *args, **kwargs: None
    httpx.Client.send = replacement
    try:
        hooks.uninstall()
        assert httpx.Client.send is replacement
        assert httpx.AsyncClient.send is original_async
        assert not hooks.is_installed()
    finally:
        httpx.Client.send = original
        httpx.AsyncClient.send = original_async


def test_overlapping_watch_threads_each_record_their_own_cursor():
    import pagewatch

    def handler(request):
        token = "ca" if request.url.path == "/a" else "cb"
        if request.url.params.get("cursor") == token:
            return httpx.Response(200, json={"items": [token]})
        return httpx.Response(200, json={"next_cursor": token})

    barrier = threading.Barrier(2)
    outcomes = {}
    ledgers = {}

    def run(name, path, token, follow):
        try:
            with pagewatch.watch() as led:
                ledgers[name] = led
                with httpx.Client(transport=httpx.MockTransport(handler)) as c:
                    barrier.wait()
                    c.get(f"{BASE}{path}")
                    if follow:
                        c.get(f"{BASE}{path}", params={"cursor": token})
                    barrier.wait()
            outcomes[name] = "ok"
        except pagewatch.UnconsumedCursorError as e:
            outcomes[name] = e

    t1 = threading.Thread(target=run, args=("pass", "/a", "ca", True))
    t2 = threading.Thread(target=run, args=("fail", "/b", "cb", False))
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    assert outcomes["pass"] == "ok"
    assert isinstance(outcomes["fail"], pagewatch.UnconsumedCursorError)
    assert [e.cursor.target for e in ledgers["pass"].entries.values()] == ["ca"]
    assert [e.cursor.target for e in ledgers["fail"].entries.values()] == ["cb"]
    assert ledgers["pass"].unconsumed() == []
    assert [e.cursor.target for e in ledgers["fail"].unconsumed()] == ["cb"]


def test_watch_records_from_threadpool_worker():
    import pagewatch
    from concurrent.futures import ThreadPoolExecutor

    def work():
        with httpx.Client(transport=httpx.MockTransport(fake_api)) as c:
            c.get(f"{BASE}/items")

    with pytest.raises(pagewatch.UnconsumedCursorError) as ei:
        with pagewatch.watch():
            with ThreadPoolExecutor(max_workers=1) as pool:
                pool.submit(work).result()
    assert [e.cursor.target for e in ei.value.entries] == ["c2"]


def test_nested_watch_reuses_outer_ledger_for_inner_follow():
    import pagewatch

    def handler(request):
        if request.url.params.get("cursor") == "c2":
            return httpx.Response(200, json={"items": [3]})
        return httpx.Response(200, json={"next_cursor": "c2"})

    with pagewatch.watch() as outer:
        with httpx.Client(transport=httpx.MockTransport(handler)) as c:
            c.get(f"{BASE}/items")
            with pagewatch.watch() as inner:
                assert inner is outer
                c.get(f"{BASE}/items", params={"cursor": "c2"})
    assert outer.unconsumed() == []


def test_nested_watch_inner_exception_propagates_and_outer_checks():
    import pagewatch

    with pytest.raises(pagewatch.UnconsumedCursorError):
        with pagewatch.watch() as outer:
            with httpx.Client(transport=httpx.MockTransport(fake_api)) as c:
                c.get(f"{BASE}/items")
                with pytest.raises(RuntimeError, match="boom"):
                    with pagewatch.watch() as inner:
                        assert inner is outer
                        raise RuntimeError("boom")
    assert outer.unconsumed()


def test_watch_context_manager_raises_on_exit_and_restores_httpx():
    import pagewatch

    original = httpx.Client.send
    with pytest.raises(pagewatch.UnconsumedCursorError):
        with pagewatch.watch():
            with httpx.Client(transport=httpx.MockTransport(fake_api)) as c:
                c.get(f"{BASE}/items")
    assert httpx.Client.send is original and core.current() is None

    with pagewatch.watch():  # full walk: no error
        with httpx.Client(transport=httpx.MockTransport(fake_api)) as c:
            walk(c)


def test_nested_watch_in_asyncio_child_task_reuses_outer():
    import pagewatch

    async def main():
        with pagewatch.watch() as outer:
            async def child():
                with pagewatch.watch() as inner:
                    return inner is outer
            return await asyncio.create_task(child())

    assert asyncio.run(main())
    assert not hooks.is_installed() and core._stack == []


def test_child_task_outliving_watch_uses_newer_active_ledger():
    import pagewatch

    async def main():
        release = asyncio.Event()

        async def child():
            await release.wait()
            return core.current()

        with pagewatch.watch():
            task = asyncio.create_task(child())
        with pagewatch.watch() as second:
            release.set()
            return await task, second

    seen, second = asyncio.run(main())
    assert seen is second
    assert not hooks.is_installed() and core._stack == []


def test_every_install_pairs_with_one_uninstall():
    assert hooks.install() is True
    try:
        assert hooks.install() is False
    finally:
        hooks.uninstall()
        hooks.uninstall()
    assert not hooks.is_installed()
