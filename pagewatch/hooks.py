"""Class-level patch of httpx.Client.send / AsyncClient.send. httpx is imported lazily."""
from __future__ import annotations

import functools
import json
from typing import Any

from . import core
from .detectors import detect

_orig: dict[str, Any] = {}


def is_installed() -> bool:
    return bool(_orig)


def _request_info(req: Any) -> core.RequestInfo:
    try:
        body = req.content  # raises RequestNotRead for streamed bodies
    except Exception:
        body = None
    return core.RequestInfo(str(req.url), req.headers.get("content-type"), body)


def _body_json(response: Any) -> Any:
    try:
        content = response.content  # already read for non-streamed sends
        if not content.lstrip().startswith(b"{"):
            return None
        if not any(k in content for k in (b'"next_cursor"', b'"nextPageToken"', b'"next"')):
            return None
        return json.loads(content)
    except Exception:
        return None


def _before(ledger: core.Ledger, request: Any, status: int) -> None:
    try:
        ledger.observe(_request_info(request), status)
    except Exception:
        pass


def _after(ledger: core.Ledger, request: Any, response: Any, streamed: bool) -> None:
    try:
        final = response.request
        if str(final.url) != str(request.url):  # redirect followed inside send()
            ledger.observe(_request_info(final), response.status_code)
        body = None if streamed else _body_json(response)
        exempt = core.partial_active()
        for c in detect(str(final.url), response.status_code, response.headers, body):
            ledger.issue(c, exempt)
    except Exception:
        pass


def _wrap_sync(orig: Any) -> Any:
    @functools.wraps(orig)
    def send(self: Any, request: Any, *args: Any, **kwargs: Any) -> Any:
        ledger = core.current()
        if ledger is None:
            return orig(self, request, *args, **kwargs)
        response = orig(self, request, *args, **kwargs)
        _before(ledger, request, response.status_code)
        _after(ledger, request, response, bool(kwargs.get("stream", False)))
        return response

    return send


def _wrap_async(orig: Any) -> Any:
    @functools.wraps(orig)
    async def send(self: Any, request: Any, *args: Any, **kwargs: Any) -> Any:
        ledger = core.current()
        if ledger is None:
            return await orig(self, request, *args, **kwargs)
        response = await orig(self, request, *args, **kwargs)
        _before(ledger, request, response.status_code)
        _after(ledger, request, response, bool(kwargs.get("stream", False)))
        return response

    return send


def install() -> bool:
    """Patch httpx. Returns True if newly installed, False if already installed or no httpx."""
    if _orig:
        return False
    try:
        import httpx
    except ImportError:
        return False
    _orig["sync"] = httpx.Client.send
    _orig["async"] = httpx.AsyncClient.send
    httpx.Client.send = _wrap_sync(_orig["sync"])  # type: ignore[method-assign]
    httpx.AsyncClient.send = _wrap_async(_orig["async"])  # type: ignore[method-assign]
    return True


def uninstall() -> None:
    if not _orig:
        return
    import httpx

    httpx.Client.send = _orig["sync"]  # type: ignore[method-assign]
    httpx.AsyncClient.send = _orig["async"]  # type: ignore[method-assign]
    _orig.clear()
