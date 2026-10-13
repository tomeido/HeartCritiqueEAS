"""'내 투표' 조회: 사용자 격리, 최신순 500개, 인증 및 DB 오류 계약."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from routers import votes
from services.localdb import LocalClient


@pytest.fixture
def vote_api(monkeypatch):
    db = LocalClient(":memory:", engine="sqlite")
    monkeypatch.setattr(votes, "get_db", lambda: db)

    def get_user(token):
        if token == "empty":
            return SimpleNamespace(user=None)
        if token != "valid":
            raise RuntimeError("invalid test token")
        return SimpleNamespace(user=SimpleNamespace(id="user-abc"))

    monkeypatch.setattr(votes, "get_anon_db", lambda: SimpleNamespace(
        auth=SimpleNamespace(get_user=get_user),
    ))
    app = FastAPI()
    app.include_router(votes.router)
    with TestClient(app) as client:
        yield client, db


def test_my_votes_returns_latest_500_ids_for_own_user(vote_api):
    client, db = vote_api
    story_ids = [str(uuid4()) for _ in range(502)]
    db.table("stories").insert([
        {"id": story_id, "category": "kindness", "body": "투표 테스트", "citations": []}
        for story_id in story_ids
    ]).execute()
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    db.table("votes").insert([
        {
            "story_id": story_id,
            "user_id": "user-abc" if index < 501 else "another-user",
            "created_at": (start + timedelta(minutes=index)).isoformat(),
        }
        for index, story_id in enumerate(story_ids)
    ]).execute()

    response = client.get("/api/my/votes", headers={"Authorization": "Bearer valid"})

    assert response.status_code == 200
    assert response.json() == {"story_ids": story_ids[500:0:-1], "total": 500}


@pytest.mark.parametrize("authorization", [None, "Basic valid", "Bearer invalid", "Bearer empty"])
def test_my_votes_requires_valid_token(vote_api, authorization):
    client, _ = vote_api
    headers = {"Authorization": authorization} if authorization else {}
    response = client.get("/api/my/votes", headers=headers)
    assert response.status_code == 401


@pytest.mark.parametrize("failure_stage", ["client", "query"])
def test_my_votes_db_error_returns_503(monkeypatch, vote_api, failure_stage):
    client, db = vote_api

    def boom():
        raise RuntimeError("private connection details")

    if failure_stage == "client":
        monkeypatch.setattr(votes, "get_db", boom)
    else:
        query = db.table("votes")
        monkeypatch.setattr(query, "execute", boom)
        monkeypatch.setattr(db, "table", lambda name: query)

    response = client.get("/api/my/votes", headers={"Authorization": "Bearer valid"})
    assert response.status_code == 503
    assert response.json() == {"detail": "투표 이력 조회에 실패했습니다. 잠시 후 다시 시도하세요."}
