"""사이트맵, 검색 구독, 비스크립트 공유 페이지가 공개 글만 안전하게 표시하는지 확인한다."""

from html.parser import HTMLParser
from urllib.parse import parse_qs, urlsplit
from uuid import UUID
from xml.etree import ElementTree

import pytest
from fastapi.testclient import TestClient

import main
from services import db
from services.localdb import LocalClient

ROOT = "https://records.example.org"
SID = str(UUID(int=1))
ATOM = "{http://www.w3.org/2005/Atom}"
SITE = "{http://www.sitemaps.org/schemas/sitemap/0.9}"


def pagination(html):
    """CSS 선택자에 나온 rel 값은 빼고 실제 탐색 링크만 읽는다."""
    links = {}

    class Navigation(HTMLParser):
        def handle_starttag(self, tag, attrs):
            attrs = dict(attrs)
            if tag == "a" and attrs.get("rel") in {"prev", "next"}:
                links[attrs["rel"]] = attrs["href"]

    Navigation().feed(html)
    return links


@pytest.fixture()
def public(monkeypatch):
    monkeypatch.setenv("PUBLIC_BASE_URL", ROOT)
    storage = LocalClient(":memory:", engine="sqlite")
    monkeypatch.setattr(db, "_client", storage)
    storage.table("stories").insert([{
        "id": SID, "category": "kindness", "body": "도서관 책 & 나무\n" + "글" * 200 + "끝 <script>bad()</script>",
        "citations": [
            {"title": "정상 & <출처>", "uri": "https://example.com/?a=1&b=2", "token": "private-field"},
            {"title": "잘못된 링크", "uri": "javascript:alert(1)"}, 42,
        ],
        "search_queries": ["private-field"], "last_archive_error": "private-field",
        "arweave_tx_id": "__pending__", "arweave_url": "https://pending.example/",
        "gap_score": "high",
    }, {
        "id": str(UUID(int=2)), "category": "critique", "body": "다른 도서관\x0b",
        "arweave_tx_id": "tx", "arweave_url": "https://arweave.net/tx",
    }]).execute()
    storage.table("citation_checks").insert([
        {"story_id": SID, "url": f"https://example.org/{n}", "status": "deleted"} for n in range(2)
    ]).execute()
    client = TestClient(main.app, headers={"X-Forwarded-Host": "other.example"})
    yield client, storage
    client.close()


def test_search_feed_uses_public_filters_and_stable_ids(public):
    client, _ = public
    params = {"view": "kindness", "q": "책 & 나무"}
    result = client.get("/feed/search.xml", params=params)
    assert result.headers["content-type"].startswith("application/atom+xml")
    assert "no-store" in result.headers["cache-control"]
    root = ElementTree.fromstring(result.content)
    assert root.findtext(ATOM + "id") == ROOT + "/feed/search.xml?" + str(result.request.url.params)
    [entry] = root.findall(ATOM + "entry")
    assert entry.findtext(ATOM + "id") == f"{ROOT}/#story={SID}"
    assert entry.find(f"{ATOM}link[@rel='alternate']").get("href") == f"{ROOT}/s/{SID}"
    assert entry.find(f"{ATOM}link[@rel='related']").get("href") == f"{ROOT}/api/stories/{SID}/evidence"
    content = entry.findtext(ATOM + "content")
    assert "정상 &amp; &lt;출처&gt;" in content and "끝 &lt;script&gt;" in content
    assert "<script>" not in content and "javascript:" not in content
    assert "pending.example" not in result.text and "private-field" not in result.text
    for view in ("mine", "saved"):
        assert client.get("/feed/search.xml", params={"view": view}).status_code == 422
    assert client.get("/feed/search.xml", params={"q": "가" * 81}).status_code == 422
    assert not ElementTree.fromstring(client.get("/feed/search.xml?q=***").content).findall(ATOM + "entry")


def test_existing_feeds_do_not_duplicate_or_mislabel_stories(public):
    client, _ = public
    for name, count in (("all", 2), ("archived", 1), ("deleted", 1), ("extreme", 1)):
        response = client.get(f"/feed/{name}.xml")
        entries = ElementTree.fromstring(response.content).findall(ATOM + "entry")
        assert len(entries) == count
        assert "pending.example" not in response.text and "other.example" not in response.text
        assert "영구" not in response.text and "private-field" not in response.text


def test_new_capture_is_visible_in_list_and_feed_without_implying_deletion(public):
    client, storage = public
    path = "/api/stories?limit=1"
    storage.table("stories").update({"created_at": "2026-11-29T05:53:09Z"}).in_(
        "id", [SID, str(UUID(int=2))]
    ).execute()
    etag = client.get(path).headers["etag"]
    capture_id = str(UUID(int=3))
    storage.table("captured_posts").insert({
        "id": capture_id, "source": "example.org", "url": "https://example.org/3",
        "captured_at": "2026-12-30T03:00:00Z", "last_checked": "2026-12-31T03:00:00Z",
        "status": "live", "http_code": 200, "content_hash": "a" * 64,
        "body_text": "private-body", "title": "private-title",
    }).execute()
    sid = storage.rpc("publish_capture", {
        "p_capture_id": capture_id, "p_category": "kindness", "p_hash": "a" * 64,
        "p_body": "선행 기록 · 구조", "p_citation_title": "구조",
        "p_expected_code": 200, "p_published_at": "2026-12-31T03:04:05Z",
    }).execute().data
    assert sid
    updated = client.get(path, headers={"If-None-Match": etag})
    assert updated.status_code == 200 and updated.json()[0]["id"] == sid
    assert updated.json()[0]["live_count"] == 1
    assert "private-" not in updated.text
    for url in ("/feed/all.xml", "/feed/search.xml?view=kindness"):
        response = client.get(url)
        assert "private-" not in response.text
        first = ElementTree.fromstring(response.content).find(ATOM + "entry")
        assert first.findtext(ATOM + "id") == f"{ROOT}/#story={sid}"
        content = first.findtext(ATOM + "content")
        assert "구조" in content and "비공개" in content
        assert all(word not in content for word in ("삭제", "복원", "다시 쓴"))


def test_share_page_without_scripts_includes_full_text_and_sources(public):
    client, _ = public
    page = client.get("/s/" + SID).text
    assert "<title>도서관 책 &amp; 나무" in page
    assert 'property="og:title" content="도서관 책 &amp; 나무' in page
    second = client.get(f"/s/{UUID(int=2)}").text
    assert 'name="twitter:title" content="다른 도서관' in second
    assert "끝 &lt;script&gt;bad()&lt;/script&gt;" in page
    assert f'rel="canonical" href="{ROOT}/s/{SID}"' in page
    assert f'/api/stories/{SID}/evidence' in page
    assert "https://example.com/?a=1&amp;b=2" in page
    assert "other.example" not in page and "javascript:" not in page
    assert "private-field" not in page and "pending.example" not in page
    assert "http-equiv" not in page


def test_sitemap_pages_only_list_public_story_identifiers(public, monkeypatch):
    from routers import discovery

    client, _ = public
    monkeypatch.setattr(discovery, "_SITEMAP_PAGE_SIZE", 1)
    assert ROOT + "/sitemap.xml" in client.get("/robots.txt").text
    index = ElementTree.fromstring(client.get("/sitemap.xml").content)
    assert [entry.findtext(SITE + "loc") for entry in index] == [
        ROOT + "/sitemap-1.xml", ROOT + "/sitemap-2.xml",
    ]
    locations = []
    for n in (1, 2):
        page = ElementTree.fromstring(client.get(f"/sitemap-{n}.xml").content)
        locations.extend(entry.findtext(SITE + "loc") for entry in page)
    assert locations == [ROOT + "/", ROOT + "/read", ROOT + "/s/" + SID, ROOT + "/s/" + str(UUID(int=2))]
    for page in (0, 3):
        assert client.get(f"/sitemap-{page}.xml").status_code == 404


def test_html_reader_searches_and_pages_without_scripts(public):
    client, storage = public
    storage.table("stories").insert([
        {"id": str(UUID(int=n)), "category": "kindness", "body": f"책 & 나무 <예시> {n}"}
        for n in range(3, 26)
    ]).execute()
    params = {"q": "책 & 나무", "view": "kindness", "sort": "oldest"}
    response = client.get("/read", params=params)
    assert response.headers["cache-control"] == "no-store"
    page = response.text
    assert '<meta name="robots" content="noindex,follow">' in page
    assert 'value="책 &amp; 나무"' in page and "&lt;예시&gt;" in page
    assert "<script" not in page and "private-field" not in page
    assert page.count('<a href="/s/') == 20 and "선행 24건" in page
    links = pagination(page)
    assert set(links) == {"next"}
    assert parse_qs(urlsplit(links["next"]).query) == {
        "q": ["책 & 나무"], "view": ["kindness"], "sort": ["oldest"], "offset": ["20"],
    }
    final = client.get(links["next"]).text
    assert set(pagination(final)) == {"prev"}
    assert final.count('<a href="/s/') == 4
    assert "noindex" not in client.get("/read").text


def test_html_reader_only_allows_public_queries(public):
    client, _ = public
    for params in [{"view": "mine"}, {"view": "saved"}, {"offset": -1}, {"q": "글" * 81}]:
        assert client.get("/read", params=params).status_code == 422
    page = client.get("/read", params={"q": '"><script>bad()</script>'}).text
    assert "조건에 맞는 글이 없습니다" in page
    assert "&quot;&gt;&lt;script&gt;" in page and "<script" not in page


def test_only_advertise_reachable_mcp_urls(public, monkeypatch):
    client, _ = public
    monkeypatch.delenv("PUBLIC_BASE_URL")
    assert "/mcp" not in client.get("/llms.txt").text
    assert client.get("/api/config").json()["mcp_url"] is None
    assert client.get("/api/config", headers={"host": "127.0.0.1:8080"}).json()["mcp_url"] == (
        "http://127.0.0.1:8080/mcp"
    )
