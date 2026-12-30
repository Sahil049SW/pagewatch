"""Class-level patch of httpx.Client.send / AsyncClient.send. httpx is imported lazily."""
from __future__ import annotations

import functools
import json
import threading
import warnings
from typing import Any

from . import core
from .detectors import detect

_orig: dict[str, Any] = {}
_count = 0
_lock = threading.Lock()


def is_installed() -> bool:
    with _lock:
        return _count > 0


def _request_info(req: Any) -> core.RequestInfo:
    try:
        body = req.content  # raises RequestNotRead for streamed bodies
    except Exception:
        body = None
    return core.RequestInfo(str(req.url), req.headers.get("content-type"), body)


def _body_json(response: Any) -> Any:
    try:
        content = response.content  # already read for non-streamed sends
        text = content.decode(json.detect_encoding(content), "surrogatepass")
        if not text.lstrip().startswith("{"):
            return None
        keys = ('"next_cursor"', '"nextPageToken"', '"next"')
        if not any(k in text for k in keys) and "\\u" not in text:
            return None
        return json.loads(text)
    except Exception:
        return None


def _before(ledger: core.Ledger, request: Any, status: int) -> None:
    try:
        ledger.observe(_request_info(request), status)
    except Exception as e:
        ledger.error(e)


def _after(ledger: core.Ledger, request: Any, response: Any, streamed: bool) -> None:
    try:
        final = response.request
        if str(final.url) != str(request.url):  # redirect followed inside send()
            ledger.observe(_request_info(final), response.status_code)
        body = None
        if not streamed and 200 <= response.status_code < 300:
            body = _body_json(response)
        exempt = core.partial_active()
        for c in detect(str(final.url), response.status_code, response.headers, body):
            ledger.issue(c, exempt)
    except Exception as e:
        ledger.error(e)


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
    """Patch httpx. Returns True if newly installed, False if already installed or no httpx.

    Every install() call, including one that returns False, must be paired with
    exactly one uninstall().
    """
    global _count
    with _lock:
        try:
            import httpx
        except ImportError:
            warnings.warn(
                "pagewatch: httpx is not installed; nothing is being watched",
                stacklevel=2,
            )
            return False
        newly_installed = _count == 0
        if newly_installed:
            _orig["sync"] = httpx.Client.send
            _orig["async"] = httpx.AsyncClient.send
            _orig["sync_wrapper"] = _wrap_sync(_orig["sync"])
            _orig["async_wrapper"] = _wrap_async(_orig["async"])
            httpx.Client.send = _orig["sync_wrapper"]  # type: ignore[method-assign]
            httpx.AsyncClient.send = _orig["async_wrapper"]  # type: ignore[method-assign]
        _count += 1
        return newly_installed


def uninstall() -> None:
    global _count
    with _lock:
        if _count == 0:
            return
        _count -= 1
        if _count:
            return
        import httpx

        if httpx.Client.send is _orig["sync_wrapper"]:
            httpx.Client.send = _orig["sync"]  # type: ignore[method-assign]
        if httpx.AsyncClient.send is _orig["async_wrapper"]:
            httpx.AsyncClient.send = _orig["async"]  # type: ignore[method-assign]
        _orig.clear()
