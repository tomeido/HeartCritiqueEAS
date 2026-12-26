"""실사용 요청의 HTTP 집계가 원문, 검색어, IP, 글 번호를 내보내지 않도록 고정한다."""

import io
import json
import sys

from scripts import usage_report

SID = "00000000-0000-0000-0000-000000000001"


def line(path, code=200, method="GET"):
    return f'INFO:     192.0.2.18:4123 - "{method} {path} HTTP/1.1" {code} response\n'


def test_counts_http_responses_and_ignores_background_and_unknown_routes():
    result = usage_report.summarize([
        line("/", 304), line("/api/stories?q=&limit=10"), line("/api/stories?view=kindness&q=test"),
        line("/api/stories/" + SID), line("/api/stories/" + SID + "/evidence", 404),
        line("/s/" + SID, 307), line("/api/vote/" + SID, 409, "POST"),
        line("/feed/search.xml?q=test"), line("/mcp", 202, "POST"), line("/a2a", 500, "POST"),
        line("/.well-known/agent.json"), line("/.well-known/agent-card.json"),
        line("/health"), line("/api/vote/" + SID + "/status"), line("/api/stats"),
        line("/api/stories?value=q=test", method="OPTIONS"), line("/mcp"), line("/missing", 404),
        'INFO:     unrelated "GET / HTTP/1.1" 200\n', "private log text\n",
    ])
    assert result["http_requests"] == 12
    counts = result["by_route"]
    for name in ("home", "list", "search", "story", "feed", "mcp"):
        assert counts[name]["2xx+304"] == 1
    assert counts["agent_card"]["2xx+304"] == 2
    assert counts["share"]["other_3xx"] == 1
    assert counts["rest_evidence"]["4xx"] == counts["vote"]["4xx"] == 1
    assert counts["a2a"]["5xx"] == 1


def test_report_only_emits_aggregate_counters(monkeypatch, capsys):
    for flags in ([], ["--json"]):
        logs = line("/api/search?query=private-keyword") + line("/s/" + SID) + "private log text\n"
        monkeypatch.setattr(sys, "argv", ["usage_report", *flags])
        monkeypatch.setattr(sys, "stdin", io.StringIO(logs))
        usage_report.run()
        out, err = capsys.readouterr()
        assert not err
        assert all(value not in out for value in (SID, "192.0.2.18", "private", "/api/"))
        if flags:
            assert json.loads(out)["by_route"]["rest_search"]["2xx+304"] == 1
        else:
            assert "HTTP 요청 2건" in out
