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


def test_stale_vote_count_does_not_overwrite_newer_count(monkeypatch, vote_api):
    client, db, archived = vote_api
    story_id = make_story(db)

    def signals_before_concurrent_vote(requested_id):
        signals = threshold.gather_story_signals(requested_id)
        assert signals["vote_count"] == 1
        # 먼저 조회한 요청의 갱신 전에 다른 투표가 더 높은 캐시를 기록한다.
        db.table("votes").insert({
            "story_id": story_id, "user_id": str(uuid4()),
        }).execute()
        db.table("stories").update({"vote_count": 2}).eq("id", story_id).execute()
        return signals

    monkeypatch.setattr(votes, "gather_story_signals", signals_before_concurrent_vote)
    response = client.post(f"/api/vote/{story_id}")

    assert response.status_code == 200
    assert response.json()["vote_count"] == 1
    assert db.table("stories").select("vote_count").eq("id", story_id).execute().data == [
        {"vote_count": 2},
    ]
    assert db.table("votes").select("id", count="exact").execute().count == 2
    assert archived == []


@pytest.mark.parametrize("final_count,already_archived,should_archive", [
    (2, False, False),
    (3, False, True),
    (4, False, True),
    (3, True, False),
])
def test_vote_preserves_archive_threshold_gate(
    vote_api, final_count, already_archived, should_archive,
):
    client, db, archived = vote_api
    story_id = make_story(db)
    for _ in range(final_count - 1):
        db.table("votes").insert({
            "story_id": story_id, "user_id": str(uuid4()),
        }).execute()
    if already_archived:
        db.table("stories").update({"arweave_tx_id": "test-archive"}).eq(
            "id", story_id,
        ).execute()

    response = client.post(f"/api/vote/{story_id}")

    assert response.status_code == 200
    assert response.json()["vote_count"] == final_count
    assert response.json()["threshold"] == 3
    assert archived == ([story_id] if should_archive else [])


@pytest.mark.parametrize("error_kind", ["api", "unexpected"])
def test_vote_insert_failure_returns_503_without_followup(monkeypatch, vote_api, error_kind):
    client, db, archived = vote_api
    story_id = make_story(db)
    table = db.table
    queries = []
    error = (
        votes.APIError({"message": "test DB unavailable", "code": "XX000"})
        if error_kind == "api" else RuntimeError("test DB unavailable")
    )

    class FailedInsert:
        def insert(self, payload):
            return self

        def execute(self):
            raise error

    def fail_votes_table(name):
        queries.append(name)
        return FailedInsert() if name == "votes" else table(name)

    def unexpected_signals(requested_id):
        pytest.fail("삽입 실패 뒤에는 신호 조회를 수행하면 안 됩니다")

    monkeypatch.setattr(db, "table", fail_votes_table)
    monkeypatch.setattr(votes, "gather_story_signals", unexpected_signals)
    response = client.post(f"/api/vote/{story_id}")

    assert response.status_code == 503
    assert response.json() == {"detail": "투표 처리에 실패했습니다. 잠시 후 다시 시도하세요."}
    assert queries == ["votes"]
    assert table("votes").select("id", count="exact").execute().count == 0
    assert table("stories").select("vote_count").eq("id", story_id).execute().data == [
        {"vote_count": 0},
    ]
    assert archived == []
