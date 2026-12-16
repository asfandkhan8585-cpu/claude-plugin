"""End to end over HTTP with a real MCP client; a fake store stands in for Postgres, a fake verifier for the IdP."""
import datetime
import json

import httpx
import pytest
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.server.auth.provider import AccessToken

from doclite.server import build_app

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


DOC = "11111111-1111-1111-1111-111111111111"
ROW = dict(idx=0, heading="Results", level=1, page_start=2, page_end=3, markdown="# Results\nrevenue grew")


class FakeStore:
    async def open(self): ...
    async def close(self): ...
    async def list_documents(self, u):
        return [dict(doc_id=DOC, name="a.pdf", pages=5, created_at=datetime.datetime(2026, 12, 1))] if u == "alice" else []
    async def doc_status(self, u, d): return "ready" if (u == "alice" and d == DOC) else None
    async def search(self, u, d, q): return [ROW] if self.has_doc(u, d) and "revenue" in q else []
    async def sections_by_heading(self, u, d, h): return [ROW] if self.has_doc(u, d) and h == "Results" else []
    async def sections_by_pages(self, u, d, a, b): return [ROW] if self.has_doc(u, d) and a <= 3 else []
    def has_doc(self, u, d): return u == "alice" and d == DOC


class FakeVerifier:
    async def verify_token(self, token):
        if token in ("alice", "bob"):
            return AccessToken(token=token, client_id="c", scopes=[], subject=token, resource="http://test/mcp")
        return None


async def call(token, name, args=None):
    app = build_app(FakeStore(), FakeVerifier(), "http://test/mcp", "http://idp")
    async with app.router.lifespan_context(app):
        http = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test", headers={"Authorization": f"Bearer {token}"}
        )
        async with streamable_http_client("http://test/mcp", http_client=http) as (r, w, *_):
            async with ClientSession(r, w) as s:
                await s.initialize()
                res = await s.call_tool(name, args or {})
                return res.is_error, res.content[0].text


async def test_no_token_is_401():
    app = build_app(FakeStore(), FakeVerifier(), "http://test/mcp", "http://idp")
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
            assert (await c.post("/mcp", json={})).status_code == 401
            assert (await c.post("/mcp", json={}, headers={"Authorization": "Bearer bad"})).status_code == 401


async def test_list_search_get():
    err, text = await call("alice", "list_documents")
    assert not err and json.loads(text)[0]["doc_id"] == DOC
    err, text = await call("alice", "search_document", {"doc_id": DOC, "query": "revenue"})
    assert not err and "Results · pp.2-3" in text
    err, text = await call("alice", "get_section", {"doc_id": DOC, "heading": "Results"})
    assert not err and "revenue grew" in text
    err, text = await call("alice", "get_section", {"doc_id": DOC, "page_start": 2})
    assert not err and "revenue grew" in text


async def test_other_user_and_bad_input():
    assert (await call("bob", "list_documents")) == (False, "No documents yet.")
    assert (await call("bob", "search_document", {"doc_id": DOC, "query": "revenue"})) == (True, "Document not found.")
    assert (await call("alice", "get_section", {"doc_id": "nope", "heading": "x"}))[0]
    assert (await call("alice", "get_section", {"doc_id": DOC}))[0]
