"""Mock CRM: 250 contacts, page size capped at 100. Two pagination styles."""
import base64

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

TOTAL = 250
PAGE_SIZE = 100
CONTACTS = [{"id": i, "name": f"Contact {i}"} for i in range(1, TOTAL + 1)]

app = FastAPI()


def _encode(offset: int) -> str:
    return base64.urlsafe_b64encode(f"off:{offset}".encode()).decode()


def _decode(cursor: str | None) -> int:
    return int(base64.urlsafe_b64decode(cursor).decode().split(":")[1]) if cursor else 0


def _page(limit: int, cursor: str | None):
    start = _decode(cursor)
    end = start + min(limit, PAGE_SIZE)
    return CONTACTS[start:end], (_encode(end) if end < TOTAL else None)


@app.get("/contacts")
def contacts(limit: int = PAGE_SIZE, cursor: str | None = None):
    """v1: cursor in the JSON body."""
    data, nxt = _page(limit, cursor)
    return {"data": data, "next_cursor": nxt}


@app.get("/v2/contacts")
def contacts_v2(request: Request, limit: int = PAGE_SIZE, cursor: str | None = None):
    """v2: cursor in a Link header."""
    data, nxt = _page(limit, cursor)
    headers = {}
    if nxt:
        headers["Link"] = f'<{request.url.include_query_params(cursor=nxt)}>; rel="next"'
    return JSONResponse({"data": data}, headers=headers)
