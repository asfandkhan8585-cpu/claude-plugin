# Doc to Markdown connector PRD

Dec 16, 2026 · @Asfand

## Overview

The product (working name: **DocLite**) is a hosted Claude connector that turns Word, PDF and PowerPoint files into Markdown on its own server, so Claude reads lean text instead of the raw file. It runs inside Claude itself: the user adds it once from the Connectors Directory, attaches a file, and asks their question. Nothing is installed on the user's computer, and it is not a browser extension.

**Problem.** Claude reads a PDF page as extracted text plus a page image. Anthropic estimates [1,500–3,000 text tokens per page](https://docs.claude.com/en/docs/build-with-claude/pdf-support), and the image adds more on top. Long documents burn through usage limits fast, especially when the user asks several questions. Existing converters (Docling, MarkItDown) need a local install, which non-technical users won't do.

**Solution.** Claude's beta *file transfers for connectors* lets Anthropic's servers send an attached file straight to the connector's storage, without the file passing through the model. DocLite converts it with Marker and returns only the Markdown, or only the sections that answer the question.

## Goals, non-goals and success metrics

**Goals**

- Convert PDF, DOCX and PPTX (plus XLSX, HTML, images) to clean Markdown on DocLite's server, including OCR for scanned pages.
- Work from inside Claude with no local install: add the connector, attach a file, ask.
- Cut the tokens Claude spends per document, and cut them further on follow-up questions by returning only relevant sections.
- Reuse the same backend for a ChatGPT app in phase 2.

**Non-goals (v1)**

- No browser extension, desktop app or standalone chat app.
- No editing or generating documents, and no translation.
- No support for organizations that can't use file transfers (HIPAA settings, zero data retention, customer-managed keys, IP allowlists).

**Success metrics**

| Metric | Target |
| --- | --- |
| Tokens per document vs attaching the raw PDF | At least 40% fewer (to be confirmed in the first test) |
| Conversion time, 20-page digital PDF | Under 5 s on CPU |
| Tool-call response time | Under 60 s for every call (platform limit) |
| Conversion success rate | At least 98% of supported files |
| Text accuracy on a 30-file test set | No missing sections; tables keep their rows and columns |

## Users and user flow

**Target users:** non-technical Claude Pro, Max and Ultra subscribers who work with long documents (students, researchers, consultants, lawyers) and keep hitting usage limits. Secondary: Team and Enterprise users whose owner has turned file transfers on.

**User flow**

1. The user finds DocLite in Claude's Connectors Directory and clicks to add it.
2. They sign in to DocLite (OAuth) once; a free account is created.
3. In a chat they attach a PDF, Word or PowerPoint file and ask, for example: *"Use DocLite to summarise this report"*.
4. Claude asks permission to send the file to DocLite; the user approves.
5. DocLite converts the file and Claude gets back Markdown (or a summary outline plus a document ID for large files).
6. Follow-up questions call `search_document`, which returns only the matching sections instead of the whole file again.
7. The user can reopen past documents later with `list_documents`, without uploading again.

## Architecture: Claude connector file transfers

DocLite is a remote MCP server using Claude's beta file transfers, built on the experimental MCP extension `io.modelcontextprotocol/files` ([Anthropic docs](https://claude.com/docs/connectors/building/files)). Claude calls the tool twice, and the file bytes travel to DocLite's storage in between.

*Diagram: The file reaches DocLite without passing through the model (DocLite architecture · two-call upload flow)*

1. **First call:** Claude sends the file's name, type, size and SHA-256 digest — no bytes.
2. **Upload request:** DocLite replies `resultType: "upload_required"` with a one-time signed upload URL and a `requestState`.
3. **Transfer:** Anthropic's servers `PUT` the file to that URL on DocLite's storage.
4. **Second call:** Claude repeats the call with the same arguments plus `requestState`. DocLite verifies it, checks the stored file, and converts it with Marker.
5. **Result:** DocLite returns Markdown (or an outline + `doc_id`) and saves the sections in Postgres for later `search_document` calls.

If the client doesn't declare the upload capability, the server returns error `-32021` and does not run the tool.

## Functional requirements: MCP tools

The connector exposes four tools. Only `convert_document` takes a file; the others work on documents already converted.

| Tool | Input | Output | Annotations |
| --- | --- | --- | --- |
| `convert_document` | `file` (marked `x-mcp-file`), optional `mode`: `full` or `outline` | Markdown for small files; outline + `doc_id` + first sections for large ones | title, `readOnlyHint: false`, `destructiveHint: false` |
| `search_document` | `doc_id`, `query`, optional `max_chars` | The best-matching sections, with headings and page numbers | read-only |
| `get_section` | `doc_id`, `heading` or page range | That section's Markdown | read-only |
| `list_documents` | none | The user's documents: name, pages, date, `doc_id` | read-only |

**Rules for `convert_document`**

- Accept `application/pdf`, DOCX, PPTX, XLSX, HTML and images; also accept `application/octet-stream` on the first call and check the real type from the bytes on the second.
- Max file size 50 MB (stated in the tool description and enforced on both calls).
- Files up to roughly 40,000 characters of Markdown come back whole. Larger files return an outline (headings + page numbers), a `doc_id` and the first sections, so the result stays well under the 1 MB response limit.
- Store each converted document for 30 days, then delete it; the original file is deleted right after conversion.
- Return errors the user can act on: unsupported type, file too large, password-protected PDF, conversion failed.
- Report the estimated tokens saved in each result (for example *"\~18,000 tokens saved vs the raw PDF"*).

## Conversion engine: Marker

DocLite uses [Marker](https://github.com/datalab-to/marker) (Datalab, version 2) in **fast mode** for all conversion and OCR. One library covers every format and scanned pages, so there is no separate OCR stack.

| Property | Value (Datalab's published figures) |
| --- | --- |
| Runs on | CPU or Apple Silicon, in-process; no GPU or model server |
| Model files | About 18 MB of ONNX weights |
| Speed, fast mode | About 23.6 pages/s; about 57 pages/s with OCR off |
| Accuracy | Balanced mode 76.0% on olmOCR-bench vs MinerU 72.7% and Docling 50.3% |
| Formats | PDF, images, PPTX, DOCX, XLSX, HTML, EPUB, any language |
| Output | Markdown, JSON, HTML or chunks |

**Settings**

- Default: fast mode, OCR only on pages with no text layer.
- Math-heavy documents: switch to balanced mode, since fast mode reads equations from the text layer and loses accuracy.
- No `--use_llm` option in v1, so no extra API costs.

**Licence**

- Code: Apache 2.0, free for commercial use.
- Model weights: modified AI Pubs Open RAIL-M, free for startups under $5M funding or revenue; a paid licence from Datalab is needed above that.
- Before launch, read the full weights licence for any clause about competing with the Datalab API, since DocLite is itself a conversion service.

All speed and accuracy figures come from Datalab's own runs, so the 30-file test set (section on milestones) decides whether Marker is good enough.

## Non-functional requirements, platform limits and security

**Claude platform limits DocLite must meet** ([Anthropic: file uploads and downloads](https://claude.com/docs/connectors/building/files))

| Limit | Value |
| --- | --- |
| Files per upload call | 10 (Claude Code sends up to 8) |
| Response time per tool call | 60 s, including both calls of an upload |
| Whole upload in a Claude chat | About 200 s for both calls and all files |
| Response that asks for or finishes an upload | Under 1,000,000 bytes |
| Receiving the upload | The longer of 80 s, or 30 s + 1 s per 4 MiB |
| Upload URL lifetime | At least 20 min (75 min if several targets) |
| `requestState` | Under 32,000 characters; expires after about 1 h |

**Protocol and hosting**

- Serve MCP revision 2026-07-28 over Streamable HTTP, alongside older revisions.
- Advertise `io.modelcontextprotocol/files` with `{ "upload": {} }` in `server/discover`, answer it in under 2 s, and never return an error there (an error can switch the extension off for about a day).
- One fixed server URL for all users (no per-customer URLs).
- Storage on DocLite's own domain (for example `files.doclite.app` on Cloudflare R2 or S3), HTTPS on port 443, TLS 1.3, accepting a whole file in one `PUT`. No redirects, bot checks or `User-Agent` filters in front of it.

**Security**

- OAuth sign-in on every call; never run a tool for a missing or invalid token.
- One-time signed upload URLs with `credentials: "omit"`, each pointing at its own random staging key with a write-once condition and enforced size.
- `requestState` = a random ID pointing at server-side state tied to the tool name, arguments, targets and user ID; checked and marked used on the second call.
- Verify size, file type from bytes, and the SHA-256 digest yourself on the second call.
- Keep upload URLs and `requestState` out of logs, errors and results.
- Delete original files after conversion; delete Markdown after 30 days or on user request.

**Performance:** a 20-page digital PDF converts in under 5 s on a 4-vCPU server; conversion runs in a worker pool so the server keeps answering within 60 s under load.

## Anthropic Connectors Directory, host approval and testing

File transfers only work for connectors added from Anthropic's Connectors Directory. If someone adds DocLite by URL, Claude sends no files and the server gets no error, so the listing is a hard requirement, not a nice-to-have.

**Steps**

1. **Build a working connector first** without file transfers (sign-in, `list_documents`, `search_document`), and pass Anthropic's [connector pre-submission checklist](https://claude.com/docs/connectors/building/review-criteria.md).
2. **Submit the connector** to the directory ([submission guide](https://claude.com/docs/connectors/building/submission.md)).
3. **Request host approval** at claude.ai/directory/manage → your connector → Settings → File hosts. List the MCP server's host and the storage host (up to 50, wildcards allowed). Allow 5 minutes after approval. Changing the server URL later pauses the hosts until re-reviewed.
4. **Get a test account** by emailing `mcp-review@anthropic.com` with the account's email and asking for file transfers to be turned on. Test with made-up files only.
5. **Hide the file tool** from everyone except test accounts until launch: return it only to them in `tools/list`, with `cacheScope: "private"`. Claude can cache tool lists for about 6 hours.
6. **Test with curl**: first call returns `upload_required`; `PUT` the file to the target; second call with `requestState` runs the tool. Then check each refusal case (changed arguments, another user, bad token, missing upload, missing capability, repeated second call).
7. **Test in Claude Code** with the connector added from the directory, the latest Claude Code, an interactive session (not `claude -p`), and telemetry environment variables unset.
8. **Launch**: show the tool to all users.

**Who can use it after launch:** Pro, Max and Ultra users as it rolls out; Team and Enterprise only after an owner turns on *File uploads to connectors* in organization settings.

## Phase 2: ChatGPT app

The same MCP server and conversion backend become a ChatGPT app; only the file-intake layer changes. ([OpenAI Apps SDK reference](https://developers.openai.com/apps-sdk/reference))

- **File parameter:** add `_meta["openai/fileParams"]: ["file"]` to `convert_document`. ChatGPT then passes `{download_url, file_id, mime_type, file_name}`, and the server downloads the file from `download_url`.
- **Upload widget:** an MCP Apps widget with an *Upload document* button calling `window.openai.uploadFile(file)` (non-image files supported since March 2026), then `callTool("convert_document", {file: fileId})`. Use `window.openai.selectFiles()` to pick files already in the user's ChatGPT library, when available.
- **Build the UI on the MCP Apps standard** and use `window.openai` only for ChatGPT-only features, so one widget can later work in Claude too.
- **Open question:** whether a file attached with ChatGPT's own paperclip is still read by the model before reaching the tool. Test before promising token savings there.

## Risks and open questions

| Risk | Impact | Mitigation |
| --- | --- | --- |
| Claude still reads the attachment into context even when it is sent to the connector | Token savings disappear; core pitch fails | Test this first with a test account; if true, pivot the pitch to `search_document` on stored documents (no re-upload) |
| Directory listing or host approval is slow or refused | No file transfers at all | Submit early; ship a by-link version meanwhile; follow the pre-submission checklist strictly |
| File transfers are beta and the extension is experimental | Breaking changes | Keep the files layer in one module; pin SDK versions; watch the MCP changelog |
| Marker accuracy below Datalab's figures on real files | Bad answers, churn | 30-file test set before launch; balanced mode for hard files |
| Marker weights licence above $5M, or a non-compete clause | Legal cost | Read the full licence before launch; budget a Datalab licence if growth comes |
| Anthropic or OpenAI build this into their apps | Product becomes redundant | Stay small and cheap; differentiate on stored documents, search and token-savings reporting |
| Losing charts and figures in Markdown | Worse answers on visual documents | Flag pages that are mostly figures; v2 option to send those page images too |

**Open questions**

- [ ] Does a file sent to a connector also enter Claude's context?
- [ ] Final product name and domain.
- [ ] Free tier size and price of the paid plan.

## Milestones

Each phase has an exit check; the next phase starts only when it passes.

1. **Conversion core** — Marker service converts the 30-file test set (digital PDFs, scans, DOCX, PPTX, tables). *Exit:* 20-page PDF under 5 s; no missing sections.
2. **Basic connector** — MCP server with OAuth, `list_documents`, `search_document`, `get_section`, deployed at one fixed HTTPS URL. *Exit:* works when added by URL in Claude.
3. **File transfers** — `convert_document` with the two-call upload flow, signed upload URLs, `requestState`, all refusal cases. *Exit:* every curl check in the testing section passes.
4. **Directory and approval** — submit listing, request host approval, get a test account from `mcp-review@anthropic.com`. *Exit:* listing live, hosts approved.
5. **Token test** — same files attached directly vs through DocLite, usage compared. *Exit:* at least 40% fewer tokens confirmed.
6. **Private beta, then launch** — file tool visible to test accounts, then to everyone; show tokens saved in each result.
7. **ChatGPT app** — `openai/fileParams` and an upload widget on the same backend.

## Build prompt for Claude

Paste this into Claude Code in an empty project folder. It builds milestones 1–3; directory submission and host approval (milestone 4) are done by you in Anthropic's portal.

```text
You are building DocLite: a hosted remote MCP server that works as a Claude connector. When a user attaches a PDF, DOCX or PPTX in Claude and calls our tool, Claude's file-transfer feature for connectors sends the file straight to our storage (it never passes through the model). We convert it to Markdown with Marker and return only Markdown, so Claude uses far fewer tokens. This must work as a Claude connector using the MCP file-uploads extension. Do NOT build a browser extension, desktop app or standalone chat app.

Before writing code, read these and follow them exactly; they override anything you remember:
- https://claude.com/docs/connectors/building/files (file uploads and downloads for connectors)
- https://github.com/modelcontextprotocol/experimental-ext-file-uploads/blob/main/specification/draft/file-uploads.md
- https://claude.com/docs/connectors/building/authentication.md and https://claude.com/docs/connectors/building/review-criteria.md
- https://github.com/datalab-to/marker (README: install, fast mode, Python API)

STACK
- Python 3.12, MCP Python SDK `mcp` 2.3.0 using the LOW-LEVEL `Server` (mcp.server.lowlevel). Do NOT use FastMCP or MCPServer: they turn an upload_required result into an ordinary result and Claude sends no file.
- Serve MCP revision 2026-07-28 over Streamable HTTP with json_response=True, as its own process (do not mount it inside another app).
- Conversion: `marker-pdf`, fast mode on CPU, OCR only for pages without a text layer. Run conversion in a separate worker pool (e.g. a process pool or a small queue) so tool calls always answer within 60 s.
- Storage: S3-compatible bucket (Cloudflare R2 or AWS S3) on our own domain. Presigned single-file PUT URLs, SigV4, virtual-host addressing, bucket name without dots, signature covering Content-Length and If-None-Match: * as headers.
- State: Postgres (users, documents, sections, request states). Markdown split into sections by heading, with page numbers, plus a full-text index for search.
- Auth: OAuth 2.1 as described in the authentication doc, with AUTH settings and a TOKEN_VERIFIER so no call without a valid token reaches a tool.
- Docker Compose for local dev; a Dockerfile for deployment on a single 4-vCPU server.

MCP SERVER
1. Advertise the extension: capabilities.extensions["io.modelcontextprotocol/files"] = {"upload": {}} (server.extensions[FILES] = {"upload": {}}). Answer server/discover the same way for every user, in under 2 s, never with an error.
2. On every tools/call, read params._meta["io.modelcontextprotocol/clientCapabilities"].extensions[FILES]. Treat older revisions, or a declaration with an unknown "revision" field, as declaring nothing. If upload is not declared and a file argument has size > 0 and no data, raise MCPError -32021 with data.requiredCapabilities naming the upload extension (HTTP 400).
3. Tools (return dicts with resultType, and a valid content list in every result; tools/list results include ttlMs and cacheScope "private"):
   - convert_document(file, mode="auto"): the `file` argument's object schema carries x-mcp-file {"accept": [pdf, docx, pptx, xlsx, html, png, jpeg], "maxSize": 52428800} and copies the extension's file-object properties and required list EXACTLY (id, name, mimeType, size, digest{algorithm sha-256, value}). Keep x-mcp-file, allOf, anyOf, oneOf off the inputSchema root. Annotations: title, readOnlyHint false, destructiveHint false. Description states the 50 MB limit and formats.
   - search_document(doc_id, query, max_chars=6000): returns best-matching sections with headings and pages. Read-only.
   - get_section(doc_id, heading or page range). Read-only.
   - list_documents(): the user's documents (name, pages, created date, doc_id). Read-only.
4. FIRST CALL of convert_document (no requestState): check type (accept application/octet-stream and check bytes later), size <= 50 MB, user quota. Create a random staging key, a presigned PUT URL valid >= 20 min, and a requestState = random ID pointing at a DB row tied to tool name, canonical JSON of arguments, target, and user ID, expiring in ~1 h. Return {resultType: "upload_required", uploads: [{fileId: file.id, url, headers: {"Content-Type": file.mimeType, signed headers}, credentials: "omit"}], requestState}. Return a new target and requestState if the first call repeats. Zero-size files get no target. Refuse with resultType complete + isError true + a clear sentence if the file cannot be taken.
5. SECOND CALL (requestState present): (a) look up requestState, check not expired/used, else -32602; (b) compare tool name, arguments (as JSON values) and user, else -32602; (c) copy the staged object to a new key the URL can't write, confirm it exists, check size, detect type from bytes, compute SHA-256 ourselves and compare to digest if given, else isError true; (d) mark requestState used in one atomic write; (e) convert with Marker, store sections, delete the original file; (f) return the result: whole Markdown if under ~40,000 characters, otherwise an outline (headings + pages), doc_id and the first sections, keeping the response far below 1,000,000 bytes. Include an estimated tokens-saved line. Respond within 60 s; if conversion would exceed ~45 s, return the outline and doc_id and finish the rest in the background.
6. Never put upload URLs, requestState or exception text in logs, results or errors. Wrap tool code so unexpected exceptions return isError true with a generic sentence; in list_tools raise -32603 with our own message.
7. Show convert_document in tools/list only to user IDs in an ALLOWED_TEST_USERS env list until a LAUNCH flag is set.
8. Clean-up job: delete staged bytes after requestState expiry; delete documents after 30 days.

TESTS AND DELIVERABLES
- pytest suite covering: first call returns upload_required with exactly the extension's fields; curl-style PUT then second call runs the tool; refusals for changed arguments, another user, altered requestState (-32602), no token (401), missing upload or wrong size (isError), upload not declared (-32021), repeated or concurrent second call runs the tool once.
- A scripts/curl_test.sh reproducing the curl test from the files doc against a deployed URL.
- A benchmark script that converts every file in ./testset, prints pages/s, and counts tokens of the Markdown vs page count x 3,000 as the raw-PDF estimate.
- README: setup, env vars, deployment, and the manual steps I must do myself: submit to the Connectors Directory, request File hosts approval in claude.ai/directory/manage for the MCP host and storage host, and email mcp-review@anthropic.com for a test account with file transfers.

Work in this order and stop for my review after each: (1) conversion core + benchmark, (2) MCP server with auth and the three read-only tools, (3) file-transfer flow for convert_document with the full test suite. Ask me before choosing anything this prompt leaves open (domain name, cloud provider).
```
