"""투표 상태 조회의 선택 인증과 사용자·스토리별 투표 여부 계약."""

from types import SimpleNamespace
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
    monkeypatch.setattr(threshold, "get_dynamic_base_threshold", lambda: {
        "threshold": 3, "active_voters": 0, "dynamic": False,
    })

    def get_user(token):
        if token == "empty":
            return SimpleNamespace(user=None)
        if token not in ("user-a", "user-b"):
            raise RuntimeError("invalid test token")
        return SimpleNamespace(user=SimpleNamespace(id=token))

    monkeypatch.setattr(votes, "get_anon_db", lambda: SimpleNamespace(
        auth=SimpleNamespace(get_user=get_user),
    ))
    story_ids = [row["id"] for row in db.table("stories").insert([
        {"category": "kindness", "body": "첫 번째 스토리", "citations": []},
        {"category": "kindness", "body": "두 번째 스토리", "citations": []},
    ]).execute().data]
    db.table("votes").insert([
        {"story_id": story_ids[0], "user_id": "user-a"},
        {"story_id": story_ids[1], "user_id": "user-b"},
    ]).execute()
    app = FastAPI()
    app.include_router(votes.router)
    with TestClient(app) as client:
        yield client, story_ids


@pytest.mark.parametrize("authorization,story_index,already_voted", [
    ("Bearer user-a", 0, True),
    ("Bearer user-a", 1, False),
    ("Bearer user-b", 0, False),
    ("Bearer user-b", 1, True),
    (None, 0, False),
    ("Basic user-a", 0, False),
    ("Bearer invalid", 0, False),
    ("Bearer empty", 0, False),
])
def test_vote_status_preserves_optional_auth_and_vote_scope(
    vote_api, authorization, story_index, already_voted,
):
    client, story_ids = vote_api
    headers = {"Authorization": authorization} if authorization else {}
    response = client.get(f"/api/vote/{story_ids[story_index]}/status", headers=headers)

    assert response.status_code == 200
    assert response.json() == {
        "vote_count": 1, "threshold": 3, "default_threshold": votes.DEFAULT_THRESHOLD,
        "urgency": "normal", "urgency_reason": None,
        "deleted_count": 0, "blocked_count": 0, "already_voted": already_voted,
    }


def test_vote_status_rejects_invalid_uuid_before_dependencies(monkeypatch, vote_api):
    client, _ = vote_api

    def unexpected_call(*args):
        pytest.fail("잘못된 UUID는 DB/Auth를 호출하기 전에 거절해야 합니다")

    monkeypatch.setattr(votes, "get_db", unexpected_call)
    monkeypatch.setattr(votes, "get_anon_db", unexpected_call)
    monkeypatch.setattr(votes, "gather_story_signals", unexpected_call)
    response = client.get("/api/vote/not-a-uuid/status", headers={"Authorization": "Bearer user-a"})
    assert response.status_code == 404
    assert response.json() == {"detail": "스토리를 찾을 수 없습니다"}


def test_vote_status_preserves_empty_signals_defaults(vote_api):
    client, _ = vote_api
    response = client.get(f"/api/vote/{uuid4()}/status")

    assert response.status_code == 200
    assert response.json() == {
        "vote_count": 0, "threshold": votes.DEFAULT_THRESHOLD,
        "default_threshold": votes.DEFAULT_THRESHOLD, "urgency": "normal",
        "urgency_reason": None, "deleted_count": 0, "blocked_count": 0,
        "already_voted": False,
    }
