"""박제 경로의 응답성과 선점 계약을 실제 로컬 DB, 모의 업로더로 검증한다."""

import asyncio
import threading
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest

from services import archive
from services.localdb import LocalClient


@pytest.fixture
def context(monkeypatch, tmp_path):
    db = LocalClient(str(tmp_path / "archive.sqlite"), engine="sqlite")
    story = db.table("stories").insert({
        "category": "critique", "body": "보존할 원문",
        "citations": [{"uri": "https://example.test/deleted", "title": "출처"}],
        "search_queries": ["검열 증거"], "gap_score": "high",
        "community_count": 12, "news_count": 2, "archive_attempts": 2,
        "last_archive_error": "previous failure",
    }).execute().data[0]
    db.table("votes").insert([
        {"story_id": story["id"], "user_id": str(uuid4())} for _ in range(2)
    ]).execute()
    db.table("citation_checks").insert([
        {"story_id": story["id"], "url": f"https://example.test/{status}",
         "status": status, "http_code": code, "reason": status, "check_count": 3}
        for status, code in [("deleted", 404), ("blocked", 403), ("live", 200)]
    ]).execute()
    ctx = SimpleNamespace(db=db, story=story, uploads=[], signed=[], post=None)

    def sign(dataset):
        signed = {"payload": dataset, "signature": "mock-signature"}
        ctx.signed.append(signed)
        return signed

    class Uploader:
        def __init__(self, *, timeout):
            assert timeout == 300

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, *, json):
            assert url == f"{archive.UPLOADER_URL}/upload"
            ctx.uploads.append(json)
            if ctx.post is not None:
                await ctx.post()
            return SimpleNamespace(
                raise_for_status=lambda: None,
                json=lambda: {"txId": "uploaded-tx", "network": "devnet"},
            )

    monkeypatch.setattr(archive, "get_db", lambda: db)
    monkeypatch.setattr(archive, "has_configured_key", lambda: True)
    monkeypatch.setattr(archive, "sign_dataset", sign)
    monkeypatch.setattr(archive.httpx, "AsyncClient", Uploader)
    return ctx


class ObservedQuery:
    """쿼리는 실제 DB로 전달하고 공개 select/update 요청에만 지연을 삽입한다."""

    def __init__(self, query, table, pause):
        self.query, self.table, self.pause = query, table, pause
        self.stage = None

    def __getattr__(self, name):
        def call(*args, **kwargs):
            if name == "select":
                self.stage = {
                    "stories": {"*": "story", "arweave_tx_id": "claim_reread",
                                "archive_attempts": "failure_read"}.get(args[0]),
                    "votes": "votes", "citation_checks": "citations",
                }[self.table]
            elif name == "update":
                payload = args[0]
                self.stage = ("failure_save" if "archive_attempts" in payload else
                              "success_save" if "archived_at" in payload else "claim")
            if name == "execute":
                self.pause(self.stage)
                return self.query.execute(*args, **kwargs)
            self.query = getattr(self.query, name)(*args, **kwargs)
            return self
        return call


@pytest.mark.parametrize("slow_stage", [
    "get_db", "story", "claim", "claim_reread", "votes", "citations", "sign",
    "success_save", "failure_read", "failure_save",
])
def test_archive_dependencies_leave_event_loop_responsive(context, monkeypatch, slow_stage):
    ctx = context
    table = ctx.db.table
    if slow_stage == "claim_reread":
        table("stories").update({
            "arweave_tx_id": archive.PENDING_MARKER,
            "last_archive_attempt": datetime.now(timezone.utc).isoformat(),
        }).eq("id", ctx.story["id"]).execute()
    if slow_stage.startswith("failure_"):
        async def fail_upload():
            raise RuntimeError("uploader unavailable " + "x" * 600)
        ctx.post = fail_upload

    async def exercise():
        loop = asyncio.get_running_loop()
        release_queue = asyncio.Queue()
        observations = []

        async def unrelated_work():
            while True:
                release = await release_queue.get()
                release.set()

        def pause(stage):
            if stage == slow_stage:
                # 이 독립 코루틴만 해제하므로 루프를 막는 동기 작업은 False가 된다.
                release = threading.Event()
                loop.call_soon_threadsafe(release_queue.put_nowait, release)
                observations.append(release.wait(timeout=1))

        def get_db():
            pause("get_db")
            return ctx.db

        sign = archive.sign_dataset

        def delayed_sign(dataset):
            pause("sign")
            return sign(dataset)

        monkeypatch.setattr(ctx.db, "table", lambda name: ObservedQuery(table(name), name, pause))
        monkeypatch.setattr(archive, "get_db", get_db)
        monkeypatch.setattr(archive, "sign_dataset", delayed_sign)
        progress = asyncio.create_task(unrelated_work())
        try:
            result = await archive.archive_story(ctx.story["id"])
        finally:
            progress.cancel()
            await asyncio.gather(progress, return_exceptions=True)
        assert observations and all(observations), f"Archive {slow_stage} blocked the event loop"
        return result

    result = asyncio.run(exercise())
    row = table("stories").select("*").eq("id", ctx.story["id"]).execute().data[0]
    if slow_stage == "claim_reread":
        assert result is None
        assert row["arweave_tx_id"] == archive.PENDING_MARKER
        assert ctx.uploads == []
    elif slow_stage.startswith("failure_"):
        assert result is None
        assert row["arweave_tx_id"] is None
        assert row["archive_attempts"] == 3
        assert row["last_archive_error"] == ("uploader unavailable " + "x" * 600)[:500]
        assert row["last_archive_attempt"]
    else:
        assert result == row["arweave_tx_id"] == "uploaded-tx"
        assert row["arweave_url"] == "https://devnet.irys.xyz/uploaded-tx"
        assert row["archived_at"] and row["last_archive_error"] is None


def test_archive_preserves_signed_payload(context):
    ctx = context
    assert asyncio.run(archive.archive_story(ctx.story["id"])) == "uploaded-tx"
    assert ctx.uploads == ctx.signed
    assert len(ctx.uploads) == 1
    payload = ctx.uploads[0]["payload"]
    assert payload["story"] == {key: ctx.story[key] for key in (
        "id", "category", "body", "citations", "search_queries", "created_at",
    )}
    votes = ctx.db.table("votes").select("user_id,created_at").execute().data
    checks = ctx.db.table("citation_checks").select(
        "url,status,http_code,reason,last_checked,check_count"
    ).execute().data
    assert payload["votes"] == {"count": 2, "log": votes}
    assert payload["evidence"] == {
        "gap_score": "high", "community_count": 12, "news_count": 2,
        "deleted_count": 1, "blocked_count": 1, "citation_status": checks,
    }
    assert payload["version"] == "heart-critique-archive-v2"
    assert datetime.fromisoformat(payload["archived_at"]).tzinfo is not None


@pytest.mark.parametrize("state", ["no_key", "missing", "archived", "fresh", "stale"])
def test_archive_gates_and_stale_claim(context, monkeypatch, state):
    ctx = context
    story_id = ctx.story["id"]
    if state == "no_key":
        monkeypatch.setattr(archive, "has_configured_key", lambda: False)
        monkeypatch.setattr(archive, "get_db", lambda: pytest.fail("No key must skip DB access"))
    elif state == "missing":
        story_id = str(uuid4())
    elif state == "archived":
        ctx.db.table("stories").update({"arweave_tx_id": "existing-tx"}).eq("id", story_id).execute()
    else:
        age = archive.PENDING_TIMEOUT_SEC + 60 if state == "stale" else 0
        ctx.db.table("stories").update({
            "arweave_tx_id": archive.PENDING_MARKER,
            "last_archive_attempt": (datetime.now(timezone.utc) - timedelta(seconds=age)).isoformat(),
        }).eq("id", story_id).execute()
    result = asyncio.run(archive.archive_story(story_id))
    assert result == {"archived": "existing-tx", "stale": "uploaded-tx"}.get(state)
    assert len(ctx.uploads) == (1 if state == "stale" else 0)
    assert len(ctx.signed) == len(ctx.uploads)


def test_concurrent_archive_has_one_uploader(context, monkeypatch):
    ctx = context
    table = ctx.db.table
    claim_barrier = threading.Barrier(2)

    def pause(stage):
        if stage == "claim":
            # 두 작업 모두 NULL을 읽은 뒤 선점을 경쟁하게 만들어 조건부 갱신을 검증.
            claim_barrier.wait(timeout=2)

    monkeypatch.setattr(ctx.db, "table", lambda name: ObservedQuery(table(name), name, pause))

    async def exercise():
        results = await asyncio.wait_for(asyncio.gather(
            archive.archive_story(ctx.story["id"]),
            archive.archive_story(ctx.story["id"]),
        ), timeout=5)
        assert "uploaded-tx" in results
        assert set(results) <= {"uploaded-tx", None}

    asyncio.run(exercise())
    assert len(ctx.uploads) == len(ctx.signed) == 1
    row = table("stories").select("arweave_tx_id").eq("id", ctx.story["id"]).execute().data[0]
    assert row["arweave_tx_id"] == "uploaded-tx"


@pytest.mark.parametrize("upload_fails", [False, True])
def test_late_upload_never_overwrites_completed_archive(context, upload_fails):
    ctx = context

    async def completed_elsewhere():
        ctx.db.table("stories").update({
            "arweave_tx_id": "winning-tx", "arweave_url": "https://example.test/winning-tx",
            "last_archive_error": None,
        }).eq("id", ctx.story["id"]).execute()
        if upload_fails:
            raise RuntimeError("late upload failure")

    ctx.post = completed_elsewhere
    result = asyncio.run(archive.archive_story(ctx.story["id"]))
    assert result == (None if upload_fails else "uploaded-tx")
    row = ctx.db.table("stories").select("*").eq("id", ctx.story["id"]).execute().data[0]
    assert row["arweave_tx_id"] == "winning-tx"
    assert row["arweave_url"] == "https://example.test/winning-tx"
    assert row["archive_attempts"] == 2
    assert row["last_archive_error"] is None
