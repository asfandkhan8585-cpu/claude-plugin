# DocLite progress

Plan: `Doc to Markdown connector PRD.md`, built in three phases with a review after each.

| Phase | Status |
| --- | --- |
| 1. Conversion core + benchmark | Done (2026-12-16), waiting for the real 30-file test set |
| 2. MCP server with OAuth + read-only tools | Built (2026-12-16), waiting for review; needs an OIDC provider choice |
| 3. File-transfer flow for `convert_document` + test suite | Built (2026-12-16), waiting for review; real bucket and real Claude untested |

## Phase 1: what exists

- `doclite/convert.py`: `convert_file(path, mode="auto")` runs Marker 2.2.1 and returns pages + sections.
  - `auto`: a PDF with a text layer on every page uses `no_ocr`; everything else (scans, mixed PDFs, Office files, images) uses `fast` (OCR).
  - Models load once per process (`lru_cache`), ready for a worker pool.
- `doclite/sections.py`: splits Marker's paginated Markdown (`paginate_output`) into heading sections with 1-based page ranges, skipping `#` inside code blocks. Tested in `tests/test_sections.py`.
- `scripts/benchmark.py`: converts every file in a folder; prints pages/s, Markdown tokens (tiktoken cl100k as a stand-in for Claude's tokenizer) and the raw estimate of pages × 3,000.
- `Dockerfile`: Python 3.12, CPU-only torch, Pango for DOCX/PPTX/XLSX/HTML. Model files are cached in the volume `doclite-models`.

Run the benchmark on 4 CPUs:

```sh
docker build -t doclite .
docker run --rm --cpus=4 --memory=6g -v doclite-models:/models -v "$PWD/testset:/testset:ro" doclite
```

The first run downloads the models (about 2.5 min), so time the second run.

## Phase 1 results (made-up files, Linux container, 4 CPUs, auto mode)

| File | Mode | Time | Tokens vs raw estimate |
| --- | --- | --- | --- |
| 20-page digital PDF | no_ocr | 4.6 s (target under 5 s) | 90% fewer |
| 10-page scanned PDF | fast | 40.8 s | 89% fewer, OCR correct |
| PPTX, 5 slides | fast | 16.5 s | 96% fewer |
| XLSX | fast | 12.5 s | 92% fewer |

For comparison, fast mode on the digital PDF took 39.8 s on 4 CPUs and 11.6 s on 12 CPUs.

## Findings and open issues

1. Datalab's claim of about 23.6 pages/s in fast mode doesn't hold: we got about 0.25 pages/s on 4 CPUs. Fast mode's time goes mostly to Indra's ONNX layout detection, which runs on every page.
2. Scans take about 4 s/page on 4 CPUs, so a scan of roughly 15 pages or more exceeds Claude's 60 s limit per tool call. Phase 3 must return an outline + `doc_id` first and finish in the background, or the server needs more CPUs or a GPU.
3. On digital PDFs, Marker drops a title that sits at the same position at the top of every page (it treats it as a running header). The scanned copy of the same file kept those titles. Check on real files.
4. PPTX reports 1 page for all slides: each slide title becomes a heading, but every page number is 1.
5. DOCX/PPTX don't convert on native Windows (WeasyPrint needs GTK). They work in Docker.
6. The auto mode treats a garbled text layer as good text. Add a bad-OCR check if real files show the problem.
7. Not tested yet: DOCX, balanced mode, real documents, a real 4-vCPU cloud server.

## Next steps

- [ ] Put the real 30-file test set in `testset/` (it's gitignored) and rerun the benchmark.
- [ ] Decide how to handle long scans (background finish vs a bigger server).
- [ ] Choose the domain name and cloud storage (Cloudflare R2 or AWS S3) before phase 3.
- [ ] Start phase 2 after review.

## Phase 2: what exists

- `doclite/server.py`: low-level MCP `Server` with `list_documents`, `search_document`, `get_section`, served over Streamable HTTP (`json_response=True`). Each call is scoped to the token's `sub`; another user's `doc_id` returns "Document not found".
- `doclite/auth.py`: DocLite is only an OAuth *resource server*. It verifies RS256/ES256 JWTs (issuer, audience = `PUBLIC_URL`, expiry) against the provider's JWKS. Sign-in, the free account and client registration live at an external OIDC provider.
- `doclite/store.py`: Postgres schema, `add_document` (for phase 3) and per-user queries; search is `websearch_to_tsquery` over a generated `tsvector` (heading weighted above body).
- `tests/test_server.py`: real MCP client over HTTP against a fake store and verifier (401 without a token, three tools, cross-user isolation, bad input).
- `docker-compose.yml`: Postgres + server. Env: `DATABASE_URL`, `PUBLIC_URL` (the `/mcp` URL), `OIDC_ISSUER`, `OIDC_JWKS_URL`.

Open before the exit check ("works when added by URL in Claude"):

1. Pick the OIDC provider. It must support dynamic client registration (or CIMD) for Claude to sign in; Auth0, Stytch, WorkOS and Keycloak do. Not decided, so nothing is deployed.
2. Done: `tests/test_store.py` runs the SQL on real Postgres 16 (set `DOCLITE_TEST_DSN`, e.g. `docker run -p 55432:5432 -e POSTGRES_PASSWORD=x postgres:16`). It skips without the variable.
3. Done: `/.well-known/oauth-protected-resource/mcp` returns the provider's issuer, and a 401 carries the matching `resource_metadata` URL.
4. Search uses the `simple` text config (no stemming), which suits mixed-language files; switch to `english` if recall is poor.

## Phase 3: what exists

- `doclite/convert_tool.py`: `convert_document` two-call flow (result shape `upload_required`, as on claude.com; the GitHub draft calls it `input_required`, so if Claude ignores uploads this is the first thing to switch).
  - First call: `-32021` (HTTP 400) if the upload capability isn't declared (an unknown `revision` counts as undeclared); type, size and empty-file checks; presigned PUT signing `Content-Length`, `Content-Type` and `If-None-Match: *`; one-time `requestState` in Postgres bound to tool, arguments and user.
  - Second call: state/arguments/user check (`-32602`), size check, copy out of staging, type from the bytes, SHA-256 check, atomic claim, Marker in a process pool, original deleted right after.
  - Over 45 s: returns a `doc_id` and finishes in the background (document status `processing`, then `ready`).
  - Under 40,000 chars: whole Markdown; larger: outline + doc_id + first sections. Each result says roughly how many tokens it saved (chars/4 against pages x 3,000).
  - Hidden from everyone except `ALLOWED_TEST_USERS` until `LAUNCH=1`; `server/discover` advertises `{"upload": {}}` for everyone.
- `doclite/blobs.py`: S3/R2 storage. `doclite/store.py`: request states, document status, hourly cleanup (expired staging + documents older than 30 days).
- `scripts/curl_test.sh`, `README.md` (setup, env vars, the manual steps).
- Tests: `tests/test_files.py` covers every refusal case in the PRD over HTTP (changed arguments, other user, altered state, no token, missing/wrong-size upload, capability missing, repeated and concurrent second calls, bad bytes, checksum, password PDF, hidden tool). `test_store.py` checks the atomic claim and expiry on real Postgres.

Known gaps:

1. Never run against a real bucket or real Claude. The presigned URL was inspected offline (signed headers `content-length;content-type;host;if-none-match`), but no emulator would start here (MinIO's image wasn't pullable, SeaweedFS crashed). `tests/test_blobs.py` is ready for one.
2. A conversion over 45 s returns no outline (there are no sections yet); the user gets the `doc_id` and asks again.
3. No per-user quota: the free-tier size is still undecided.
4. A timed-out conversion keeps its worker busy until it ends; a scan of 15+ pages will do this (finding 2 above).
5. The Marker path (`PoolConvert`, `PasswordError` from `pick_mode`) is only tested through fakes; run it in the Docker image on a real PDF.
