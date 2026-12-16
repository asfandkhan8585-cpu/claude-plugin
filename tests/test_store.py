"""Runs the real SQL; needs Postgres: DOCLITE_TEST_DSN=postgresql://postgres:x@localhost:55432/postgres"""
import asyncio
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
        assert await s.doc_status("alice", d) == "ready" and await s.doc_status("bob", d) is None
    finally:
        await s.close()


async def test_states_and_cleanup():
    s = Store(os.environ["DOCLITE_TEST_DSN"])
    await s.open()
    try:
        sid = await s.new_state("alice", "convert_document", {"file": {"size": 1, "id": "a"}}, "staging/k", 3600)
        st = await s.get_state(sid)
        assert st["args"] == {"file": {"size": 1, "id": "a"}} and st["user_id"] == "alice"
        r = await asyncio.gather(s.claim_state(sid), s.claim_state(sid), s.claim_state(sid))
        assert sorted(r) == [False, False, True]  # one atomic winner
        assert await s.get_state(sid) is None
        old = await s.new_state("alice", "convert_document", {}, "staging/old", 1)
        await asyncio.sleep(1.2)
        assert await s.get_state(old) is None and not await s.claim_state(old)
        assert "staging/old" in [x["staging_key"] for x in await s.expired_states()]
        await s.drop_states([old])
        assert "staging/old" not in [x["staging_key"] for x in await s.expired_states()]
        d = await s.create_document("alice", "p.pdf", 0, "processing")
        assert await s.doc_status("alice", d) == "processing" and await s.doc_status("bob", d) is None
        await s.finish_document(d, 2, [Section("A", 1, 1, 2, "# A\nbody")])
        assert await s.doc_status("alice", d) == "ready" and len(await s.sections_head(d)) == 1
        async with s.pool.connection() as c:
            await c.execute("UPDATE documents SET created_at = now() - interval '31 days' WHERE doc_id = %s", (d,))
        assert await s.purge_documents(30) >= 1 and await s.doc_status("alice", d) is None
    finally:
        await s.close()
