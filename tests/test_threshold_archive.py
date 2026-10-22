"""삭제 감지 후 즉시 박제 판단의 응답성과 안전 게이트를 로컬 DB로 검증한다."""

import asyncio
import threading
from types import SimpleNamespace

import pytest

from services import archive, threshold
from services.localdb import LocalClient


@pytest.fixture
def context(monkeypatch, tmp_path):
    db = LocalClient(str(tmp_path / "threshold.sqlite"), engine="sqlite")
    ctx = SimpleNamespace(db=db, archived=[], result="mock-tx")

    def insert(votes=3, **fields):
        story_id = db.table("stories").insert({
            "category": "kindness", "body": "보존할 원문", **fields,
        }).execute().data[0]["id"]
        for index in range(votes):
            db.table("votes").insert({
                "story_id": story_id, "user_id": f"voter-{index}",
            }).execute()
        return story_id

    async def archive_story(story_id):
        ctx.archived.append(story_id)
        return ctx.result

    ctx.insert = insert
    monkeypatch.setattr(threshold, "get_db", lambda: db)
    monkeypatch.setattr(threshold, "DYNAMIC_THRESHOLD_ENABLED", False)
    monkeypatch.setattr(threshold, "DEFAULT_THRESHOLD", 3)
    monkeypatch.setattr(archive, "archive_story", archive_story)
    yield ctx
    db._conn.close()


class ObservedQuery:
    """쿼리 실행을 관찰하고 실제 조회는 임시 SQLite에 위임한다."""

    def __init__(self, query, observe):
        self.query, self.observe = query, observe

    def __getattr__(self, name):
        def call(*args, **kwargs):
            if name == "execute":
                self.observe()
                return self.query.execute(*args, **kwargs)
            self.query = getattr(self.query, name)(*args, **kwargs)
            return self
        return call


@pytest.mark.parametrize("slow_stage", ["get_db", "stories", "citation_checks", "votes"])
def test_archive_signal_queries_leave_event_loop_responsive(context, monkeypatch, slow_stage):
    ctx = context
    story_id = ctx.insert()
    table = ctx.db.table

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
                # 별도 코루틴이 실행되어야만 동기 DB 작업을 재개할 수 있다.
                release = threading.Event()
                loop.call_soon_threadsafe(release_queue.put_nowait, release)
                observations.append(release.wait(timeout=2))

        def get_db():
            pause("get_db")
            return ctx.db

        monkeypatch.setattr(threshold, "get_db", get_db)
        monkeypatch.setattr(ctx.db, "table", lambda name: ObservedQuery(
            table(name), lambda: pause(name),
        ))
        progress = asyncio.create_task(unrelated_work())
        try:
            assert await threshold.maybe_archive_now(story_id) is True
        finally:
            progress.cancel()
            await asyncio.gather(progress, return_exceptions=True)
        assert observations and all(observations), f"{slow_stage} blocked the event loop"

    asyncio.run(exercise())
    assert ctx.archived == [story_id]


@pytest.mark.parametrize("state", ["missing", "archived", "below_threshold"])
def test_archive_skips_ineligible_stories(context, state):
    ctx = context
    if state == "missing":
        story_id = "missing-story"
    elif state == "archived":
        story_id = ctx.insert(arweave_tx_id="existing-tx")
    else:
        # 캐시된 vote_count가 높아도 실제 투표 수로 판단해야 한다.
        story_id = ctx.insert(votes=2, vote_count=99)

    assert asyncio.run(threshold.maybe_archive_now(story_id)) is False
    assert ctx.archived == []


@pytest.mark.parametrize("result, expected", [("mock-tx", True), (None, False)])
@pytest.mark.parametrize("tx", [None, archive.PENDING_MARKER])
def test_archive_returns_upload_result_and_preserves_pending_gate(context, result, expected, tx):
    ctx = context
    ctx.result = result
    story_id = ctx.insert(arweave_tx_id=tx)

    assert asyncio.run(threshold.maybe_archive_now(story_id)) is expected
    assert ctx.archived == [story_id]


@pytest.mark.parametrize("http_code, witnessed, expected", [
    (404, True, True), (410, True, True),
    (200, True, False), (404, False, False), (410, False, False),
])
def test_only_witnessed_hard_deletion_lowers_archive_threshold(
    context, http_code, witnessed, expected,
):
    ctx = context
    story_id = ctx.insert(votes=1)
    ctx.db.table("citation_checks").insert({
        "story_id": story_id, "url": "https://example.test/source",
        "status": "deleted", "http_code": http_code,
        "baseline_at": "2026-10-22T00:00:00+00:00" if witnessed else None,
    }).execute()

    assert asyncio.run(threshold.maybe_archive_now(story_id)) is expected
    assert ctx.archived == ([story_id] if expected else [])


@pytest.mark.parametrize("failed_stage", ["get_db", "query", "archive"])
def test_archive_dependency_errors_propagate(context, monkeypatch, failed_stage):
    ctx = context
    story_id = ctx.insert()

    def fail():
        raise RuntimeError("dependency unavailable")

    if failed_stage == "get_db":
        monkeypatch.setattr(threshold, "get_db", fail)
    elif failed_stage == "query":
        table = ctx.db.table
        monkeypatch.setattr(ctx.db, "table", lambda name: ObservedQuery(table(name), fail))
    else:
        async def fail_archive(story_id):
            ctx.archived.append(story_id)
            fail()

        monkeypatch.setattr(archive, "archive_story", fail_archive)

    with pytest.raises(RuntimeError, match="dependency unavailable"):
        asyncio.run(threshold.maybe_archive_now(story_id))
    assert ctx.archived == ([story_id] if failed_stage == "archive" else [])
