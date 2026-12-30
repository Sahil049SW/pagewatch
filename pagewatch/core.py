"""Ledger, URL/body matching and the global "active ledger" state. No httpx here."""
from __future__ import annotations

import contextlib
import contextvars
import json
import threading
from dataclasses import dataclass, field
from typing import Any, Iterator, Literal
from urllib.parse import parse_qsl, quote, quote_plus, urljoin, urlsplit

Scope = tuple[str, str, str]  # (scheme, netloc, path)
Pairs = frozenset  # frozenset[tuple[str, str]] of decoded query pairs

_DEFAULT_PORTS = {"http": 80, "https": 443}
_MAX_DEPTH = 20
_TOKEN_SHOWN = 100


def normalize_url(url: str, base: str | None = None) -> tuple[Scope, Pairs]:
    """Resolve `url` against `base`, then split into a comparable scope and query pairs.

    Scheme/host are lowercased, default ports and fragments dropped, the query is
    decoded and order-insensitive. Trailing slashes in the path stay significant.
    """
    if base is not None:
        url = urljoin(base, url)
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    host = parts.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    try:
        port = parts.port
    except ValueError:
        port = None
    netloc = host if port is None or _DEFAULT_PORTS.get(scheme) == port else f"{host}:{port}"
    scope = (scheme, netloc, parts.path or "/")
    return scope, frozenset(parse_qsl(parts.query, keep_blank_values=True))


@dataclass(frozen=True)
class Cursor:
    kind: Literal["link", "next", "next_cursor", "nextPageToken"]
    scope: Scope
    token: str | None  # set for token cursors, None for URL cursors
    query: Pairs | None  # set for URL cursors, None for token cursors
    source_url: str  # request that produced it
    target: str  # the token, or the absolute next URL (for messages)


@dataclass
class Entry:
    cursor: Cursor
    issued: int = 0
    followed: int = 0


@dataclass
class RequestInfo:
    url: str
    content_type: str | None = None
    body: bytes | None = None


def _leaves(node: Any, out: set[str], depth: int) -> None:
    if depth > _MAX_DEPTH:
        return
    if isinstance(node, str):
        out.add(node)
    elif isinstance(node, int) and not isinstance(node, bool):
        out.add(str(node))
    elif isinstance(node, dict):
        for v in node.values():
            _leaves(v, out, depth + 1)
    elif isinstance(node, list):
        for v in node:
            _leaves(v, out, depth + 1)


def _body_values(req: RequestInfo, tokens: list[str]) -> set[str]:
    """Exact string leaves of a JSON body, or values of a form body. Else empty."""
    body = req.body

    def token_in_body(t: str) -> bool:
        escaped = json.dumps(t)[1:-1]
        forms = (t, quote_plus(t), quote(t, safe=""), escaped, escaped.replace("/", "\\/"))
        return any(f.encode("utf-8") in body for f in forms)

    if not body or not (b"\\u" in body or any(t and token_in_body(t) for t in tokens)):
        return set()
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError:
        return set()
    out: set[str] = set()
    stripped = text.lstrip()
    if stripped.startswith(("{", "[", '"', "-")) or stripped[:1].isdigit():
        try:
            _leaves(json.loads(text), out, 0)
        except ValueError:
            pass
    elif "x-www-form-urlencoded" in (req.content_type or "").lower():
        out = {v for _, v in parse_qsl(text, keep_blank_values=True)}
    return out


def _key(c: Cursor) -> tuple:
    if c.token is not None:
        return ("tok", c.scope, c.token)
    return ("url", c.scope, c.query)


@dataclass
class Ledger:
    entries: dict[tuple, Entry] = field(default_factory=dict)
    requests_seen: int = 0
    errors: list[str] = field(default_factory=list)
    _lock: Any = field(default_factory=threading.Lock, init=False, repr=False, compare=False)

    def __getstate__(self) -> dict:
        state = self.__dict__.copy()
        state.pop("_lock", None)
        return state

    def __setstate__(self, state: dict) -> None:
        self.__dict__.update(state)
        self._lock = threading.Lock()

    def error(self, exc: BaseException) -> None:
        message = f"{type(exc).__name__}: {exc}"  # str(exc) may run user code
        with self._lock:
            self.errors.append(message)

    def issue(self, c: Cursor, exempt: bool = False) -> None:
        with self._lock:
            e = self.entries.get(_key(c))
            if e is None:
                e = self.entries[_key(c)] = Entry(c)
            if not exempt:
                e.issued += 1

    def observe(self, req: RequestInfo, status: int = 200) -> None:
        with self._lock:
            self.requests_seen += 1
            if not 200 <= status < 300:
                return
            scope, pairs = normalize_url(req.url)
            values: set[str] | None = None
            for e in self.entries.values():
                c = e.cursor
                if e.followed >= e.issued or c.scope != scope:
                    continue
                if c.token is not None:
                    if values is None:
                        tokens = [
                            o.cursor.token for o in self.entries.values()
                            if o.cursor.token is not None
                            and o.followed < o.issued
                            and o.cursor.scope == scope
                        ]
                        values = {v for _, v in pairs} | _body_values(req, tokens)
                    hit = c.token in values
                else:
                    hit = c.query <= pairs  # stored pairs must all be present
                if hit:
                    e.followed += 1

    def _unconsumed(self) -> list[Entry]:
        return [e for e in self.entries.values() if e.followed < e.issued]

    def unconsumed(self) -> list[Entry]:
        with self._lock:
            return self._unconsumed()

    def check(self) -> None:
        with self._lock:
            errors = list(self.errors)
            open_ = self._unconsumed()
        if errors:
            raise AssertionError(
                "pagewatch: internal error(s) while observing requests:\n"
                + "\n".join(f"  - {e}" for e in errors)
            )
        if open_:
            raise UnconsumedCursorError(open_)


def _shorten(s: str) -> str:
    return s if len(s) <= _TOKEN_SHOWN else s[: _TOKEN_SHOWN - 1] + "…"


class UnconsumedCursorError(AssertionError):
    def __init__(self, entries: list[Entry]):
        self.entries = list(entries)
        lines = [
            f"pagewatch: {len(self.entries)} pagination cursor(s) issued but never followed "
            "(wrap intentional early exits in pagewatch.allow_partial()):"
        ]
        for e in self.entries:
            c = e.cursor
            what = "rel=next" if c.kind == "link" else c.kind
            lines.append(f"  - {what} {_shorten(c.target)!r} from {c.source_url}")
        super().__init__("\n".join(lines))


# --- active ledger (module global: threads/tasks started early still record) ---------
_stack: list[Ledger] = []
_stack_lock = threading.Lock()
_owned: contextvars.ContextVar[tuple[tuple[Ledger, object], ...]] = contextvars.ContextVar(
    "pagewatch_owned", default=()
)


def _owner() -> object:
    try:
        import asyncio

        return (threading.get_ident(), asyncio.current_task())
    except RuntimeError:
        return (threading.get_ident(), None)


def _is_active(led: Ledger) -> bool:
    with _stack_lock:
        return any(item is led for item in _stack)


def _own_current() -> Ledger | None:
    for led, _ in reversed(_owned.get()):
        if _is_active(led):
            return led
    return None


def start() -> Ledger:
    led = Ledger()
    with _stack_lock:
        _stack.append(led)
    _owned.set(_owned.get() + ((led, _owner()),))
    return led


def stop() -> Ledger | None:
    owned = _owned.get()
    if not owned or owned[-1][1] != _owner():
        return None
    led = owned[-1][0]
    _owned.set(owned[:-1])
    with _stack_lock:
        for i in range(len(_stack) - 1, -1, -1):
            if _stack[i] is led:
                del _stack[i]
                break
    return led


def current() -> Ledger | None:
    led = _own_current()
    if led is not None:
        return led
    with _stack_lock:
        return _stack[-1] if _stack else None


# --- allow_partial (contextvar; does not cross ThreadPoolExecutor in v0.1) -----------
class _Partial:
    __slots__ = ("active",)

    def __init__(self) -> None:
        self.active = True


_partial: contextvars.ContextVar[_Partial | None] = contextvars.ContextVar("pagewatch_partial", default=None)


def partial_active() -> bool:
    token = _partial.get()
    return bool(token is not None and token.active)


@contextlib.contextmanager
def allow_partial() -> Iterator[None]:
    """Cursors issued inside this block are exempt from the unconsumed check."""
    token = _Partial()
    tok = _partial.set(token)
    try:
        yield
    finally:
        token.active = False
        _partial.reset(tok)


@contextlib.contextmanager
def watch() -> Iterator[Ledger]:
    """Use outside pytest: patch httpx, track cursors, raise on exit if any are open."""
    from . import hooks

    hooks.install()
    led = _own_current()
    owned = led is None
    if led is None:
        led = start()
    try:
        yield led
    finally:
        if owned:
            stop()
        hooks.uninstall()
    if owned:
        led.check()
