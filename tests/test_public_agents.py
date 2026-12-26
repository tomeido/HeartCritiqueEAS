"""MCP SDK, A2A와 REST가 같은 공개 기록을 인용하고 관측 외의 작업을 하지 않는지 대조한다."""

import asyncio
import json
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

import main
from app.a2a import handlers
from services import db, threshold
from services.localdb import LocalClient

ORIGIN = "https://archive.example.org"
SID = str(UUID(int=1))
PRIVATE = "never-in-public-output"


@pytest.fixture()
def archive(monkeypatch):
    storage = LocalClient(":memory:", engine="sqlite")
    monkeypatch.setattr(db, "_client", storage)
    monkeypatch.setattr(threshold, "DYNAMIC_THRESHOLD_ENABLED", False)
    monkeypatch.setenv("PUBLIC_BASE_URL", ORIGIN + "/")
    monkeypatch.setattr(handlers, "get_repository", lambda: pytest.fail("검색이 기억 DB에 접근함"))
    storage.table("stories").insert({
        "id": SID, "category": "kindness", "created_at": "2026-10-08T00:00:00Z",
        "body": "도서관에서 찾은 이야기\n두 번째 줄", "arweave_tx_id": "__pending__",
        "arweave_url": PRIVATE, "last_archive_error": PRIVATE,
        "citations": [
            {"title": "원본 글", "uri": "https://example.org/post", "body": PRIVATE},
            {"title": "접근 불가", "uri": "https://example.org/missing"},
            {"title": "링크", "uri": "javascript:alert(1)"},
        ],
    }).execute()
    storage.table("stories").insert({
        "id": str(UUID(int=2)), "category": "critique", "created_at": "2026-10-07T00:00:00Z",
        "body": "공개 이야기", "poetic_reason": "도서관 생각",
    }).execute()
    storage.table("citation_checks").insert([
        {"story_id": SID, "url": "https://example.org/post", "status": "deleted", "http_code": 410,
         "last_checked": "2026-10-09T00:00:00Z", "baseline_at": "2026-10-07T12:00:00Z"},
        {"story_id": SID, "url": "https://example.org/missing", "status": "deleted", "http_code": 404},
    ]).execute()
    storage.table("captured_posts").insert({"url": "https://example.org/post", "source": "test", "body_text": PRIVATE}).execute()
    yield storage
    storage._conn.close()


def rpc(data, method="SendMessage"):
    part = {"text": data} if isinstance(data, str) else {"data": data}
    return {
        "id": 3, "jsonrpc": "2.0", "method": method,
        "params": {"message": {"messageId": str(uuid4()), "role": "ROLE_USER", "parts": [part]}},
    }


def test_agent_schema_can_only_read_the_public_archive(archive, monkeypatch):
    with TestClient(main.app, base_url=ORIGIN) as client:
        assert ORIGIN + "/openapi-public.json" in client.get("/llms.txt").text
        spec = client.get("/openapi-public.json", headers={"host": "other.invalid"}).json()
        assert spec["servers"] == [{"url": ORIGIN}]
        paths = spec["paths"]
        assert set(paths) == {"/api/search", "/api/stories/{story_id}/evidence"}
        assert all(list(operations) == ["get"] for operations in paths.values())
        assert "securitySchemes" not in spec["components"]
        assert set(spec["components"]["schemas"]) == {
            "SearchHit", "SearchResults", "Source", "Evidence", "Document",
            "ValidationError", "HTTPValidationError",
        }
        full = client.get("/openapi.json").json()
        assert "/api/events" in full["paths"]
        for route, operations in paths.items():
            assert operations == full["paths"][route]
        # 데모와 자체 설치에서 첫 번째 요청의 호스트가 다른 클라이언트에 남아서는 안 된다.
        monkeypatch.delenv("PUBLIC_BASE_URL")
        other = client.get("/openapi-public.json", headers={"host": "localhost:8090"}).json()
        assert other["servers"] == [{"url": "https://localhost:8090"}]


def test_read_only_api_and_a2a_are_consistent(archive):
    with TestClient(main.app, base_url=ORIGIN) as client:
        assert client.get("/.well-known/agent-card.json").json()["documentationUrl"] == ORIGIN + "/llms.txt"
        index = client.get("/llms.txt", headers={"x-forwarded-host": "invalid.example"})
        assert index.headers["content-type"].startswith("text/plain")
        assert ORIGIN + "/mcp" in index.text and "invalid.example" not in index.text
        assert client.get("/openapi.json").json()["paths"]["/api/search"]["get"]["operationId"] == "searchPublicStories"
        assert client.get("/api/search?view=mine").status_code == 422
        assert client.get("/api/search?limit=500").status_code == 422
        assert client.get("/api/search?query=" + PRIVATE).json()["results"] == []
        assert client.get(f"/api/stories/{uuid4()}/evidence").status_code == 404
        first = client.get("/api/search?query=도서관&limit=1").json()
        assert first["total"] == 2 and first["next_offset"] == 1
        second = client.get("/api/search?query=도서관&limit=1&offset=1").json()
        assert second["results"][0]["excerpt"] == "해설 · 도서관 생각" and second["next_offset"] is None
        hit = first["results"][0]
        assert hit["id"] == SID and hit["url"] == f"{ORIGIN}/s/{SID}" and not hit["archived"]
        doc = client.get(f"/api/stories/{SID}/evidence").json()
        assert doc["url"] == hit["url"]
        assert doc["metadata"]["verify_url"] is None
        sources = doc["metadata"]["sources"]
        assert [s["witnessed_deletion"] for s in sources] == [True, False, False]
        assert sources[2]["url"] is None and sources[2]["status"] == "unchecked"
        assert PRIVATE not in json.dumps(doc)
        for part, expected in [
            ({"intent": "SEARCH", "query": "도서관", "limit": 1}, first),
            ("검색 도서관", client.get("/api/search?query=도서관").json()),
            ({"intent": "FETCH", "id": SID}, doc),
            ("fetch " + SID, doc),
        ]:
            result = client.post("/a2a", json=rpc(part)).json()["result"]
            assert result["message"]["parts"][1]["data"] == expected
        for data in [{"intent": "FETCH", "id": "invalid"}, {"intent": "SEARCH", "view": "mine"}]:
            assert client.post("/a2a", json=rpc(data)).json()["error"]["code"] == -32602
        stream = client.post("/a2a", json=rpc("읽기 " + SID, "message/stream"))
        event = json.loads(stream.text.removeprefix("data: "))
        assert event["result"]["message"]["parts"][1]["data"] == doc
    assert archive.table("votes").select("id").execute().data == []
    assert len(archive.table("citation_checks").select("id").execute().data) == 2


def test_official_mcp_client_can_search_and_fetch_without_network(archive):
    async def check():
        async with main.app.router.lifespan_context(main.app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=main.app), base_url=ORIGIN
            ) as http:
                async with streamable_http_client(ORIGIN + "/mcp", http_client=http) as (read, write, _):
                    async with ClientSession(read, write) as client:
                        info = await client.initialize()
                        assert info.serverInfo.name == "Heart & Critique"
                        tools = (await client.list_tools()).tools
                        assert {tool.name for tool in tools} == {"search", "fetch"}
                        assert all(tool.annotations.readOnlyHint for tool in tools)
                        page = await client.call_tool("search", {"query": "도서관", "view": "deleted"})
                        assert not page.isError
                        assert page.structuredContent == json.loads(page.content[0].text)
                        expected = (await http.get("/api/search?query=도서관&view=deleted")).json()
                        assert page.structuredContent == expected
                        [result] = expected["results"]
                        doc = await client.call_tool("fetch", {"id": result["id"]})
                        assert not doc.isError
                        assert doc.structuredContent == (await http.get(f"/api/stories/{SID}/evidence")).json()
                        assert PRIVATE not in doc.content[0].text
                        for name, arguments in [("search", {"query": "", "view": "mine"}),
                                                ("fetch", {"id": str(uuid4())}), ("fetch", {"id": "http://x"})]:
                            bad = await client.call_tool(name, arguments)
                            assert bad.isError
    asyncio.run(asyncio.wait_for(check(), timeout=15))


def test_mcp_checks_host_and_origin(archive):
    body = {"id": 1, "jsonrpc": "2.0", "method": "tools/list"}
    headers = {"Accept": "application/json, text/event-stream"}
    with TestClient(main.app, base_url=ORIGIN, headers=headers) as client:
        assert client.post("/mcp", json=body, headers={"Origin": ORIGIN}).status_code == 200
        assert client.post("/mcp", json=body, headers={"Origin": "https://wrong.example"}).status_code == 403
        assert client.post("/mcp", json=body, headers={"Host": "wrong.example"}).status_code == 421
        assert client.post("/mcp", content=b"x"*70000, headers={"Content-Type": "application/json"}).status_code == 413


def test_absent_tracking_service_does_not_look_like_a_clean_check(archive, monkeypatch):
    from services import story_reader

    def unavailable(*args):
        raise RuntimeError("tracking offline")

    monkeypatch.setattr(story_reader, "_get_list_status_map", unavailable)
    monkeypatch.setattr(story_reader, "get_status_map", unavailable)
    with TestClient(main.app, base_url=ORIGIN) as client:
        hits = client.get("/api/search").json()["results"]
        assert hits and not hits[0]["tracking_available"]
        record = client.get(f"/api/stories/{SID}/evidence").json()
        assert not record["metadata"]["tracking_available"]
        assert record["text"] and "tracking offline" not in json.dumps(record)
