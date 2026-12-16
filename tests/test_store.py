"""Runs the real SQL; needs Postgres: DOCLITE_TEST_DSN=postgresql://postgres:x@localhost:55432/postgres"""
import asyncio
import os

import pytest

from doclite.sections import Section
from doclite.store import Store

pytestmark = [pytest.mark.anyio, pytest.mark.skipif(not os.environ.get("DOCLITE_TEST_DSN"), reason="no Postgres")]


@pytest.fixture
def anyio_backend():
    return "asyncio", {"loop_factory": asyncio.SelectorEventLoop}  # psycopg needs it on Windows


async def test_store():
    s = Store(os.environ["DOCLITE_TEST_DSN"])
    await s.open()
    try:
        secs = [
            Section("Intro", 1, 1, 1, "# Intro\nhello"),
            Section("4. Results_100%", 1, 2, 3, "# 4. Results_100%\nrevenue grew sharply"),
        ]
        d = await s.add_document("alice", "a.pdf", 3, secs)
        assert [r["name"] for r in await s.list_documents("alice")][0] == "a.pdf"
        assert await s.list_documents("bob") == []
        assert (await s.search("alice", d, "revenue"))[0]["heading"] == "4. Results_100%"
        assert await s.search("bob", d, "revenue") == []
        assert await s.search("alice", d, "zzz") == []
        assert (await s.sections_by_heading("alice", d, "intro"))[0]["idx"] == 0
        assert len(await s.sections_by_heading("alice", d, "Results_100%")) == 1  # LIKE metachars escaped
        assert await s.sections_by_heading("alice", d, "Results%100") == []
        assert [r["idx"] for r in await s.sections_by_pages("alice", d, 3, 3)] == [1]
        assert await s.sections_by_pages("bob", d, 1, 9) == []
        assert await s.has_document("alice", d) and not await s.has_document("bob", d)
    finally:
        await s.close()
