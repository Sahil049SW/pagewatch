"""Pure cursor detection from a response. No httpx, no ledger."""
from __future__ import annotations

import re
from typing import Any, Mapping
from urllib.parse import urljoin

from .core import Cursor, normalize_url

_LINK_RE = re.compile(r'<([^>]*)>((?:\s*;\s*[\w*\-]+(?:\s*=\s*(?:"[^"]*"|[^;,\s]*))?)*)')
_PARAM_RE = re.compile(r'([\w*\-]+)(?:\s*=\s*(?:"([^"]*)"|([^;,\s]*)))?')
_URL_PREFIXES = ("http://", "https://", "/", "?")


def parse_link_header(value: str) -> list[tuple[str, set[str]]]:
    """Return [(url, {rel, ...})] for every link in an RFC 8288 Link header."""
    out: list[tuple[str, set[str]]] = []
    for m in _LINK_RE.finditer(value):
        rels: set[str] = set()
        for p in _PARAM_RE.finditer(m.group(2)):
            if p.group(1).lower() == "rel":
                v = p.group(2) if p.group(2) is not None else (p.group(3) or "")
                rels.update(v.lower().split())
        out.append((m.group(1).strip(), rels))
    return out


def _url_cursor(kind: str, target: str, request_url: str) -> Cursor | None:
    try:
        joined = urljoin(request_url, target)
        scope, pairs = normalize_url(joined)
    except ValueError:
        return None
    return Cursor(kind, scope, None, pairs, request_url, joined)  # type: ignore[arg-type]


def _token_cursor(kind: str, token: str, request_url: str) -> Cursor | None:
    try:
        scope, _ = normalize_url(request_url)
    except ValueError:
        return None
    return Cursor(kind, scope, token, None, request_url, token)  # type: ignore[arg-type]


def _header(headers: Mapping[str, str], name: str) -> str | None:
    for k, v in headers.items():
        if k.lower() == name:
            return v
    return None


def detect(request_url: str, status: int, headers: Mapping[str, str], body: Any) -> list[Cursor]:
    """Find "there is a next page" signals. `body` is parsed JSON or None.

    Only 2xx responses count. Missing/null/""/false (and int 0, which e.g. Twitter v1
    uses for "done") mean end of pagination. Top-level keys only.
    """
    if not 200 <= status < 300:
        return []
    found: list[Cursor | None] = []

    link = _header(headers, "link")
    if link:
        for url, rels in parse_link_header(link):
            if "next" in rels and url:
                found.append(_url_cursor("link", url, request_url))

    if isinstance(body, dict):
        nc = body.get("next_cursor")
        if isinstance(nc, str) and nc:
            found.append(_token_cursor("next_cursor", nc, request_url))
        elif isinstance(nc, int) and not isinstance(nc, bool) and nc != 0:
            found.append(_token_cursor("next_cursor", str(nc), request_url))

        npt = body.get("nextPageToken")
        if isinstance(npt, str) and npt:
            found.append(_token_cursor("nextPageToken", npt, request_url))

        nxt = body.get("next")
        if isinstance(nxt, str) and nxt.startswith(_URL_PREFIXES):
            found.append(_url_cursor("next", nxt, request_url))

    return [c for c in found if c is not None]
