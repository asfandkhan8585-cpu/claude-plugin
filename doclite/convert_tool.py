"""convert_document: the two-call file-transfer flow of Claude's `io.modelcontextprotocol/files` extension."""
import asyncio
import base64
import hashlib
import os
import secrets
import shutil
import tempfile
import zipfile
from concurrent.futures import ProcessPoolExecutor

import mcp.types as t
from mcp.shared.exceptions import MCPError

from doclite.convert import Converted, PasswordError, convert_file

FILES = "io.modelcontextprotocol/files"
NAME = "convert_document"
MAX_SIZE = 52_428_800
WHOLE_CHARS = 40_000  # bigger documents come back as an outline + first sections
STATE_TTL, URL_TTL = 3600, 1500  # requestState ~1 h; upload URL >= 20 min and shorter than the state
CONVERT_WAIT = 45  # seconds before we answer "still converting" (the platform limit is 60)

PDF, DOCX, PPTX, XLSX = "application/pdf", *(
    f"application/vnd.openxmlformats-officedocument.{k}" for k in (
        "wordprocessingml.document", "presentationml.presentation", "spreadsheetml.sheet")
)
EXT = {PDF: ".pdf", DOCX: ".docx", PPTX: ".pptx", XLSX: ".xlsx", "text/html": ".html", "image/png": ".png", "image/jpeg": ".jpg"}
OFFICE = {"word/document.xml": DOCX, "ppt/presentation.xml": PPTX, "xl/workbook.xml": XLSX}

TOOL = t.Tool(
    name=NAME, title="Convert a document to Markdown",
    description=(
        "Convert an attached PDF, Word, PowerPoint, Excel, HTML or image file (max 50 MB) to Markdown, with OCR for scans. "
        "Small files come back whole; large ones return an outline, a doc_id and the first sections, and the rest "
        "is read with search_document or get_section."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "file": {
                "type": "object",
                "description": "A PDF, DOCX, PPTX, XLSX, HTML, PNG or JPEG file of up to 50 MB.",
                "x-mcp-file": {"accept": list(EXT), "maxSize": MAX_SIZE},
                "properties": {
                    "id": {"type": "string", "minLength": 1, "maxLength": 128},
                    "name": {"type": "string"},
                    "mimeType": {"type": "string"},
                    "size": {"type": "integer", "minimum": 0},
                    "digest": {
                        "type": "object",
                        "properties": {"algorithm": {"const": "sha-256"}, "value": {"type": "string"}},
                        "required": ["algorithm", "value"],
                    },
                },
                "required": ["id", "mimeType", "size"],
            },
            "mode": {"type": "string", "enum": ["full", "outline"], "description": "Force the whole Markdown or only an outline."},
        },
        "required": ["file"],
    },
    annotations=t.ToolAnnotations(title="Convert a document to Markdown", readOnlyHint=False, destructiveHint=False),
)


class UploadRequired(t.CallToolResult):
    result_type: str = "upload_required"
    uploads: list[dict]
    request_state: str


def _ok(text: str) -> t.CallToolResult:
    return t.CallToolResult(content=[t.TextContent(type="text", text=text)])


def _err(text: str) -> t.CallToolResult:
    return t.CallToolResult(content=[t.TextContent(type="text", text=text)], is_error=True)


def _bad_state() -> MCPError:
    return MCPError(-32602, "This upload request is invalid, expired or already used. Start again.")


def sniff(path: str) -> str | None:
    """File type from the bytes, never from the name or the client's claim."""
    with open(path, "rb") as f:
        head = f.read(2048)
    if head.startswith(b"%PDF-"):
        return PDF
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as z:
            names = set(z.namelist())
        return next((m for n, m in OFFICE.items() if n in names), None)
    low = head.lstrip().lower()
    if low.startswith(b"<!doctype html") or b"<html" in low[:1024]:
        return "text/html"
    return None


def _digest_ok(path: str, digest: dict) -> bool:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    want = str(digest.get("value", ""))
    b64 = base64.urlsafe_b64encode(h.digest()).rstrip(b"=").decode()
    return digest.get("algorithm") == "sha-256" and want.rstrip("=") in (b64, h.hexdigest())


def upload_declared(meta) -> bool:
    """Did this request declare the upload capability? An unknown `revision` counts as not declared."""
    ext = ((meta or {}).get("io.modelcontextprotocol/clientCapabilities") or {}).get("extensions") or {}
    s = ext.get(FILES)
    return isinstance(s, dict) and "upload" in s and "revision" not in s


class PoolConvert:
    """Marker in worker processes, so tool calls keep answering while a conversion runs."""

    def __init__(self, workers: int = 2):
        self.pool = ProcessPoolExecutor(workers)

    async def __call__(self, path: str) -> Converted:
        return await asyncio.get_running_loop().run_in_executor(self.pool, convert_file, path)


def _outline(c: Converted, limit: int = 300) -> str:
    lines = [
        f"{'  ' * max(s.level - 1, 0)}- {s.heading} (p.{s.page_start}{'' if s.page_start == s.page_end else f'-{s.page_end}'})"
        for s in c.sections if s.heading
    ]
    return "\n".join(lines[:limit]) + (f"\n- ... {len(lines) - limit} more headings" if len(lines) > limit else "")


class Converter:
    def __init__(self, store, blobs, convert=None, launch: bool = False, allowed_users=()):
        self.store, self.blobs = store, blobs
        self.convert = convert or PoolConvert(int(os.environ.get("CONVERT_WORKERS", 2)))
        self.launch, self.allowed = launch, set(allowed_users)
        self._bg: set[asyncio.Task] = set()

    def visible(self, user: str) -> bool:
        return self.launch or user in self.allowed

    async def call(self, user: str, args: dict, state: str | None, meta) -> t.CallToolResult:
        f = args.get("file")
        if not isinstance(f, dict):
            return _err("file is required.")
        if state:
            return await self._second(user, args, state)
        return await self._first(user, args, f, meta)

    async def _first(self, user, args, f, meta):
        size, mime, fid = f.get("size"), f.get("mimeType"), f.get("id")
        if not (isinstance(fid, str) and 0 < len(fid) <= 128 and isinstance(size, int) and not isinstance(size, bool)
                and size >= 0 and isinstance(mime, str)):
            return _err("The file description is invalid.")
        if size > 0 and "data" not in f and not upload_declared(meta):
            raise MCPError(
                -32021, "This app can't send files to this connector, so the tool didn't run.",
                {"requiredCapabilities": {"extensions": {FILES: {"upload": {}}}}},
            )
        if "data" in f:
            return _err("Inline file data isn't supported; please send the file as an upload.")
        if size == 0:
            return _err("The file is empty.")
        if size > MAX_SIZE:
            return _err("The file is larger than the 50 MB limit.")
        if mime not in EXT and mime != "application/octet-stream":
            return _err("Unsupported file type. DocLite reads PDF, Word, PowerPoint, Excel, HTML and PNG/JPEG files.")
        if args.get("mode") not in (None, "full", "outline"):
            return _err("mode must be 'full' or 'outline'.")
        key = "staging/" + secrets.token_urlsafe(24)
        url, headers = self.blobs.presign_put(key, size, mime, URL_TTL)
        sid = await self.store.new_state(user, NAME, args, key, STATE_TTL)
        return UploadRequired(
            content=[t.TextContent(type="text", text="Waiting for the file upload.")],
            uploads=[{"fileId": fid, "url": url, "headers": headers, "credentials": "omit"}],
            request_state=sid,
        )

    async def _second(self, user, args, sid):
        st = await self.store.get_state(sid)
        if not st or st["user_id"] != user or st["tool"] != NAME or st["args"] != args:
            raise _bad_state()
        f, key = args["file"], "files/" + secrets.token_urlsafe(24)
        tmp = tempfile.mkdtemp(prefix="doclite-")
        keep = False  # True once a background task owns the original and the temp dir
        try:
            if await self.blobs.size(st["staging_key"]) != f["size"]:
                return _err("The upload didn't arrive complete. Please try again.")
            await self.blobs.copy(st["staging_key"], key)  # the upload URL can no longer change these bytes
            if await self.blobs.size(key) != f["size"]:
                return _err("The upload didn't arrive complete. Please try again.")
            path = os.path.join(tmp, "upload")
            await self.blobs.download(key, path)
            kind = sniff(path)
            if kind is None:
                return _err("Unsupported file type. DocLite reads PDF, Word, PowerPoint, Excel, HTML and PNG/JPEG files.")
            if isinstance(f.get("digest"), dict) and not _digest_ok(path, f["digest"]):
                return _err("The uploaded file doesn't match its checksum. Please try again.")
            if not await self.store.claim_state(sid):  # atomic: concurrent repeats lose here
                raise _bad_state()
            os.rename(path, path := path + EXT[kind])  # Marker picks its reader from the suffix
            name = (f.get("name") or "document")[:255]
            fut = asyncio.ensure_future(self.convert(path))
            try:
                conv = await asyncio.wait_for(asyncio.shield(fut), CONVERT_WAIT)
            except TimeoutError:
                doc_id = await self.store.create_document(user, name, 0, "processing")
                task = asyncio.create_task(self._finish_later(fut, doc_id, key, tmp))
                self._bg.add(task)
                task.add_done_callback(self._bg.discard)
                keep = True
                return _ok(
                    f"This document is large and still converting. doc_id: {doc_id}\n"
                    "Try search_document or get_section with this doc_id in a minute."
                )
            except PasswordError:
                return _err("This PDF is password-protected. Remove the password and attach it again.")
            except Exception:
                return _err("DocLite could not convert this file.")
            doc_id = await self.store.add_document(user, name, conv.pages, conv.sections)
            return _ok(self._render(doc_id, conv, args.get("mode")))
        finally:
            if not keep:
                shutil.rmtree(tmp, ignore_errors=True)
                await self._quiet_delete(key)  # the original is deleted right after conversion

    async def _quiet_delete(self, key):
        try:
            await self.blobs.delete(key)
        except Exception:
            pass  # the cleanup job and bucket lifecycle rule catch leftovers

    async def _finish_later(self, fut, doc_id, key, tmp):
        try:
            conv = await fut
            await self.store.finish_document(doc_id, conv.pages, conv.sections)
        except Exception:
            await self.store.delete_document(doc_id)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
            await self._quiet_delete(key)

    @staticmethod
    def _render(doc_id: str, c: Converted, mode: str | None) -> str:
        md = c.markdown
        head = f"doc_id: {doc_id}\npages: {c.pages}"
        saved = c.pages * 3000 - len(md) // 4  # chars/4 ~ tokens; 3,000 tokens/page is Anthropic's upper estimate
        if saved > 0:
            head += f"\n~{saved:,} tokens saved vs the raw PDF"
        if mode == "full" or (mode is None and len(md) <= WHOLE_CHARS):
            cut = len(md) > 200_000  # keep the response far below 1,000,000 bytes
            return f"{head}\n\n{md[:200_000]}" + ("\n\n(cut here; use get_section for the rest)" if cut else "")
        first, used = [], 0
        for s in c.sections:
            if first and used + len(s.markdown) > 20_000:
                break
            first.append(s.markdown[:20_000])
            used += len(s.markdown)
        return (
            f"{head}\n\nThis document is long. Outline:\n{_outline(c)}\n\n"
            "Use search_document or get_section with the doc_id for details. First sections:\n\n" + "\n\n".join(first)
        )

    async def cleanup(self) -> None:
        """Delete staged bytes once their requestState expired, and documents older than 30 days."""
        states = await self.store.expired_states()
        for s in states:
            await self._quiet_delete(s["staging_key"])
        if states:
            await self.store.drop_states([s["id"] for s in states])
        await self.store.purge_documents(30)
