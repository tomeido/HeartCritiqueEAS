"""투표 의존성이 지연되어도 별도 이벤트루프 작업은 진행되어야 한다."""

import asyncio
import threading
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import BackgroundTasks

from routers import votes


@pytest.mark.parametrize("slow_stage", ["auth", "get_db", "insert", "signals", "count_update"])
def test_vote_dependencies_leave_event_loop_responsive(monkeypatch, slow_stage):
    async def exercise():
        loop = asyncio.get_running_loop()
        entered = asyncio.Event()
        released = threading.Event()
        observations = []

        async def unrelated_work():
            await entered.wait()
            released.set()

        def pause(stage):
            if stage == slow_stage:
                # 별도 루프 작업만 블로킹 의존성을 해제할 수 있다.
                # 의존성이 루프에서 실행되면 해제되지 않고 시간 초과가 난다.
                loop.call_soon_threadsafe(entered.set)
                observations.append(released.wait(timeout=1))

        class Query:
            def insert(self, payload):
                self.stage = "insert"
                return self

            def update(self, payload):
                self.stage = "count_update"
                return self

            def eq(self, *args):
                return self

            def lt(self, *args):
                return self

            def execute(self):
                pause(self.stage)
                return SimpleNamespace(data=[])

        def get_user(token):
            assert token == "test-token"
            pause("auth")
            return SimpleNamespace(user=SimpleNamespace(id=str(uuid4())))

        def get_db():
            pause("get_db")
            return SimpleNamespace(table=lambda name: Query())

        def signals(story_id):
            pause("signals")
            return {"vote_count": 1, "threshold": 3, "urgency": "normal"}

        monkeypatch.setattr(votes, "get_anon_db", lambda: SimpleNamespace(
            auth=SimpleNamespace(get_user=get_user),
        ))
        monkeypatch.setattr(votes, "get_db", get_db)
        monkeypatch.setattr(votes, "gather_story_signals", signals)
        progress = asyncio.create_task(unrelated_work())
        background_tasks = BackgroundTasks()
        try:
            result = await votes.vote(str(uuid4()), background_tasks, "Bearer test-token")
        finally:
            progress.cancel()
            await asyncio.gather(progress, return_exceptions=True)

        assert observations == [True], f"Vote {slow_stage} blocked the event loop"
        assert result["voted"] is True
        assert result["vote_count"] == 1
        assert background_tasks.tasks == []

    asyncio.run(exercise())


@pytest.mark.parametrize("endpoint,slow_stage", [
    (endpoint, stage)
    for endpoint in ("my_votes", "vote_status")
    for stage in ("anon_client", "auth", "get_db", "query")
] + [("vote_status", "signals")])
def test_vote_reads_leave_event_loop_responsive(monkeypatch, endpoint, slow_stage):
    async def exercise():
        loop = asyncio.get_running_loop()
        entered = asyncio.Event()
        released = threading.Event()
        observations = []
        story_id = str(uuid4())

        async def unrelated_work():
            await entered.wait()
            released.set()

        def pause(stage):
            if stage == slow_stage:
                # 해제 신호를 별도 coroutine만 보내므로 루프에서 실행되는 I/O는 실패한다.
                loop.call_soon_threadsafe(entered.set)
                observations.append(released.wait(timeout=1))

        class Query:
            def select(self, *args, **kwargs):
                return self

            def eq(self, *args):
                return self

            def order(self, *args, **kwargs):
                return self

            def limit(self, *args):
                return self

            def execute(self):
                pause("query")
                return SimpleNamespace(data=[{"story_id": story_id, "id": "vote-id"}])

        def get_user(token):
            assert token == "test-token"
            pause("auth")
            return SimpleNamespace(user=SimpleNamespace(id="test-user"))

        def get_anon_db():
            pause("anon_client")
            return SimpleNamespace(auth=SimpleNamespace(get_user=get_user))

        def get_db():
            pause("get_db")
            return SimpleNamespace(table=lambda name: Query())

        def signals(requested_id):
            assert requested_id == story_id
            pause("signals")
            return {"vote_count": 1, "threshold": 3, "urgency": "normal"}

        monkeypatch.setattr(votes, "get_anon_db", get_anon_db)
        monkeypatch.setattr(votes, "get_db", get_db)
        monkeypatch.setattr(votes, "gather_story_signals", signals)
        progress = asyncio.create_task(unrelated_work())
        try:
            if endpoint == "my_votes":
                result = await votes.my_votes("Bearer test-token")
                assert result == {"story_ids": [story_id], "total": 1}
            else:
                result = await votes.vote_status(story_id, "Bearer test-token")
                assert result["already_voted"] is True
                assert result["vote_count"] == 1
        finally:
            released.set()
            progress.cancel()
            await asyncio.gather(progress, return_exceptions=True)

        assert observations == [True], f"{endpoint} {slow_stage} blocked the event loop"

    asyncio.run(exercise())
