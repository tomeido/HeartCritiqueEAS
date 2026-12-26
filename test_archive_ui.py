"""실제 데모 API와 브라우저를 함께 검증한다. python test_archive_ui.py 로 실행."""

import argparse
import os
import socket
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from threading import Thread
from urllib.parse import parse_qs, urlparse
from uuid import UUID


@contextmanager
def demo_server():
    """테스트가 미리 할당한 루프백 포트를 사용한다. 운영 환경 파일은 읽지 않는다."""
    import uvicorn
    from scripts.demo import create_demo

    app = create_demo()
    from services.db import get_db

    # 긴 출처 제목이 320px 화면에서 검사 기록 버튼을 밀어내던 사례를 재현한다.
    sid = str(UUID(int=1))
    db = get_db()
    sources = db.table("stories").select("citations").eq("id", sid).execute().data[0]["citations"]
    sources[0]["title"] = "긴 출처 제목과 공백 없는 식별자 " + "A" * 64
    db.table("stories").update({"citations": sources}).eq("id", sid).execute()
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning", ws="none"))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        thread = Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 10
            while not server.started:
                if not thread.is_alive() or time.monotonic() > deadline:
                    raise RuntimeError("데모 서버가 시작되지 않았습니다.")
                time.sleep(0.01)
            yield f"http://127.0.0.1:{sock.getsockname()[1]}"
        finally:
            server.should_exit = True
            thread.join(timeout=5)


def check_reading(browser, origin, expect):
    chromium = browser.browser_type.name == "chromium"
    page = browser.new_page(
        viewport={"width": 390, "height": 844}, locale="ko-KR", reduced_motion="reduce",
        permissions=["clipboard-read", "clipboard-write"] if chromium else None,
    )
    if not chromium:
        # 클립보드 권한 설정은 Chromium에서 검증하고 나머지 엔진은 전달한 문자열을 확인한다.
        page.add_init_script("""Object.defineProperty(navigator, 'clipboard', {value: {
            async writeText(text) { window.__clip = text },
            async readText() { return window.__clip }
        }})""")
    page.set_default_timeout(10000)
    errors, requests = [], []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("request", lambda request: requests.append(urlparse(request.url).path))
    page.route("**/*", lambda route: route.continue_()
               if route.request.url.startswith(origin + "/") else route.abort())
    page.goto(origin + "/")
    by = page.locator
    rows = by(".list-item")
    expect(rows).to_have_count(6)
    expect(by("#demo-note")).to_be_visible()
    expect(by("#wallet-details")).to_be_hidden()
    expect(by("#btn-recheck")).to_be_hidden()

    by("#agent-open").click()
    expect(by("#mcp-url")).to_have_text(origin + "/mcp")
    by("#copy-mcp").click()
    assert page.evaluate("navigator.clipboard.readText()") == origin + "/mcp"
    by("#copy-agent-schema").click()
    schema = page.evaluate("navigator.clipboard.readText()")
    assert schema == origin + "/openapi-public.json"
    assert set(page.request.get(schema).json()["paths"]) == {"/api/search", "/api/stories/{story_id}/evidence"}
    by("#feed-open").click()
    expect(by("#agent-guide")).to_be_hidden()
    by("#feed-choice").select_option("deleted")
    expect(by("#feed-url")).to_have_text(origin + "/feed/deleted.xml")
    by("#feed-open").click()

    page.keyboard.press("/")
    search = by("#story-search")
    expect(search).to_be_focused()
    search.fill("도서관")
    search.press("Enter")
    expect(rows).to_have_count(2)
    expect(by("mark")).to_have_count(2)
    by('[data-filter="deleted"]').click()
    expect(rows).to_have_count(1)
    expect(rows).to_contain_text("확대경")
    by("#story-sort").select_option("oldest")
    expect(by("#story-list")).to_have_attribute("aria-busy", "false")
    by("#copy-search").click()
    shared = page.evaluate("navigator.clipboard.readText()")
    assert parse_qs(urlparse(shared).query) == {
        "view": ["deleted"], "q": ["도서관"], "sort": ["oldest"],
    }
    by("#feed-open").click()
    expect(by("#feed-choice")).to_have_value("search")
    expect(by("#feed-privacy")).to_be_visible()
    subscription = urlparse(by("#feed-url").text_content())
    assert subscription.path == "/feed/search.xml"
    assert parse_qs(subscription.query) == {"q": ["도서관"], "view": ["deleted"]}
    assert page.request.get(subscription.geturl()).text().count("<entry>") == 1
    page.goto(shared)
    expect(rows).to_have_count(1)
    expect(rows).to_contain_text("확대경")
    by(".entry .save-btn").click()
    expect(by("#saved-count")).to_have_text("1")
    page.reload()
    expect(by("#saved-count")).to_have_text("1")
    by("#story-search-clear").click()
    by("#chip-saved").click()
    expect(rows).to_have_count(1)
    expect(by("#copy-search")).to_be_hidden()
    assert "?" not in page.url
    expect(by("#feed-search")).to_be_disabled()
    assert "q=" not in by("#feed-url").text_content()
    rows.first.click()
    expect(by("#story-body")).to_contain_text("확대경")
    assert "확대경" in page.title()
    log = by(".cit-log-toggle")
    expect(log).to_have_text("기록")
    log.click()
    expect(log).to_have_text("닫기")
    expect(by(".cit-log-panel")).to_contain_text("410")
    log.click()
    expect(by(".cit-log-panel")).to_be_hidden()
    by("#btn-cite").click()
    quote = page.evaluate("navigator.clipboard.readText()")
    assert origin + "/s/" in quote and "https://example.org/illustration/5" in quote
    assert "열리던 출처가 사라짐" in quote
    assert "/api/auth/guest" not in requests and "/api/wallet" not in requests
    print("PASS: search, sharing, bookmarks, evidence and guides work without an account")

    by("#btn-vote").click()
    expect(by("#btn-vote")).to_have_text("✓ 투표 완료")
    assert requests.count("/api/auth/guest") == 1
    page.go_back()
    expect(by("#story-card")).to_be_hidden()
    assert "확대경" not in page.title()
    expect(by("#chip-saved")).to_have_attribute("aria-pressed", "true")
    by("#chip-mine").click()
    expect(rows).to_have_count(1)
    expect(rows).to_contain_text("확대경")
    by("#random-story").click()
    expect(by("#story-body")).to_contain_text("확대경")
    expect(by("#story-card")).to_be_visible()
    page.keyboard.press("Escape")
    expect(by("#story-card")).to_be_hidden()
    by("#chip-saved").click()
    expect(by("#story-list")).to_have_attribute("aria-busy", "false")
    by(".entry .save-btn").click()
    expect(by("#story-list")).to_contain_text("저장한 글이 없습니다")
    expect(by("#chip-saved")).to_be_focused()
    assert not errors, errors
    print("PASS: first-vote guest sign-in, back navigation and removing the last bookmark")

    by("[data-filter=all]").click()
    expect(rows).to_have_count(6)
    by("#story-sort").select_option("newest")
    expect(rows.first).to_contain_text("동네 서점")
    for width in (320, 360, 390, 768, 1280):
        page.set_viewport_size({"width": width, "height": 840})
        for button in ("#agent-open", "#feed-open", "#sources-open"):
            by(button).click()
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), (width, button)
            by(button).click()
        rows.first.click()
        expect(by("#story-card")).to_be_visible()
        expect(by(".cit-title").first).to_contain_text("공백 없는 식별자")
        by(".cit-log-toggle").first.click()
        expect(by(".cit-log-panel").first).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), (width, "detail")
        by("#btn-close-story").click()
        expect(rows.first).to_be_focused()
    assert not errors, errors
    print("PASS: mobile and desktop guides and story cards fit without horizontal scrolling")
    page.close()


def check_paging(browser, origin, expect):
    from services.db import get_db

    # 첫 200건에 가려졌던 선행 글이 필터, 정렬, 무작위 탐색에서 모두 보이는지 확인한다.
    db = get_db()
    now = datetime.now(timezone.utc)
    db.table("stories").insert([
        {"id": str(UUID(int=n)), "created_at": (now - timedelta(seconds=n)).isoformat(),
         "category": "critique", "body": f"목록 시험 {n}", "citations": []}
        for n in range(100, 310)
    ]).execute()
    page = browser.new_page(reduced_motion="reduce")
    page.set_default_timeout(10000)
    page.route("**/*", lambda route: route.continue_()
               if route.request.url.startswith(origin + "/") else route.abort())
    page.goto(origin + "/")
    by = page.locator
    rows = by(".list-item")
    expect(by("#story-total")).to_have_text("216건")
    expect(rows).to_have_count(10)
    by("#load-more-btn").click()
    expect(rows).to_have_count(25)
    by("#load-more-btn").click()
    expect(rows).to_have_count(40)
    expect(rows.last).to_contain_text("목록 시험 139")
    assert len(set(rows.evaluate_all("els => els.map(e => e.dataset.id)"))) == 40
    page.evaluate("Math.random = () => 0.99999")
    by("#random-story").click()
    expect(by("#story-body")).to_contain_text("환불")
    by("#btn-close-story").click()
    by("[data-filter=kindness]").click()
    expect(rows).to_have_count(3)
    by("#story-sort").select_option("oldest")
    expect(rows.first).to_contain_text("확대경")
    page.close()
    print("PASS: filtering, pagination, random access and sorting include records beyond the first 200")


def check_text_browser(browser, origin, expect):
    page = browser.new_page(java_script_enabled=False, viewport={"width": 320, "height": 680})
    page.set_default_timeout(10000)
    page.route("**/*", lambda route: route.continue_()
               if route.request.url.startswith(origin + "/") else route.abort())
    page.goto(origin + "/")
    expect(page.locator("#list-card")).to_be_hidden()
    page.get_by_role("searchbox").fill("도서관")
    page.get_by_role("button", name="검색").click()
    expect(page.locator("ol a")).to_have_count(2)
    page.locator('[name="view"]').select_option("deleted")
    page.get_by_role("button", name="검색").click()
    expect(page.locator("ol a")).to_have_count(1)
    page.locator("ol a").click()
    expect(page.locator("article")).to_contain_text("확대경")
    expect(page.locator("article a")).to_have_attribute("href", "https://example.org/illustration/5")
    page.get_by_role("link", name="전체 목록").click()
    expect(page.locator("ol a")).to_have_count(20)
    page.locator('[rel="next"]').click()
    expect(page.locator("ol a").first).to_contain_text("목록 시험 120")
    page.locator('[rel="prev"]').click()
    expect(page.locator("ol a").first).to_contain_text("목록 시험 100")
    page.close()
    print("PASS: no-script search, filters, full-text reading, citation links and pagination")


def run():
    from playwright.sync_api import expect, sync_playwright

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser", choices=("chromium", "firefox", "webkit"), default="chromium")
    engine = parser.parse_args().browser
    with demo_server() as origin, sync_playwright() as playwright:
        browser = getattr(playwright, engine).launch(executable_path=os.getenv(engine.upper() + "_PATH"))
        try:
            check_reading(browser, origin, expect)
            check_paging(browser, origin, expect)
            check_text_browser(browser, origin, expect)
        finally:
            browser.close()


if __name__ == "__main__":
    run()
