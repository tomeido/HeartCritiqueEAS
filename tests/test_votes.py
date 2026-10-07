"""Vote API behavior when cleanup removes a story during a request."""

from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from routers import votes
from services import threshold
from services.localdb import LocalClient


@pytest.fixture
def vote_api(monkeypatch):
    db = LocalClient(":memory:", engine="sqlite")
    monkeypatch.setattr(votes, "get_db", lambda: db)
    monkeypatch.setattr(threshold, "get_db", lambda: db)
    monkeypatch.setattr(votes, "_verify_token", lambda authorization: str(uuid4()))
    monkeypatch.setattr(threshold, "get_dynamic_base_threshold", lambda: {
        "threshold": 3, "active_voters": 0, "dynamic": False,
    })
    archived = []

    async def archive(story_id):
        archived.append(story_id)

    monkeypatch.setattr(votes, "archive_story", archive)
    app = FastAPI()
    app.include_router(votes.router)
    with TestClient(app) as client:
        yield client, db, archived


def make_story(db):
    return db.table("stories").insert({
        "category": "kindness", "body": "투표 테스트 본문", "citations": [],
    }).execute().data[0]["id"]


def test_vote_returns_404_if_story_disappears_after_insert(monkeypatch, vote_api):
    client, db, archived = vote_api
    story_id = make_story(db)
    followup_queries = []

    def delete_before_signals(requested_id):
        assert requested_id == story_id
        assert db.table("votes").select("id", count="exact").execute().count == 1
        db.table("stories").delete().eq("id", story_id).execute()
        assert db.table("votes").select("id", count="exact").execute().count == 0
        signals = threshold.gather_story_signals(story_id)
        assert signals == {}

        table = db.table

        def record_followup_query(name):
            followup_queries.append(name)
            return table(name)

        monkeypatch.setattr(db, "table", record_followup_query)
        return signals

    monkeypatch.setattr(votes, "gather_story_signals", delete_before_signals)
    response = client.post(f"/api/vote/{story_id}")

    assert response.status_code == 404
    assert response.json() == {"detail": "스토리를 찾을 수 없습니다"}
    assert followup_queries == []
    assert archived == []


def test_vote_for_missing_story_returns_404(vote_api):
    client, db, archived = vote_api
    response = client.post(f"/api/vote/{uuid4()}")

    assert response.status_code == 404
    assert response.json() == {"detail": "스토리를 찾을 수 없습니다"}
    assert db.table("votes").select("id", count="exact").execute().count == 0
    assert archived == []


def test_existing_story_vote_and_duplicate_response_are_preserved(monkeypatch, vote_api):
    client, db, archived = vote_api
    story_id = make_story(db)
    user_id = str(uuid4())
    monkeypatch.setattr(votes, "_verify_token", lambda authorization: user_id)

    response = client.post(f"/api/vote/{story_id}")
    assert response.status_code == 200
    assert response.json() == {
        "voted": True, "vote_count": 1, "threshold": 3,
        "default_threshold": votes.DEFAULT_THRESHOLD,
        "urgency": "normal", "urgency_reason": None,
    }
    assert db.table("stories").select("vote_count").eq("id", story_id).execute().data == [
        {"vote_count": 1},
    ]
    duplicate = client.post(f"/api/vote/{story_id}")
    assert duplicate.status_code == 409
    assert duplicate.json() == {"detail": "이미 투표하셨습니다"}
    assert db.table("votes").select("id", count="exact").execute().count == 1
    assert archived == []
