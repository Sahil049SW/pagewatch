# pagewatch

Catch API pagination cursors your code never followed.

A sync job that reads page 1 of 3 and stops still gets a 200 and a non-empty list, so the test
passes and you ship a silent data-loss bug. pagewatch watches your `httpx` traffic in-process (no
proxy, no runtime dependencies beyond pluggy) and fails the test when the API said "there's more"
and you never asked.

```text
$ pytest --pagewatch
FAILED demo/test_sync.py::test_sync_v1_buggy
E   pagewatch.core.UnconsumedCursorError: pagewatch: 1 pagination cursor(s) issued but never followed
E     - next_cursor 'b2ZmOjEwMA==' from http://crm.test/contacts?limit=100
```

## Use

```bash
pip install pytest-pagewatch   # import name: pagewatch
pytest --pagewatch          # or `pagewatch = true` under [tool.pytest.ini_options]
```

Intentional early exit (first-result lookups, existence checks):

```python
with pagewatch.allow_partial():
    first = client.get("/contacts", params={"limit": 1}).json()
```

or `@pytest.mark.pagewatch_allow_partial` on the test. Outside pytest:
`with pagewatch.watch(): ...` raises `UnconsumedCursorError` on exit.

`pagewatch.install()` returns False if httpx is already patched or httpx is not installed.
Every `install()` call, including one that returns False, must be paired with exactly one
`uninstall()`.

## What it detects (top-level only)

- `Link: <url>; rel="next"` header (several links, `rel="next last"`, relative URLs)
- `next_cursor` (string, or non-zero int) and `nextPageToken` (string) in a JSON body
- `next` (a URL string: `http(s)://`, `/path` or `?query`) in a JSON body

Missing, `null`, `""`, `false` and `0` mean last page. Only 2xx responses count.

## How a cursor counts as followed

No `token in url`. Matching is exact and scoped to the same `(scheme, host, path)`:

- Token cursors: a later request has a query parameter whose decoded value equals the token, or a
  JSON/form request body with a string or int leaf equal to it.
- URL cursors: a later request to the same path contains every query pair of the issued URL
  (extra params like `api_key` are fine).

The check runs in the test's call phase, so setup-fixture traffic is ignored, a failing test keeps
its own error, and the result is FAILED rather than a teardown ERROR.

## Limitations (v0.1)

- `httpx` only (sync and async, including `MockTransport`, `respx` and Starlette's `TestClient`).
  No `requests`, `aiohttp` or `urllib3`.
- Not detected: offset/page-number pagination (`?page=2`), nested cursors (Slack's
  `response_metadata.next_cursor`), JSON bodies of streamed responses (headers are still checked).
- A token that equals another param's value (`next_cursor: "100"` and `?limit=100`) counts as
  followed.
- Multipart request bodies are not inspected.
- The same token on two different query filters on one path is stored as one entry.
- Large bodies that contain a token are decoded and parsed in full.
- Worker threads started without a copied context record into the newest active ledger.
- `allow_partial()` is a contextvar and does not cross `ThreadPoolExecutor` boundaries.
- Cursors are tracked per test only.
- Recent httpx versions replace a URL's query string with client-level `params`. If you follow a
  `next` URL with a client configured that way, the cursor is silently dropped and pagewatch will
  (correctly) flag it as unfollowed.

## Demo

`demo/` has a FastAPI mock CRM (250 contacts, page size 100) and a buggy and a fixed sync for both
the body-cursor and `Link`-header styles. `pytest demo` passes; `pytest demo --pagewatch` fails the
two buggy ones.

MIT licensed.
