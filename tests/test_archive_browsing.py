"""검색 결과를 먼저 자르면 오래된 공개 기록과 내 투표가 사라지는 회귀를 방지한다."""

from uuid import UUID

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from routers import stories
from services import localdb, threshold, tracker


@pytest.fixture(params=["sqlite", "turso"])
def archive(request, monkeypatch):
    if localdb.resolve_engine(request.param) != request.param:
        pytest.skip(f"{request.param} 미설치")
    db = localdb.LocalClient(":memory:", engine=request.param)
    monkeypatch.setattr(stories, "get_db", lambda: db)
    monkeypatch.setattr(tracker, "get_db", lambda: db)
    monkeypatch.setattr(threshold, "DYNAMIC_THRESHOLD_ENABLED", False)
    app = FastAPI()
    app.include_router(stories.router)
    with TestClient(app) as client:
        yield client, db


def add(db, n, **overrides):
    row = {
        "id": str(UUID(int=n)), "category": "critique", "body": f"도서관 기록 {n}",
        "created_at": "2026-10-01T10:00:00Z",
    }
    return db.table("stories").insert({**row, **overrides}).execute().data[0]["id"]


def test_filters_apply_before_pagination_across_the_entire_archive(archive):
    client, db = archive
    old = add(db, 501, category="kindness", arweave_tx_id="tx", created_at="2024-01-01T00:00:00Z",
              poetic_reason="시간의 책장", vote_count=20)
    add(db, 1, arweave_tx_id="__pending__")
    for index in range(2, 204):
        add(db, index)
    for view in ("kindness", "archived"):
        response = client.get("/api/stories", params={"view": view, "q": "도서관", "limit": 1})
        assert response.headers["x-total-count"] == "1"
        assert [row["id"] for row in response.json()] == [old]
    assert client.get("/api/stories?q=책장").json()[0]["id"] == old
    assert client.get("/api/stories?q=***").json() == []
    assert client.get("/api/stories?offset=203").json()[0]["id"] == old
    assert client.get("/api/stories?offset=204").json() == []
    assert client.get("/api/stories?sort=oldest&limit=1").json()[0]["id"] == old
    assert client.get("/api/stories?sort=votes&limit=1").json()[0]["id"] == old
    first = client.get("/api/stories?view=critique&limit=100")
    second = client.get("/api/stories?view=critique&limit=100&offset=100")
    assert first.headers["x-total-count"] == second.headers["x-total-count"] == "203"
    assert [row["id"] for row in first.json() + second.json()] == [
        str(UUID(int=n)) for n in range(1, 201)
    ]
    assert first.json()[0]["arweave_tx_id"] is None
    for url in ("?offset=-1", "?sort=invalid", "?view=private"):
        assert client.get("/api/stories" + url).status_code == 422


def test_status_filter_counts_stories_not_matches(archive):
    client, db = archive
    add(db, 1)
    sid = add(db, 2)
    for n, status, code in [(1, "deleted", 404), (2, "deleted", 200), (3, "live", 200)]:
        db.table("citation_checks").insert({
            "story_id": sid, "url": f"https://example.org/{n}", "status": status,
            "http_code": code, "baseline_at": "2026-10-01T00:00:00Z",
        }).execute()
    for view in ("deleted", "live"):
        response = client.get("/api/stories", params={"view": view, "limit": 1})
        assert response.headers["x-total-count"] == "1"
        [match] = response.json()
        assert match["id"] == sid
        assert match["deleted_count"] == 2 and match["witnessed_deleted_count"] == 1
        assert match["live_count"] == 1 and match["citation_count"] == 3
        assert "citation_checks" not in match
    assert client.get("/api/stories?view=live&q=없는글").json() == []


def test_personal_views_never_fall_back_to_everyone(archive, monkeypatch):
    client, db = archive
    first, second = add(db, 1), add(db, 2)
    assert client.get("/api/stories?view=mine").status_code == 401
    actor = str(UUID(int=30))
    db.table("votes").insert([
        {"story_id": first, "user_id": str(UUID(int=31))},
        {"story_id": second, "user_id": actor},
    ]).execute()
    monkeypatch.setattr(stories, "_verify_token", lambda auth: actor)
    result = client.get("/api/stories?view=mine", headers={"Authorization": "Bearer token"})
    assert result.headers["vary"] == "Authorization"
    assert "no-store" in result.headers["cache-control"]
    assert [r["id"] for r in result.json()] == [second]
    assert actor not in result.text and "votes" not in result.json()[0]
    path = "/api/stories/lookup"
    assert client.post(path, json={"ids": []}).json() == []
    assert client.post(path, json={"ids": [first] * 101}).status_code == 422
    assert client.post(path, json={"ids": ["bogus"]}).status_code == 422
    lookup = client.post(path, json={"ids": [first, second, second], "q": "기록 2"})
    assert "no-store" in lookup.headers["cache-control"]
    assert [r["id"] for r in lookup.json()] == [second]


def test_count_change_invalidates_unchanged_first_page(archive):
    client, db = archive
    add(db, 1)
    path = "/api/stories?limit=1"
    first = client.get(path)
    add(db, 2)
    second = client.get(path, headers={"If-None-Match": first.headers["etag"]})
    assert second.status_code == 200 and first.json() == second.json()
    assert second.headers["x-total-count"] == "2"
    assert second.headers["etag"] != first.headers["etag"]


def test_detail_returns_only_public_projection(archive):
    client, db = archive
    sid = add(db, 1, last_archive_error="do-not-share", search_queries=["do-not-share"],
              citations=[{"uri": "https://example.org", "body": "do-not-share"}])
    db.table("citation_checks").insert({"url": "https://example.org", "story_id": sid}).execute()
    result = client.get("/api/stories/" + sid)
    assert result.status_code == 200
    assert "do-not-share" not in result.text
    assert result.json()["citations"][0]["track_status"] == "unchecked"


def test_supabase_out_of_range_keeps_filtered_total(monkeypatch):
    """PostgREST 416 뒤에도 필터를 잃지 않고 빈 페이지와 전체 건수를 제공한다."""
    from postgrest.exceptions import APIError

    from services import story_reader

    db = localdb.LocalClient(":memory:", engine="sqlite")
    add(db, 1, category="kindness")
    add(db, 2)
    query_type = type(db.table("stories"))
    execute = query_type.execute
    offsets = []

    def with_range_error(self):
        offsets.append(self._offset)
        if self._offset:
            raise APIError({"code": "PGRST103", "message": "Requested range not satisfiable"})
        return execute(self)

    monkeypatch.setattr(query_type, "execute", with_range_error)
    page = story_reader.read_story_page(db, view="kindness", offset=3)
    assert page.items == [] and page.total == 1
    assert offsets == [3, 0]
