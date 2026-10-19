"""박제 재시도 조회의 응답성과 재시도 게이트를 로컬 DB로 검증한다."""

import asyncio
import threading
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from services import archive, threshold
from services.localdb import LocalClient


@pytest.fixture
def context(monkeypatch, tmp_path):
    db = LocalClient(str(tmp_path / "reconcile.sqlite"), engine="sqlite")
    ctx = SimpleNamespace(db=db, checked=[], retried=[], signals={}, results={})

    def insert(**fields):
        return db.table("stories").insert({
            "category": "kindness", "body": "보존할 원문", "vote_count": 3, **fields,
        }).execute().data[0]["id"]

    def gather(story_id):
        ctx.checked.append(story_id)
        return ctx.signals.get(story_id, {"vote_count": 3, "threshold": 3})

    async def retry(story_id):
        ctx.retried.append(story_id)
        return ctx.results.get(story_id, "mock-tx")

    ctx.insert = insert
    monkeypatch.setattr(archive, "has_configured_key", lambda: True)
    monkeypatch.setattr(archive, "get_db", lambda: db)
    monkeypatch.setattr(threshold, "gather_story_signals", gather)
    monkeypatch.setattr(archive, "archive_story", retry)
    return ctx


class ObservedQuery:
    """DB의 공개 쿼리 연산을 관찰하며 실행은 임시 SQLite에 위임한다."""

    def __init__(self, query, observe):
        self.query, self.observe = query, observe
        self.stage = None

    def __getattr__(self, name):
        def call(*args, **kwargs):
            if name == "update":
                self.stage = "recovery"
            elif name == "select":
                self.stage = "candidates"
            elif name == "execute":
                self.observe(self.stage)
                return self.query.execute(*args, **kwargs)
            self.query = getattr(self.query, name)(*args, **kwargs)
            return self
        return call


@pytest.mark.parametrize("slow_stage", ["get_db", "recovery", "candidates", "signals"])
def test_reconcile_dependencies_leave_event_loop_responsive(context, monkeypatch, slow_stage):
    ctx = context
    story_id = ctx.insert()
    table = ctx.db.table
    gather = threshold.gather_story_signals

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
                # 별도 코루틴이 실행되어야만 DB 작업을 재개할 수 있다.
                release = threading.Event()
                loop.call_soon_threadsafe(release_queue.put_nowait, release)
                observations.append(release.wait(timeout=1))

        def get_db():
            pause("get_db")
            return ctx.db

        def delayed_gather(story_id):
            pause("signals")
            return gather(story_id)

        monkeypatch.setattr(ctx.db, "table", lambda name: ObservedQuery(table(name), pause))
        monkeypatch.setattr(archive, "get_db", get_db)
        monkeypatch.setattr(threshold, "gather_story_signals", delayed_gather)
        progress = asyncio.create_task(unrelated_work())
        try:
            assert await archive.reconcile_pending_archives() == 1
        finally:
            progress.cancel()
            await asyncio.gather(progress, return_exceptions=True)
        assert observations and all(observations), f"Reconcile {slow_stage} blocked the event loop"

    asyncio.run(exercise())
    assert ctx.checked == ctx.retried == [story_id]


def test_reconcile_preserves_retry_gates_order_and_limit(context):
    ctx = context
    now = datetime.now(timezone.utc)
    ctx.insert(vote_count=100, archive_attempts=archive.RECONCILE_MAX_ATTEMPTS)
    ctx.insert(vote_count=99, archive_attempts=1, last_archive_attempt=now.isoformat())
    missing = ctx.insert(vote_count=98)
    archived = ctx.insert(vote_count=97)
    below = ctx.insert(vote_count=96)
    ready = ctx.insert(vote_count=95)
    failed = ctx.insert(vote_count=94)
    ctx.insert(vote_count=93)
    ctx.signals.update({
        missing: {}, archived: {"vote_count": 3, "threshold": 3, "archived": True},
        below: {"vote_count": 2, "threshold": 3},
    })
    ctx.results[failed] = None

    assert asyncio.run(archive.reconcile_pending_archives(limit=2)) == 2
    assert ctx.checked == [missing, archived, below, ready, failed]
    assert ctx.retried == [ready, failed]


def test_reconcile_recovers_only_expired_pending(context):
    ctx = context
    now = datetime.now(timezone.utc)
    old = (now - timedelta(seconds=max(
        archive.PENDING_TIMEOUT_SEC, archive.RECONCILE_BASE_SEC,
    ) + 60)).isoformat()
    stale = ctx.insert(arweave_tx_id=archive.PENDING_MARKER, last_archive_attempt=old)
    fresh = ctx.insert(arweave_tx_id=archive.PENDING_MARKER, last_archive_attempt=now.isoformat())
    undated = ctx.insert(arweave_tx_id=archive.PENDING_MARKER)
    completed = ctx.insert(arweave_tx_id="existing-tx", last_archive_attempt=old)

    assert asyncio.run(archive.reconcile_pending_archives()) == 1
    assert ctx.checked == ctx.retried == [stale]
    rows = {row["id"]: row for row in ctx.db.table("stories").select("*").execute().data}
    assert rows[stale]["arweave_tx_id"] is None
    assert rows[stale]["last_archive_attempt"] == old
    assert rows[fresh]["arweave_tx_id"] == rows[undated]["arweave_tx_id"] == archive.PENDING_MARKER
    assert rows[completed]["arweave_tx_id"] == "existing-tx"


@pytest.mark.parametrize("failed_stage", ["recovery", "candidates"])
def test_reconcile_preserves_database_error_fallbacks(context, monkeypatch, caplog, failed_stage):
    ctx = context
    story_id = ctx.insert()
    table = ctx.db.table

    def fail(stage):
        if stage == failed_stage:
            raise RuntimeError("database unavailable")

    monkeypatch.setattr(ctx.db, "table", lambda name: ObservedQuery(table(name), fail))
    assert asyncio.run(archive.reconcile_pending_archives()) == (1 if failed_stage == "recovery" else 0)
    assert ctx.retried == ([story_id] if failed_stage == "recovery" else [])
    assert "database unavailable" in caplog.text


def test_reconcile_without_key_skips_database(context, monkeypatch):
    monkeypatch.setattr(archive, "has_configured_key", lambda: False)
    monkeypatch.setattr(archive, "get_db", lambda: pytest.fail("No key must skip DB access"))

    assert asyncio.run(archive.reconcile_pending_archives()) == 0
    assert context.checked == context.retried == []


def test_reconcile_database_initialization_error_propagates(context, monkeypatch):
    def fail_get_db():
        raise RuntimeError("database initialization failed")

    monkeypatch.setattr(archive, "get_db", fail_get_db)
    with pytest.raises(RuntimeError, match="database initialization failed"):
        asyncio.run(archive.reconcile_pending_archives())
    assert context.checked == context.retried == []
