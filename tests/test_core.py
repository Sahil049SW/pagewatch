import asyncio
import json
import threading

import pytest

from pagewatch import core
from pagewatch.core import Cursor, Ledger, RequestInfo, UnconsumedCursorError, normalize_url

H = "https://api.test/items"


def tok(token, url=H):
    scope, _ = normalize_url(url)
    return Cursor("next_cursor", scope, token, None, url, token)


def url_cursor(target, source=H):
    scope, pairs = normalize_url(target)
    return Cursor("next", scope, None, pairs, source, target)


def req(url, body=None, ctype=None):
    return RequestInfo(url, ctype, body)


# --- normalization -----------------------------------------------------------------
def test_normalize_case_port_fragment_order():
    a = normalize_url("HTTPS://API.Test:443/items?b=2&a=1#frag")
    b = normalize_url("https://api.test/items?a=1&b=2")
    assert a == b


def test_normalize_plus_vs_percent20():
    assert normalize_url("https://h/p?q=a+b") == normalize_url("https://h/p?q=a%20b")


def test_normalize_keeps_trailing_slash_and_nondefault_port():
    assert normalize_url("https://h/p")[0] != normalize_url("https://h/p/")[0]
    assert normalize_url("https://h:8443/p")[0] != normalize_url("https://h/p")[0]


def test_normalize_relative_against_base():
    scope, pairs = normalize_url("?page=2", base="https://h/items?x=1")
    assert scope == ("https", "h", "/items") and pairs == {("page", "2")}


# --- token matching ----------------------------------------------------------------
def test_token_substring_is_not_a_match():
    led = Ledger()
    led.issue(tok("10"))
    led.observe(req(H + "?cursor=100"))
    led.observe(req(H + "?limit=100"))
    assert len(led.unconsumed()) == 1


def test_token_exact_decoded_query_match():
    led = Ledger()
    led.issue(tok("a b/c"))
    led.observe(req(H + "?cursor=a%20b%2Fc"))
    assert led.unconsumed() == []


def test_token_requires_same_scope():
    led = Ledger()
    led.issue(tok("abc"))
    led.observe(req("https://api.test/other?cursor=abc"))
    led.observe(req("https://evil.test/items?cursor=abc"))
    assert len(led.unconsumed()) == 1


def test_token_known_collision_with_other_param_value():
    # Documented limitation: any param whose value equals the token counts.
    led = Ledger()
    led.issue(tok("100"))
    led.observe(req(H + "?limit=100"))
    assert led.unconsumed() == []


def test_token_in_json_body_leaf_including_nested_and_int():
    led = Ledger()
    led.issue(tok("abc"))
    led.issue(tok("42"))
    body = json.dumps({"query": "x", "variables": {"after": "abc", "n": [42]}}).encode()
    led.observe(req(H, body, "application/json"))
    assert led.unconsumed() == []


def test_token_json_body_no_substring_and_keys_ignored():
    led = Ledger()
    led.issue(tok("abc"))
    body = json.dumps({"abc": 1, "x": "abcdef"}).encode()
    led.observe(req(H, body, "application/json"))
    assert len(led.unconsumed()) == 1


def test_token_form_body():
    led = Ledger()
    led.issue(tok("abc"))
    led.observe(req(H, b"limit=10&cursor=abc", "application/x-www-form-urlencoded"))
    assert led.unconsumed() == []


@pytest.mark.parametrize("token,body", [
    ("abc", b'"abc"'),
    ("42", b"42"),
    ("abc", b'{"cursor": "\\u0061bc"}'),
], ids=["json-string", "json-int", "json-escaped"])
def test_token_json_scalar_or_escaped_body(token, body):
    led = Ledger()
    led.issue(tok(token))
    led.observe(req(H, body, "application/json"))
    assert led.unconsumed() == []


def test_large_request_body_without_token_is_not_decoded_or_parsed(monkeypatch):
    calls = {"decode": 0, "json": 0, "form": 0}

    class CountingBytes(bytes):
        def decode(self, *args, **kwargs):
            calls["decode"] += 1
            return super().decode(*args, **kwargs)

    real_loads = json.loads
    real_qsl = core.parse_qsl

    def counting_loads(*args, **kwargs):
        calls["json"] += 1
        return real_loads(*args, **kwargs)

    def counting_qsl(query, *args, **kwargs):
        if len(query) > 1024:  # ignore URL query parsing; count only body parsing
            calls["form"] += 1
        return real_qsl(query, *args, **kwargs)

    monkeypatch.setattr(core.json, "loads", counting_loads)
    monkeypatch.setattr(core, "parse_qsl", counting_qsl)
    led = Ledger()
    led.issue(tok("abc"))
    body = CountingBytes(b"x" * (6 * 1024 * 1024))
    led.observe(req(H, body, "application/json"))
    assert len(led.unconsumed()) == 1
    assert calls == {"decode": 0, "json": 0, "form": 0}


@pytest.mark.parametrize("body,ctype", [
    (b"\xff\xfe\x00", "application/json"),
    (b"{not json", "application/json"),
    (b"cursor=abc", "text/plain"),
    (b"--x\r\ncursor abc", "multipart/form-data; boundary=x"),
])
def test_unparseable_or_unsupported_bodies_are_ignored(body, ctype):
    led = Ledger()
    led.issue(tok("abc"))
    led.observe(req(H, body, ctype))
    assert len(led.unconsumed()) == 1


# --- URL matching --------------------------------------------------------------------
def test_url_cursor_matches_reordered_query():
    led = Ledger()
    led.issue(url_cursor(H + "?cursor=x&limit=5"))
    led.observe(req(H + "?limit=5&cursor=x"))
    assert led.unconsumed() == []


def test_url_cursor_subset_allows_extra_client_params():
    led = Ledger()
    led.issue(url_cursor(H + "?cursor=x"))
    led.observe(req(H + "?cursor=x&api_key=k&limit=100"))
    assert led.unconsumed() == []


def test_url_cursor_different_value_or_path_does_not_match():
    led = Ledger()
    led.issue(url_cursor(H + "?cursor=x"))
    led.observe(req(H + "?cursor=y"))
    led.observe(req("https://api.test/other?cursor=x"))
    assert len(led.unconsumed()) == 1


# --- ledger behaviour ----------------------------------------------------------------
def test_duplicate_issue_is_one_entry_and_follows_are_counted():
    led = Ledger()
    led.issue(tok("abc"))
    led.issue(tok("abc"))
    entry = next(iter(led.entries.values()))
    assert len(led.entries) == 1 and entry.issued == 2
    led.observe(req(H + "?cursor=abc"))
    assert len(led.unconsumed()) == 1
    led.observe(req(H + "?cursor=abc"))
    assert led.unconsumed() == []


def test_refetch_after_follow_reports_one_unconsumed():
    led = Ledger()
    led.issue(tok("c2"))
    led.observe(req(H + "?cursor=c2"))
    led.issue(tok("c2"))
    assert len(led.unconsumed()) == 1


def test_duplicate_issue_followed_twice_is_fully_consumed():
    led = Ledger()
    led.issue(tok("c2"))
    led.issue(tok("c2"))
    led.observe(req(H + "?cursor=c2"))
    led.observe(req(H + "?cursor=c2"))
    assert led.unconsumed() == []


def test_issued_twice_followed_once_is_reported_once():
    led = Ledger()
    led.issue(tok("c2"))
    led.issue(tok("c2"))
    led.observe(req(H + "?cursor=c2"))
    with pytest.raises(UnconsumedCursorError) as ei:
        led.check()
    assert "1 pagination cursor(s)" in str(ei.value)


def test_non_2xx_does_not_consume_and_retry_200_does():
    led = Ledger()
    led.issue(tok("c2"))
    led.observe(req(H + "?cursor=c2"), 500)
    assert len(led.unconsumed()) == 1
    led.observe(req(H + "?cursor=c2"), 429)
    assert len(led.unconsumed()) == 1
    led.observe(req(H + "?cursor=c2"), 200)
    assert led.unconsumed() == []
    assert led.requests_seen == 3


def test_one_request_consumes_one_issue_per_matching_entry():
    led = Ledger()
    led.issue(tok("abc", "https://api.test/a"))
    led.issue(tok("abc", "https://api.test/a?other=1"))  # same scope+token -> same entry
    led.issue(url_cursor("https://api.test/a?cursor=abc"))
    led.observe(req("https://api.test/a?cursor=abc"))
    (e,) = led.unconsumed()
    assert e.cursor.token == "abc" and e.issued == 2 and e.followed == 1


def test_link_and_next_pointing_at_same_url_collapse():
    led = Ledger()
    led.issue(url_cursor(H + "?cursor=x"))
    led.issue(url_cursor(H + "?cursor=x"))
    assert len(led.entries) == 1


def test_exempt_entries_are_not_reported_and_exemption_only_loosens_never_tightens():
    led = Ledger()
    led.issue(tok("a"), exempt=True)
    led.issue(tok("b"), exempt=False)
    led.issue(tok("b"), exempt=True)
    assert [e.cursor.token for e in led.unconsumed()] == ["b"]


def test_requests_seen_counts():
    led = Ledger()
    led.observe(req(H))
    led.observe(req(H))
    assert led.requests_seen == 2


# --- error message ---------------------------------------------------------------------
def test_error_message_lists_cursors_and_truncates():
    led = Ledger()
    led.issue(tok("x" * 300))
    led.issue(url_cursor(H + "?cursor=y"))
    with pytest.raises(UnconsumedCursorError) as ei:
        led.check()
    msg = str(ei.value)
    assert "2 pagination cursor(s)" in msg and "allow_partial" in msg
    assert "x" * 300 not in msg and "…" in msg
    assert "from https://api.test/items" in msg
    assert isinstance(ei.value, AssertionError)


# --- allow_partial / stack -----------------------------------------------------------
def test_allow_partial_nests_and_resets():
    assert core.partial_active() is False
    with core.allow_partial():
        with core.allow_partial():
            assert core.partial_active() is True
        assert core.partial_active() is True
    assert core.partial_active() is False


def test_allow_partial_inherited_by_asyncio_tasks():
    async def child():
        return core.partial_active()

    async def main():
        with core.allow_partial():
            return await asyncio.create_task(child())

    assert asyncio.run(main()) is True


def test_allow_partial_child_task_outliving_block_stops_being_exempt():
    async def main():
        release = asyncio.Event()

        async def child():
            await release.wait()
            return core.partial_active()

        with core.allow_partial():
            task = asyncio.create_task(child())
        release.set()
        return await task

    assert asyncio.run(main()) is False


def test_allow_partial_copied_thread_context_stops_being_exempt():
    import contextvars

    with core.allow_partial():
        ctx = contextvars.copy_context()
        assert ctx.run(core.partial_active) is True
    assert ctx.run(core.partial_active) is False


def test_start_stop_stack():
    assert core.current() is None
    outer = core.start()
    inner = core.start()
    assert core.current() is inner
    core.stop()
    assert core.current() is outer
    core.stop()
    assert core.current() is None
    assert core.stop() is None


def test_stop_only_removes_ledger_started_in_this_context():
    outer = core.start()
    seen = {}

    def worker():
        seen["without_start"] = core.stop()
        mine = core.start()
        seen["stopped_mine"] = core.stop() is mine
        seen["still_active"] = core.current()

    t = threading.Thread(target=worker)
    t.start()
    t.join()
    try:
        assert seen["without_start"] is None
        assert seen["stopped_mine"] is True
        assert seen["still_active"] is outer
        assert core.current() is outer
    finally:
        core.stop()


def test_two_threads_sharing_one_ledger():
    led = Ledger()
    barrier = threading.Barrier(2)
    errors = []

    def run(name):
        try:
            barrier.wait(timeout=5)
            for i in range(200):
                token = f"{name}-{i}"
                led.issue(tok(token))
                led.observe(req(H))
            for i in range(200):
                led.observe(req(f"{H}?cursor={name}-{i}"))
                led.unconsumed()
        except Exception as e:
            errors.append(e)

    threads = [threading.Thread(target=run, args=(name,)) for name in ("a", "b")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert len(led.entries) == 400
    assert led.requests_seen == 800
    assert all(e.issued == e.followed == 1 for e in led.entries.values())
    assert led.unconsumed() == []
    led.check()
