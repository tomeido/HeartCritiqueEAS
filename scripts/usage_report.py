"""Uvicorn 접근 로그를 표준 입력에서 읽어 기능별 HTTP 요청 수만 집계한다."""

import argparse
import json
import re
import sys
from collections.abc import Iterable

# Compose의 --no-color --no-log-prefix 형식. IP, 검색어, 본문을 출력하거나 저장하지 않는다.
_REQUEST = re.compile(
    r'^\s*INFO:\s+\S+ - "(GET|POST) (/[^?\s"]*)(?:\?([^\s"]*))? HTTP/[\d.]+" ([2-5]\d\d)\b'
)
_ID = r"[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}"
_ROUTES = {
    ("GET", "/"): "home",
    ("GET", "/read"): "reader",
    ("GET", "/api/stories"): "list",
    ("POST", "/api/stories/lookup"): "bookmarks",
    ("GET", "/api/search"): "rest_search",
    ("GET", "/llms.txt"): "llms",
    ("GET", "/openapi.json"): "openapi",
    ("GET", "/openapi-public.json"): "agent_schema",
    ("GET", "/.well-known/agent-card.json"): "agent_card",
    ("GET", "/.well-known/agent.json"): "agent_card",
    ("POST", "/mcp"): "mcp",
    ("POST", "/a2a"): "a2a",
}
_PATTERNS = [
    ("GET", re.compile(r"/feed/(?:all|search|archived|deleted|extreme)\.xml"), "feed"),
    ("GET", re.compile(f"/s/{_ID}"), "share"),
    ("GET", re.compile(f"/api/stories/{_ID}"), "story"),
    ("GET", re.compile(f"/api/stories/{_ID}/evidence"), "rest_evidence"),
    ("POST", re.compile(f"/api/vote/{_ID}"), "vote"),
]
_LABELS = {
    "home": "첫 화면", "reader": "가벼운 목록", "list": "목록", "search": "목록 검색", "story": "상세 조회",
    "bookmarks": "저장함 조회", "share": "공유 링크", "feed": "Atom", "vote": "투표 요청",
    "llms": "llms.txt", "openapi": "전체 OpenAPI", "agent_schema": "공개 OpenAPI", "agent_card": "A2A 카드",
    "rest_search": "REST 검색", "rest_evidence": "REST 인용", "mcp": "MCP", "a2a": "A2A",
}
_COLUMNS = ("2xx+304", "other_3xx", "4xx", "5xx")


def summarize(lines: Iterable[str]) -> dict:
    counts = {name: dict.fromkeys(_COLUMNS, 0) for name in _LABELS}
    total = 0
    for line in lines:
        match = _REQUEST.match(line)
        if not match:
            continue
        method, path, query, status = match.groups()
        name = _ROUTES.get((method, path))
        if name == "list" and re.search(r"(?:^|&)q=[^&]", query or ""):
            name = "search"
        if not name:
            name = next((key for verb, pattern, key in _PATTERNS
                         if method == verb and pattern.fullmatch(path)), None)
        if not name:
            continue
        column = _COLUMNS[0] if status == "304" else _COLUMNS[int(status[0]) - 2]
        counts[name][column] += 1
        total += 1
    return {"http_requests": total, "by_route": counts}


def run():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="자동 비교용 JSON으로 출력")
    args = parser.parse_args()
    report = summarize(sys.stdin)
    if args.json:
        print(json.dumps(report))
        return
    print(f"분류한 HTTP 요청 {report['http_requests']}건 · 한 사람이 여러 번 요청할 수 있습니다.")
    print("기능\t2xx·304\t기타 3xx\t4xx\t5xx")
    for name, codes in report["by_route"].items():
        if any(codes.values()):
            print(_LABELS[name], *codes.values(), sep="\t")
    if not report["http_requests"]:
        print("일치하는 요청이 없습니다. 로그 기간과 Uvicorn 출력 형식을 확인하세요.")


if __name__ == "__main__":
    run()
