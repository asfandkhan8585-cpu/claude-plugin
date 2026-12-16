"""DocLite MCP server (low-level Server, per the PRD): list_documents, search_document, get_section."""
import asyncio
import json
import os
import uuid
from contextlib import asynccontextmanager

import mcp.types as t
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.settings import AuthSettings
from mcp.server.lowlevel import Server
from mcp.shared.exceptions import MCPError

from doclite.convert_tool import FILES, NAME as CONVERT, TOOL as CONVERT_TOOL, Converter
from doclite.store import Store

RO = t.ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False)
DOC_ID = {"type": "string", "description": "doc_id from list_documents or convert_document"}


def _tool(name, title, description, props, required):
    schema = {"type": "object", "properties": props, "required": required}
    return t.Tool(name=name, title=title, description=description, input_schema=schema, annotations=RO)


TOOLS = [
    _tool("list_documents", "List my documents", "List the user's converted documents (name, pages, date, doc_id).", {}, []),
    _tool(
        "search_document", "Search a document",
        "Return the sections of a converted document that best match a query, with headings and page numbers. "
        "Cheaper than re-reading the whole document.",
        {"doc_id": DOC_ID, "query": {"type": "string"}, "max_chars": {"type": "integer", "minimum": 500, "default": 6000}},
        ["doc_id", "query"],
    ),
    _tool(
        "get_section", "Get a section",
        "Return one section of a converted document, by heading text or by page range.",
        {"doc_id": DOC_ID, "heading": {"type": "string"},
         "page_start": {"type": "integer", "minimum": 1}, "page_end": {"type": "integer", "minimum": 1}},
        ["doc_id"],
    ),
]


def _fmt(r: dict) -> str:
    pages = f"p.{r['page_start']}" if r["page_start"] == r["page_end"] else f"pp.{r['page_start']}-{r['page_end']}"
    return f"[{r['heading'] or '(untitled)'} · {pages}]\n{r['markdown']}"


def _pack(rows: list[dict], max_chars: int) -> str:
    out, used = [], 0
    for r in rows:
        text = _fmt(r)
        if out and used + len(text) > max_chars:
            break
        out.append(text[:max_chars])  # a single oversize section is cut rather than dropped
        used += len(text)
    cut = len(rows) - len(out)
    return "\n\n---\n\n".join(out) + (f"\n\n({cut} more matching sections; narrow the query or raise max_chars)" if cut else "")


def _ok(text: str) -> t.CallToolResult:
    return t.CallToolResult(content=[t.TextContent(type="text", text=text)])


def _err(text: str) -> t.CallToolResult:
    return t.CallToolResult(content=[t.TextContent(type="text", text=text)], is_error=True)


async def _missing(store, user, doc_id):
    status = await store.doc_status(user, doc_id)
    if status is None:
        return _err("Document not found.")
    if status == "processing":
        return _ok("This document is still being converted. Try again in a minute.")


def build_server(store: Store, files: Converter | None = None) -> Server:
    async def list_tools(ctx, params):
        token = get_access_token()
        show = files is not None and token is not None and files.visible(token.subject or "")
        return t.ListToolsResult(tools=TOOLS + ([CONVERT_TOOL] if show else []), ttl_ms=0, cache_scope="private")

    async def call_tool(ctx, params: t.CallToolRequestParams):
        token = get_access_token()
        if token is None or not token.subject:  # the auth middleware already rejects this; belt and braces
            return _err("Not signed in to DocLite.")
        user, a = token.subject, params.arguments or {}
        try:
            if params.name == "list_documents":
                docs = await store.list_documents(user)
                for d in docs:
                    d["created_at"] = d["created_at"].date().isoformat()
                return _ok(json.dumps(docs) if docs else "No documents yet.")
            if params.name == CONVERT and files is not None and files.visible(user):
                return await files.call(user, a, params.request_state, params.meta)
            if params.name not in ("search_document", "get_section"):
                return _err(f"Unknown tool {params.name}.")
            try:
                doc_id = str(uuid.UUID(str(a.get("doc_id"))))
            except ValueError:
                return _err("doc_id must be a document id from list_documents.")
            if params.name == "search_document":
                query = str(a.get("query") or "").strip()
                if not query:
                    return _err("query is required.")
                rows = await store.search(user, doc_id, query)
                if not rows and (miss := await _missing(store, user, doc_id)):
                    return miss
                return _ok(_pack(rows, int(a.get("max_chars") or 6000)) if rows else "No matching sections.")
            if a.get("heading"):
                rows = await store.sections_by_heading(user, doc_id, str(a["heading"]))
            elif a.get("page_start"):
                first = int(a["page_start"])
                rows = await store.sections_by_pages(user, doc_id, first, int(a.get("page_end") or first))
            else:
                return _err("Give a heading, or page_start (and optionally page_end).")
            if not rows and (miss := await _missing(store, user, doc_id)):
                return miss
            return _ok(_pack(rows, 40_000) if rows else "No section matches.")
        except MCPError:
            raise  # protocol errors (-32021, -32602) must reach the client as errors
        except Exception:  # never leak SQL or stack text to the model
            return _err("DocLite could not complete this request.")

    return Server("doclite", on_list_tools=list_tools, on_call_tool=call_tool)


async def _sweep(files: Converter):
    while True:
        try:
            await files.cleanup()
        except Exception:
            pass  # try again next hour
        await asyncio.sleep(3600)


def build_app(store: Store, verifier, public_url: str, issuer: str, files: Converter | None = None):
    server = build_server(store, files)
    if files is not None:
        server.extensions[FILES] = {"upload": {}}  # answered the same for every user in server/discover
    auth = AuthSettings(issuer_url=issuer, resource_server_url=public_url, validate_token_resource=True)
    app = server.streamable_http_app(
        json_response=True, auth=auth, token_verifier=verifier, host=public_url.split("//")[1].split("/")[0],
    )
    inner = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(a):
        await store.open()
        sweeper = asyncio.create_task(_sweep(files)) if files else None
        try:
            async with inner(a):
                yield
        finally:
            if sweeper:
                sweeper.cancel()
            await store.close()

    app.router.lifespan_context = lifespan
    return app


def app_from_env():
    from doclite.auth import JwtVerifier

    e = os.environ
    from doclite.blobs import blobs_from_env

    verifier = JwtVerifier(e["OIDC_ISSUER"], e["PUBLIC_URL"], e["OIDC_JWKS_URL"])
    store = Store(e["DATABASE_URL"])
    files = Converter(
        store, blobs_from_env(), launch=e.get("LAUNCH") == "1",
        allowed_users=[u for u in e.get("ALLOWED_TEST_USERS", "").split(",") if u],
    )
    return build_app(store, verifier, e["PUBLIC_URL"], e["OIDC_ISSUER"], files)
