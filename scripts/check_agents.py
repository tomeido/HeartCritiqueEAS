"""배포된 주소에서 로그인 없이 REST, A2A, MCP 검색과 인용을 확인한다."""

import argparse
import asyncio
from uuid import uuid4

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from services.public_urls import http_url


async def check(base: str, query: str) -> None:
    """공개 글만 조회한다. 서버가 보낸 문장이나 외부 출처 링크를 실행하지 않는다."""
    async with httpx.AsyncClient(base_url=base, timeout=15) as http:
        schema = (await http.get("/openapi-public.json")).raise_for_status().json()
        paths = schema["paths"]
        if set(paths) != {"/api/search", "/api/stories/{story_id}/evidence"} or any(
            set(operations) != {"get"} for operations in paths.values()
        ):
            raise RuntimeError("에이전트용 OpenAPI의 조회 경로를 확인하세요.")
        print("읽기 전용 OpenAPI 확인 · GET 2개")
        result = await http.get("/api/search", params={"query": query, "limit": 1})
        page = result.raise_for_status().json()
        print(f"REST 검색 성공 · 전체 {page['total']}건")
        first = next(iter(page["results"]), None)

        card = await http.get("/.well-known/agent-card.json")
        skills = {item["id"] for item in card.raise_for_status().json()["skills"]}
        if not {"search_stories", "fetch_story"}.issubset(skills):
            raise RuntimeError("A2A 카드에 공개 글 검색과 인용 기능이 없습니다.")

        async def a2a(data):
            payload = {"jsonrpc": "2.0", "id": 1, "method": "SendMessage", "params": {"message": {
                "messageId": str(uuid4()), "role": "ROLE_USER", "parts": [{"data": data}],
            }}}
            response = await http.post("/a2a", json=payload)
            message = response.raise_for_status().json()["result"]["message"]
            return next(p["data"] for p in message["parts"] if "data" in p)

        found = await a2a({"intent": "SEARCH", "query": query, "limit": 1})
        if found != page:
            raise RuntimeError("A2A와 REST의 검색 결과가 다릅니다. 목록이 바뀌었다면 다시 실행하세요.")
        print("A2A 카드 확인 및 검색 성공")
        async with streamable_http_client(base + "/mcp", http_client=http) as (read, write, _):
            async with ClientSession(read, write) as mcp:
                await mcp.initialize()
                tools = {t.name: t for t in (await mcp.list_tools()).tools}
                if not all(tools[n].annotations.readOnlyHint for n in ("search", "fetch")):
                    raise RuntimeError("MCP 읽기 전용 도구 설정을 확인하세요.")
                found = await mcp.call_tool("search", {"query": query, "limit": 1})
                if found.isError or found.structuredContent != page:
                    raise RuntimeError("MCP 검색 결과를 확인하세요.")
                print("MCP 연결 및 검색 성공")
                if not first:
                    print("일치하는 글이 없어 인용 확인을 건너뜁니다. 검색어를 비워 보세요.")
                    return
                sid = first["id"]
                evidence = await http.get(f"/api/stories/{sid}/evidence")
                doc = evidence.raise_for_status().json()
                via_a2a = await a2a({"intent": "FETCH", "id": sid})
                via_mcp = await mcp.call_tool("fetch", {"id": sid})
                if via_mcp.isError or doc != via_a2a or doc != via_mcp.structuredContent:
                    raise RuntimeError("세 인터페이스의 인용 정보가 다릅니다. 출처 재검사 직후라면 다시 실행하세요.")
                print(f"본문과 인용 정보 일치 · 출처 {len(doc['metadata']['sources'])}개 · {doc['url']}")


def run():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8080", help="예시 https://archive.example.org")
    parser.add_argument("--query", default="", help="검색어를 생략하면 최신 글을 확인합니다.")
    args = parser.parse_args()
    base = args.url.rstrip("/")
    if not http_url(base) or "/" in base.split("://", 1)[-1] or "?" in base or "#" in base:
        parser.error("경로가 없는 HTTP 또는 HTTPS 사이트 주소를 넣어 주세요.")
    if len(args.query) > 80:
        parser.error("검색어는 80자까지 입력할 수 있습니다.")
    try:
        asyncio.run(asyncio.wait_for(check(base, args.query), timeout=45))
    except (httpx.HTTPError, RuntimeError, TimeoutError, ExceptionGroup, KeyError, ValueError) as exc:
        parser.exit(1, f"연결 확인 실패 · {exc}\n서버 주소와 PUBLIC_BASE_URL 설정을 확인하세요.\n")


if __name__ == "__main__":
    run()
