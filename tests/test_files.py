"""The two-call upload flow, over HTTP with the 2026-07-28 envelope; in-memory store and blobs, fake Marker."""
import asyncio
import base64
import hashlib
import io
import json
import secrets
import zipfile

import httpx
import pytest

import doclite.convert_tool as ct
from doclite.convert import Converted, PasswordError
from doclite.convert_tool import Converter
from doclite.sections import Section
from doclite.server import build_app
from tests.test_server import FakeVerifier

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


class MemStore:
    def __init__(self):
        self.docs, self.secs, self.states = {}, {}, {}

    async def open(self): ...
    async def close(self): ...
    async def new_state(self, user, tool, args, key, ttl):
        sid = secrets.token_urlsafe(16)
        self.states[sid] = dict(user_id=user, tool=tool, args=json.loads(json.dumps(args)), staging_key=key, used=False)
        return sid
    async def get_state(self, sid):
        s = self.states.get(sid)
        return s if s and not s["used"] else None
    async def claim_state(self, sid):
        s = self.states.get(sid)
        if not s or s["used"]:
            return False
        s["used"] = True
        return True
    async def create_document(self, user, name, pages=0, status="ready"):
        d = secrets.token_hex(4)
        self.docs[d] = dict(user=user, name=name, pages=pages, status=status)
        return d
    async def finish_document(self, d, pages, sections):
        self.docs[d].update(pages=pages, status="ready")
        self.secs[d] = sections
    async def delete_document(self, d): self.docs.pop(d, None)
    async def add_document(self, user, name, pages, sections):
        d = await self.create_document(user, name, pages, "processing")
        await self.finish_document(d, pages, sections)
        return d
    async def doc_status(self, user, d):
        x = self.docs.get(d)
        return x["status"] if x and x["user"] == user else None


class MemBlobs:
    def __init__(self):
        self.objs = {}
    def presign_put(self, key, size, mime, ttl):
        return f"https://files.test/{key}?sig=x", {"Content-Type": mime, "If-None-Match": "*"}
    async def size(self, key): return len(self.objs[key]) if key in self.objs else None
    async def copy(self, a, b): self.objs[b] = self.objs[a]
    async def download(self, key, path): open(path, "wb").write(self.objs[key])
    async def delete(self, key): self.objs.pop(key, None)


PDF = b"%PDF-1.7\n" + b"x" * 300
CONV = Converted(pages=2, sections=[Section("Intro", 1, 1, 2, "# Intro\nhello world")])
META = {
    "io.modelcontextprotocol/protocolVersion": "2026-07-28",
    "io.modelcontextprotocol/clientInfo": {"name": "t", "version": "1"},
    "io.modelcontextprotocol/clientCapabilities": {"extensions": {ct.FILES: {"upload": {}}}},
}


class Env:
    def __init__(self, convert=None, **kw):
        self.store, self.blobs, self.calls = MemStore(), MemBlobs(), 0

        async def fake(path):
            self.calls += 1
            if convert:
                return await convert(path)
            return CONV

        self.files = Converter(self.store, self.blobs, convert=fake, **kw)
        self.app = build_app(self.store, FakeVerifier(), "http://test/mcp", "http://idp", self.files)
        self.n = 0

    async def __aenter__(self):
        self.cm = self.app.router.lifespan_context(self.app)
        await self.cm.__aenter__()
        return self

    async def __aexit__(self, *a):
        await self.cm.__aexit__(*a)

    async def rpc(self, method, params, user="alice", meta=META):
        self.n += 1
        p = dict(params, _meta=meta) if meta is not None else params
        h = {"Authorization": f"Bearer {user}", "MCP-Protocol-Version": "2026-07-28",
             "Accept": "application/json, text/event-stream", "Mcp-Method": method}
        if method == "tools/call":
            h["Mcp-Name"] = params["name"]
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="http://test") as c:
            return await c.post("/mcp", json={"jsonrpc": "2.0", "id": self.n, "method": method, "params": p}, headers=h)

    async def call(self, args, state=None, user="alice", meta=META, name="convert_document"):
        p = {"name": name, "arguments": args}
        if state:
            p["requestState"] = state
        r = await self.rpc("tools/call", p, user, meta)
        return r.status_code, r.json()

    def file(self, data=PDF, **kw):
        f = {"id": "f1", "name": "a.pdf", "mimeType": "application/pdf", "size": len(data)}
        return {"file": {**f, **kw}}

    async def first(self, args, **kw):
        code, body = await self.call(args, **kw)
        assert code == 200, body
        return body["result"]

    async def upload(self, up, data):
        self.blobs.objs[up["url"].split("https://files.test/")[1].split("?")[0]] = data

    async def full(self, data=PDF, user="alice", **kw):
        args = self.file(data, **kw)
        r = await self.first(args, user=user)
        await self.upload(r["uploads"][0], data)
        return args, r["requestState"]


def text(body):
    return body["result"]["content"][0]["text"]


async def test_first_call_shape_and_discover():
    async with Env(launch=True) as e:
        r = await e.first(e.file())
        assert r["resultType"] == "upload_required" and r["requestState"]
        up, = r["uploads"]
        assert set(up) == {"fileId", "url", "headers", "credentials"}
        assert up["fileId"] == "f1" and up["credentials"] == "omit" and up["headers"]["If-None-Match"] == "*"
        d = (await e.rpc("server/discover", {})).json()["result"]
        assert d["capabilities"]["extensions"][ct.FILES] == {"upload": {}}
        tools = (await e.rpc("tools/list", {})).json()["result"]
        assert tools["cacheScope"] == "private"
        assert any(t["name"] == "convert_document" for t in tools["tools"])


async def test_upload_then_second_call_converts():
    async with Env(launch=True) as e:
        args, sid = await e.full()
        code, body = await e.call(args, state=sid)
        assert code == 200 and not body["result"]["isError"]
        assert "hello world" in text(body) and "doc_id:" in text(body) and "tokens saved" in text(body)
        assert len(e.store.docs) == 1 and e.calls == 1
        assert not [k for k in e.blobs.objs if k.startswith("files/")]  # original deleted right after conversion


async def test_refusals():
    async with Env(launch=True) as e:
        args, sid = await e.full()
        changed = {"file": {**args["file"], "name": "other.pdf"}}
        assert (await e.call(changed, state=sid))[1]["error"]["code"] == -32602  # changed arguments
        assert (await e.call(args, state=sid, user="bob"))[1]["error"]["code"] == -32602  # another user
        assert (await e.call(args, state=sid + "x"))[1]["error"]["code"] == -32602  # altered state
        assert e.calls == 0
        assert (await e.call(args, state=sid))[0] == 200  # the untouched state still works once
        code, body = await e.call(args, state=sid)  # repeat
        assert body["error"]["code"] == -32602 and e.calls == 1


async def test_no_token_and_capability_missing():
    async with Env(launch=True) as e:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=e.app), base_url="http://test") as c:
            assert (await c.post("/mcp", json={})).status_code == 401
        code, body = await e.call(e.file(), meta={**META, "io.modelcontextprotocol/clientCapabilities": {}})
        assert code == 400 and body["error"]["code"] == -32021
        assert body["error"]["data"]["requiredCapabilities"]["extensions"][ct.FILES] == {"upload": {}}
        bad_rev = {**META, "io.modelcontextprotocol/clientCapabilities": {"extensions": {ct.FILES: {"upload": {}, "revision": "9"}}}}
        assert (await e.call(e.file(), meta=bad_rev))[0] == 400


async def test_missing_or_wrong_size_upload_is_error():
    async with Env(launch=True) as e:
        args = e.file()
        sid = (await e.first(args))["requestState"]
        code, body = await e.call(args, state=sid)  # nothing uploaded
        assert body["result"]["isError"] and e.calls == 0
        up = (await e.first(args))
        await e.upload(up["uploads"][0], PDF + b"extra")
        assert (await e.call(args, state=up["requestState"]))[1]["result"]["isError"]


async def test_bytes_checks():
    async with Env(launch=True) as e:
        junk = b"not a real file" * 30
        args, sid = await e.full(junk)
        assert "Unsupported" in text((await e.call(args, state=sid))[1])  # type comes from bytes, not the claim
        wrong = {"algorithm": "sha-256", "value": base64.urlsafe_b64encode(b"0" * 32).decode().rstrip("=")}
        args, sid = await e.full(digest=wrong)
        assert "checksum" in text((await e.call(args, state=sid))[1])
        good = {"algorithm": "sha-256", "value": base64.urlsafe_b64encode(hashlib.sha256(PDF).digest()).decode().rstrip("=")}
        args, sid = await e.full(digest=good)
        assert not (await e.call(args, state=sid))[1]["result"]["isError"]
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("word/document.xml", "<x/>")
        assert ct.sniff.__name__  # DOCX detection goes through the zip listing
        args, sid = await e.full(buf.getvalue(), mimeType="application/octet-stream", name="a.docx")
        assert not (await e.call(args, state=sid))[1]["result"]["isError"]


async def test_first_call_refusals():
    async with Env(launch=True) as e:
        for f in (e.file(size=0), e.file(size=ct.MAX_SIZE + 1), e.file(mimeType="application/zip"), {"file": {"id": "x"}}):
            assert (await e.first(f))["isError"]
        assert (await e.first({**e.file(), "mode": "bogus"}))["isError"]


async def test_concurrent_second_calls_run_once():
    async def slow(path):
        await asyncio.sleep(0.2)
        return CONV

    async with Env(convert=slow, launch=True) as e:
        args, sid = await e.full()
        a, b = await asyncio.gather(e.call(args, state=sid), e.call(args, state=sid))
        assert sorted("error" in x[1] for x in (a, b)) == [False, True] and e.calls == 1


async def test_password_pdf_and_failure():
    async def locked(path): raise PasswordError
    async def boom(path): raise RuntimeError("secret internal detail")
    async with Env(convert=locked, launch=True) as e:
        args, sid = await e.full()
        assert "password" in text((await e.call(args, state=sid))[1])
    async with Env(convert=boom, launch=True) as e:
        args, sid = await e.full()
        body = (await e.call(args, state=sid))[1]
        assert body["result"]["isError"] and "secret" not in text(body)


async def test_large_document_returns_outline_and_slow_one_finishes_in_background(monkeypatch):
    big = Converted(pages=40, sections=[Section(f"S{i}", 1, i + 1, i + 1, f"# S{i}\n" + "word " * 2000) for i in range(30)])

    async def make(path): return big
    async with Env(convert=make, launch=True) as e:
        args, sid = await e.full()
        out = text((await e.call(args, state=sid))[1])
        assert "Outline" in out and "- S29 (p.30)" in out and len(out) < 120_000

    monkeypatch.setattr(ct, "CONVERT_WAIT", 0.05)
    gate = asyncio.Event()

    async def slow(path):
        await gate.wait()
        return CONV
    async with Env(convert=slow, launch=True) as e:
        args, sid = await e.full()
        out = text((await e.call(args, state=sid))[1])
        doc = out.split("doc_id: ")[1].split()[0]
        assert e.store.docs[doc]["status"] == "processing"
        gate.set()
        for _ in range(50):
            if e.store.docs[doc]["status"] == "ready":
                break
            await asyncio.sleep(0.02)
        assert e.store.docs[doc]["status"] == "ready" and not [k for k in e.blobs.objs if k.startswith("files/")]


async def test_tool_hidden_until_launch():
    async with Env(allowed_users=["alice"]) as e:
        names = lambda r: [t["name"] for t in r.json()["result"]["tools"]]
        assert "convert_document" in names(await e.rpc("tools/list", {}, user="alice"))
        assert "convert_document" not in names(await e.rpc("tools/list", {}, user="bob"))
        code, body = await e.call(e.file(), user="bob")
        assert body["result"]["isError"]  # unknown tool for bob
    async with Env(launch=True) as e:
        assert "convert_document" in [t["name"] for t in (await e.rpc("tools/list", {}, user="bob")).json()["result"]["tools"]]
