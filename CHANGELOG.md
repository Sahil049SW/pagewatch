# Changelog

## 0.1.0

First release. `httpx` (sync and async) only.

- Detects `Link: rel="next"`, top-level `next_cursor`, `nextPageToken` and `next` (URL).
- Exact matching of follow-up requests: decoded query values and JSON/form body leaves for
  tokens; subset-of-query-pairs for URLs. No substring matching.
- `pytest --pagewatch` fails a test (FAILED, not ERROR) that leaves a cursor unfollowed.
- `pagewatch.allow_partial()`, the `pagewatch_allow_partial` marker, and `pagewatch.watch()`.
