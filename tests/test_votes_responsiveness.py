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
