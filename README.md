# DocLite

A hosted Claude connector (remote MCP server) that turns PDF, Word, PowerPoint, Excel, HTML and image files into Markdown with [Marker](https://github.com/datalab-to/marker), so Claude reads lean text. Plan: `Doc to Markdown connector PRD.md`; status: `progress.md`.

## Setup

```sh
pip install -r requirements.txt          # server + tests (Marker is heavy; skip it for server-only work)
python -m pytest tests                   # runs without any service
docker compose up --build                # Postgres + server on :8000
```

Optional tests against real services: `DOCLITE_TEST_DSN=postgresql://postgres:x@localhost:55432/postgres` (Postgres 16) and `DOCLITE_TEST_S3=http://localhost:59000` (S3-compatible endpoint, `minioadmin` keys). They skip when unset.

## Environment variables

| Variable | Meaning |
| --- | --- |
| `PUBLIC_URL` | The server's own MCP URL, e.g. `https://mcp.doclite.app/mcp`. Tokens must be issued for it (`aud`). |
| `OIDC_ISSUER`, `OIDC_JWKS_URL` | The OIDC provider that signs users in (must support dynamic client registration). |
| `DATABASE_URL` | Postgres DSN. |
| `S3_BUCKET`, `S3_REGION`, `S3_ENDPOINT_URL` | Staging bucket on your own domain (Cloudflare R2 or S3). Bucket name without dots. |
| `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` | Bucket credentials. |
| `ALLOWED_TEST_USERS` | Comma-separated token `sub` values that see `convert_document` before launch. |
| `LAUNCH` | `1` shows `convert_document` to everyone. |
| `CONVERT_WORKERS` | Marker worker processes (default 2; each loads ~2 GB of models). |

Give the bucket a lifecycle rule that deletes `staging/` and `files/` after 1 day; the server's hourly sweep does the same, the rule is the backstop.

## Deploy

One 4-vCPU server, one fixed HTTPS URL, TLS 1.3, no per-customer URLs. The storage host needs HTTPS on port 443 and no redirects, bot checks or `User-Agent` filters. Then run `scripts/curl_test.sh <PUBLIC_URL> <token> <file.pdf>`.

## Steps only you can do

1. Submit the connector to the Connectors Directory (pre-submission checklist: https://claude.com/docs/connectors/building/review-criteria.md).
2. At claude.ai/directory/manage → your connector → Settings → File hosts, request approval for the MCP server host and the storage host. Wait 5 minutes after approval. Changing the server URL later pauses the hosts.
3. Email `mcp-review@anthropic.com` with the test account's email and ask for file transfers to be turned on. Test with made-up files only.
4. Put that account's token `sub` in `ALLOWED_TEST_USERS`; set `LAUNCH=1` when ready.
