"""Postgres storage: documents + heading sections with full-text search. Every query is scoped to one user."""
import re
import uuid

from psycopg.rows import dict_row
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

    async def add_document(self, user_id: str, name: str, pages: int, sections: list[Section]) -> str:
        doc_id = uuid.uuid4()
        async with self.pool.connection() as c, c.transaction():
            await c.execute(
                "INSERT INTO documents (doc_id, user_id, name, pages) VALUES (%s, %s, %s, %s)",
                (doc_id, user_id, name, pages),
            )
            for i, s in enumerate(sections):
                await c.execute(
                    "INSERT INTO sections (doc_id, idx, heading, level, page_start, page_end, markdown)"
                    " VALUES (%s, %s, %s, %s, %s, %s, %s)",
                    (doc_id, i, s.heading, s.level, s.page_start, s.page_end, s.markdown),
                )
        return str(doc_id)

    async def list_documents(self, user_id: str) -> list[dict]:
        return await self._all(
            "SELECT doc_id::text, name, pages, created_at FROM documents WHERE user_id = %s"
            " ORDER BY created_at DESC LIMIT 200",
            user_id,
        )

    async def has_document(self, user_id: str, doc_id: str) -> bool:
        return bool(await self._all("SELECT 1 FROM documents WHERE doc_id = %s AND user_id = %s", doc_id, user_id))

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
