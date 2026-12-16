"""Postgres storage: documents + heading sections with full-text search. Every query is scoped to one user."""
import re
import secrets
import uuid

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from doclite.sections import Section

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    doc_id uuid PRIMARY KEY,
    user_id text NOT NULL,
    name text NOT NULL,
    pages int NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE documents ADD COLUMN IF NOT EXISTS status text NOT NULL DEFAULT 'ready';  -- ready | processing
CREATE INDEX IF NOT EXISTS documents_user ON documents (user_id, created_at DESC);
CREATE TABLE IF NOT EXISTS sections (
    doc_id uuid NOT NULL REFERENCES documents ON DELETE CASCADE,
    idx int NOT NULL,
    heading text NOT NULL,
    level int NOT NULL,
    page_start int NOT NULL,
    page_end int NOT NULL,
    markdown text NOT NULL,
    tsv tsvector GENERATED ALWAYS AS (
        setweight(to_tsvector('simple', heading), 'A') || setweight(to_tsvector('simple', markdown), 'B')
    ) STORED,
    PRIMARY KEY (doc_id, idx)
);
CREATE INDEX IF NOT EXISTS sections_tsv ON sections USING gin (tsv);
CREATE TABLE IF NOT EXISTS request_states (
    id text PRIMARY KEY,
    user_id text NOT NULL,
    tool text NOT NULL,
    args jsonb NOT NULL,
    staging_key text NOT NULL,
    expires_at timestamptz NOT NULL,
    used_at timestamptz
);
"""

COLS = "idx, heading, level, page_start, page_end, markdown"


class Store:
    def __init__(self, dsn: str):
        self.pool = AsyncConnectionPool(dsn, open=False, kwargs={"row_factory": dict_row})

    async def open(self):
        await self.pool.open()
        async with self.pool.connection() as c:
            await c.execute(SCHEMA)

    async def close(self):
        await self.pool.close()

    async def _all(self, sql: str, *args) -> list[dict]:
        async with self.pool.connection() as c:
            return await (await c.execute(sql, args)).fetchall()

    async def create_document(self, user_id: str, name: str, pages: int = 0, status: str = "ready") -> str:
        doc_id = str(uuid.uuid4())
        await self._all(
            "INSERT INTO documents (doc_id, user_id, name, pages, status) VALUES (%s, %s, %s, %s, %s) RETURNING 1",
            doc_id, user_id, name, pages, status,
        )
        return doc_id

    async def finish_document(self, doc_id: str, pages: int, sections: list[Section]) -> None:
        async with self.pool.connection() as c, c.transaction():
            for i, s in enumerate(sections):
                await c.execute(
                    "INSERT INTO sections (doc_id, idx, heading, level, page_start, page_end, markdown)"
                    " VALUES (%s, %s, %s, %s, %s, %s, %s)",
                    (doc_id, i, s.heading, s.level, s.page_start, s.page_end, s.markdown),
                )
            await c.execute("UPDATE documents SET pages = %s, status = 'ready' WHERE doc_id = %s", (pages, doc_id))

    async def delete_document(self, doc_id: str) -> None:
        await self._all("DELETE FROM documents WHERE doc_id = %s RETURNING 1", doc_id)

    async def add_document(self, user_id: str, name: str, pages: int, sections: list[Section]) -> str:
        doc_id = await self.create_document(user_id, name, pages, "processing")
        await self.finish_document(doc_id, pages, sections)
        return doc_id

    async def sections_head(self, doc_id: str) -> list[dict]:
        return await self._all(f"SELECT {COLS} FROM sections WHERE doc_id = %s ORDER BY idx", doc_id)

    # --- upload request states (one-time, tied to tool + arguments + user) ---
    async def new_state(self, user_id: str, tool: str, args: dict, staging_key: str, ttl_s: int) -> str:
        sid = secrets.token_urlsafe(32)
        await self._all(
            "INSERT INTO request_states (id, user_id, tool, args, staging_key, expires_at)"
            " VALUES (%s, %s, %s, %s, %s, now() + make_interval(secs => %s)) RETURNING 1",
            sid, user_id, tool, Jsonb(args), staging_key, ttl_s,
        )
        return sid

    async def get_state(self, sid: str) -> dict | None:
        """The live (unexpired, unused) state, or None."""
        rows = await self._all(
            "SELECT user_id, tool, args, staging_key FROM request_states"
            " WHERE id = %s AND used_at IS NULL AND expires_at > now()", sid,
        )
        return rows[0] if rows else None

    async def claim_state(self, sid: str) -> bool:
        """Mark used in one atomic write; only one of several concurrent callers gets True."""
        rows = await self._all(
            "UPDATE request_states SET used_at = now() WHERE id = %s AND used_at IS NULL"
            " AND expires_at > now() RETURNING 1", sid,
        )
        return bool(rows)

    async def expired_states(self) -> list[dict]:
        return await self._all("SELECT id, staging_key FROM request_states WHERE expires_at < now() LIMIT 500")

    async def drop_states(self, ids: list[str]) -> None:
        await self._all("DELETE FROM request_states WHERE id = ANY(%s) RETURNING 1", ids)

    async def purge_documents(self, days: int = 30) -> int:
        rows = await self._all(
            "DELETE FROM documents WHERE created_at < now() - make_interval(days => %s) RETURNING 1", days
        )
        return len(rows)

    async def list_documents(self, user_id: str) -> list[dict]:
        return await self._all(
            "SELECT doc_id::text, name, pages, status, created_at FROM documents WHERE user_id = %s"
            " ORDER BY created_at DESC LIMIT 200",
            user_id,
        )

    async def doc_status(self, user_id: str, doc_id: str) -> str | None:
        rows = await self._all("SELECT status FROM documents WHERE doc_id = %s AND user_id = %s", doc_id, user_id)
        return rows[0]["status"] if rows else None

    async def search(self, user_id: str, doc_id: str, query: str, limit: int = 20) -> list[dict]:
        return await self._all(
            f"SELECT {COLS}, ts_rank(tsv, q) AS rank FROM sections s, websearch_to_tsquery('simple', %s) q"
            " WHERE doc_id = (SELECT doc_id FROM documents WHERE doc_id = %s AND user_id = %s) AND tsv @@ q"
            " ORDER BY rank DESC, idx LIMIT %s",
            query, doc_id, user_id, limit,
        )

    async def sections_by_heading(self, user_id: str, doc_id: str, heading: str) -> list[dict]:
        # exact match first; fall back to "contains" so "Results" finds "4. Results and discussion"
        for op in ("=", "LIKE"):
            pat = heading if op == "=" else "%" + re.sub(r"([\\%_])", r"\\\1", heading) + "%"
            rows = await self._all(
                f"SELECT {COLS} FROM sections WHERE lower(heading) {op} lower(%s) AND doc_id ="
                " (SELECT doc_id FROM documents WHERE doc_id = %s AND user_id = %s) ORDER BY idx",
                pat, doc_id, user_id,
            )
            if rows:
                return rows
        return []

    async def sections_by_pages(self, user_id: str, doc_id: str, first: int, last: int) -> list[dict]:
        return await self._all(
            f"SELECT {COLS} FROM sections WHERE page_start <= %s AND page_end >= %s AND doc_id ="
            " (SELECT doc_id FROM documents WHERE doc_id = %s AND user_id = %s) ORDER BY idx",
            last, first, doc_id, user_id,
        )
