# Changelog

## 0.1.1

- A cursor only counts as followed after its request returns with a 2xx response.
- Each issued cursor is counted, so refetching a page leaves its cursor open again.
- Cursors are detected regardless of response body size or content type, including JSON and
  form-encoded request bodies.
- Installs are reference-counted and thread-safe, and uninstalling leaves later patches alone.
- Ledgers are per watching thread or task, and nested `watch()` calls reuse the outer ledger,
  including in child tasks. Worker threads started without a copied context share the newest
  active ledger.
- Hook errors are recorded and fail `check()` with a clear message instead of being silently ignored.
- A warning is emitted when `httpx` is missing.
- `allow_partial()` no longer leaks into child tasks that outlive its block.
- Declared `pluggy>=1.2` as a dependency.

## 0.1.0

First release. `httpx` (sync and async) only.

- Detects `Link: rel="next"`, top-level `next_cursor`, `nextPageToken` and `next` (URL).
- Exact matching of follow-up requests: decoded query values and JSON/form body leaves for
  tokens; subset-of-query-pairs for URLs. No substring matching.
- `pytest --pagewatch` fails a test (FAILED, not ERROR) that leaves a cursor unfollowed.
- `pagewatch.allow_partial()`, the `pagewatch_allow_partial` marker, and `pagewatch.watch()`.
