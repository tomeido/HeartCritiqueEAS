"""검색 엔진과 링크 미리보기에서 읽을 수 있는 공개 글 전용 페이지."""

import logging
from html import escape
from math import ceil
from urllib.parse import urlencode
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response

from app.public_archive import PageOffset, QueryText, SearchHit, SearchInput, search_public
from services import db
from services.archive import PENDING_MARKER
from services.public_urls import http_url, public_origin
from services.story_reader import ArchiveUnavailable, PublicView, StorySort

router = APIRouter(include_in_schema=False)
logger = logging.getLogger(__name__)
_SITEMAP_PAGE_SIZE = 500
_VIEWS = {
    "all": "전체", "kindness": "선행", "critique": "비판", "archived": "보존됨",
    "live": "출처 열림", "deleted": "삭제 신호",
}
_SORTS = {"newest": "최신순", "oldest": "오래된순", "votes": "투표순"}
_READ_STYLE = """<style>
:root {color-scheme:light dark;--paper:#fbf9f4;--ink:#232019;--accent:#963425;--rule:#c6bfb3}
@media (prefers-color-scheme:dark) {
  :root {--paper:#1e1b18;--ink:#f6eee3;--accent:#ffa38d;--rule:#766e65}
}
body {margin:4vh auto;padding:0 16px;max-width:42rem;background:var(--paper);color:var(--ink);
      font:1rem/1.75 system-ui,sans-serif;word-break:keep-all;overflow-wrap:anywhere}
a {color:var(--accent);text-underline-offset:.2em}
header {padding-bottom:.6em;border-bottom:2px solid;font:bold clamp(1.25rem,7vw,1.8rem)/1.25 Georgia,serif}
header a,li p a {color:inherit;text-decoration:none} em {color:var(--accent)}
header svg {height:1.1em;vertical-align:-.2em;color:var(--accent);margin-right:.35em}
h1,h2 {font-size:1.2rem} article p {white-space:pre-wrap;font:1.15rem/1.9 serif}
form,nav,footer {display:flex;gap:.6rem;flex-wrap:wrap;align-items:center}
input,select,button {border:1px solid var(--rule);border-radius:.35rem;font:inherit;
                     min-height:44px;padding:.25rem .5rem}
input {flex:1 1 12rem;min-width:0} button {background:var(--ink);color:var(--paper);padding-inline:1em}
input::placeholder {color:inherit;opacity:.78}
@media (max-width:36rem) {
  form {display:grid;grid-template-columns:1fr 1fr auto;gap:.45rem}
  input {grid-column:1/-1} select {min-width:0;width:100%;padding:.25rem}
  button {padding-inline:.7rem}
}
ol {padding:0;list-style:none} ol li {border-top:1px solid var(--rule);padding:1rem 0}
li p {margin:.25em 0;font-size:1.1rem} li p a:is(:hover,:focus){text-decoration:underline}
li p a::after {content:" →";color:var(--accent)}
nav,footer {justify-content:space-between;margin-block:1.5rem}
nav a {padding-block:.55rem} nav a[rel="next"] {margin-left:auto}
footer {border-top:1px solid var(--rule);padding-top:1rem}
</style>"""
_READ_HEADER = """<header><a href="/read">
<svg viewBox="0 0 36 40" aria-hidden="true"><path fill="currentColor" d="M1 2h34v36L18 30 1 38z"/>
<path fill="var(--paper)" d="M18 24C15 21 8 17 8 12a5.5 5.5 0 0 1 10-3 5.5 5.5 0 0 1 10 3c0 5-7 9-10 12Z"/>
</svg>Heart <em>&amp;</em> Critique</a></header>"""


@router.get("/robots.txt", response_class=PlainTextResponse)
def robots(request: Request):
    return f"User-agent: *\nAllow: /\nSitemap: {public_origin(request)}/sitemap.xml\n"


def _sitemap_xml(tag: str, urls: list[str]) -> Response:
    item = "sitemap" if tag == "sitemapindex" else "url"
    body = "\n".join(f"<{item}><loc>{escape(url)}</loc></{item}>" for url in urls)
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<{tag} xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n{body}\n</{tag}>'
    )
    return Response(xml, media_type="application/xml", headers={"Cache-Control": "public, max-age=600"})


@router.get("/sitemap.xml")
def sitemap(request: Request):
    root = public_origin(request)
    result = db.get_db().table("stories").select("id", count="exact", head=True).execute()
    pages = max(1, ceil((result.count or 0) / _SITEMAP_PAGE_SIZE))
    return _sitemap_xml("sitemapindex", [f"{root}/sitemap-{n + 1}.xml" for n in range(pages)])


@router.get("/sitemap-{page}.xml")
def sitemap_page(page: int, request: Request):
    """ID만 조회한다. 오래된 순서로 묶어 새 글이 추가돼도 앞쪽 주소는 유지한다."""
    if not 1 <= page <= 50_000:
        raise HTTPException(404)
    root = public_origin(request)
    start = (page - 1) * _SITEMAP_PAGE_SIZE
    rows = (
        db.get_db().table("stories").select("id").order("created_at").order("id")
        .range(start, start + _SITEMAP_PAGE_SIZE - 1).execute().data
    )
    if page != 1 and not rows:
        raise HTTPException(404)
    urls = [root + "/", root + "/read"] if page == 1 else []
    for row in rows or []:
        try:
            urls.append(f"{root}/s/{UUID(str(row['id']))}")
        except ValueError:
            # 로컬에 남아 있을 수 있는 이전 형식 ID는 공개 공유 주소가 없다.
            continue
    return _sitemap_xml("urlset", urls)


def _options(choices: dict[str, str], value: str) -> str:
    return "".join(
        f'<option value="{key}"{" selected" if key == value else ""}>{label}</option>'
        for key, label in choices.items()
    )


def _entry(hit: SearchHit) -> str:
    return (
        f'<li><small>{_VIEWS.get(hit.category, "글")} · <time>{escape(hit.created_at[:10])}</time></small>'
        f'<p><a href="/s/{escape(hit.id)}">{escape(hit.excerpt or hit.title)}</a></p></li>'
    )


@router.get("/read", response_class=HTMLResponse)
def reader(
    request: Request, q: QueryText = "", view: PublicView = "all",
    sort: StorySort = "newest", offset: PageOffset = 0,
):
    """스크립트 없이도 검색·페이지 이동·본문 열기가 가능한 가벼운 공개 목록."""
    args = SearchInput(query=q.strip(), view=view, sort=sort, offset=offset, limit=20)
    try:
        result = search_public(public_origin(request), args)
    except ArchiveUnavailable:
        return HTMLResponse(
            '<html lang="ko"><meta charset="utf-8"><title>목록 오류</title>'
            '<p>기록을 불러오지 못했습니다. 잠시 후 새로고침해 주세요.</p></html>',
            status_code=503,
        )
    params = {"q": args.query, "view": view, "sort": sort}

    def link(at: int, rel: str, label: str) -> str:
        href = escape(urlencode({**params, "offset": at}))
        return f'<a rel="{rel}" href="/read?{href}">{label}</a>'

    previous = link(max(0, offset - args.limit), "prev", "← 이전 글") if offset else ""
    more = link(result.next_offset, "next", "다음 글 →") if result.next_offset is not None else ""
    title = f"공개 기록 · {_VIEWS[view]} {result.total:,}건"
    items = "".join(_entry(hit) for hit in result.results)
    if not items:
        message = "이 페이지에 글이 없습니다." if offset else "조건에 맞는 글이 없습니다."
        listing = f'<p>{message} <a href="/read">전체 보기</a></p>'
    else:
        listing = f'<ol start="{offset + 1}">{items}</ol>'
    robots = '<meta name="robots" content="noindex,follow">' if request.url.query else ""
    feed = escape(urlencode({"view": view, "q": args.query}))
    page = f"""<!doctype html>
<html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="referrer" content="no-referrer">{robots}
<title>{title} — Heart &amp; Critique</title>
<link rel="alternate" type="application/atom+xml" href="/feed/search.xml?{feed}">
{_READ_STYLE}</head><body>{_READ_HEADER}
<main><h1>{title}</h1>
<form method="get" action="/read" role="search">
<input name="q" type="search" aria-label="검색어" value="{escape(args.query)}" maxlength="80" placeholder="본문과 해설에서 검색">
<select name="view" aria-label="분류">{_options(_VIEWS, view)}</select>
<select name="sort" aria-label="정렬">{_options(_SORTS, sort)}</select>
<button type="submit">검색</button></form>
{listing}
<nav aria-label="페이지 이동">{previous}{more}</nav></main>
<footer><a href="/?{escape(urlencode(params))}">투표 화면</a>
<a href="/feed/search.xml?{feed}">이 조건으로 구독</a>
<a href="/llms.txt">AI 연동</a></footer></body></html>"""
    return HTMLResponse(page, headers={"Cache-Control": "no-store" if q else "public, max-age=60"})


def _source_links(citations: list) -> str:
    links = []
    for item in citations:
        if not isinstance(item, dict):
            continue
        url = http_url(item.get("uri"))
        if url:
            title = escape(str(item.get("title") or url))
            links.append(f'<li><a href="{escape(url)}" rel="noreferrer">{title}</a></li>')
    return "<h2>참고 출처</h2><ul>" + "".join(links) + "</ul>" if links else ""


@router.get("/s/{story_id}")
def share_story(story_id: str, request: Request):
    """공개 본문과 인용 링크를 제공한다. 일반 브라우저에서는 투표 가능한 글로 연결한다."""
    try:
        sid = str(UUID(story_id))
    except ValueError:
        return RedirectResponse("/")
    try:
        rows = (
            db.get_db().table("stories").select("category,body,created_at,arweave_tx_id,citations")
            .eq("id", sid).limit(1).execute().data
        )
    except Exception as exc:
        logger.warning("[share] 글 조회 실패 %s: %r", sid, exc)
        return RedirectResponse("/")
    if not rows:
        return RedirectResponse("/")

    story = rows[0]
    sealed = story.get("arweave_tx_id") not in (None, "", PENDING_MARKER)
    kind = story.get("category") == "kindness"
    label = "따뜻한 선행" if kind else "인류애가 흔들리는 사건"
    body = story.get("body") or ""
    raw = " ".join(body.split())
    headline = raw[:48].rstrip() + ("…" if len(raw) > 48 else "")
    prefix = f"{headline} · " if headline else ""
    title = escape(f"{prefix}{'🗄 박제됨 · ' if sealed else ''}{label} — Heart & Critique")
    desc = escape(raw[:140] + ("…" if len(raw) > 140 else "") or "공개 기록과 참고 출처")
    date = escape((story.get("created_at") or "")[:10])
    canonical = escape(f"{public_origin(request)}/s/{sid}")
    # 스크립트에서는 정규화한 UUID와 고정된 상대 경로만 사용한다.
    target = f"/#story={sid}"
    evidence = f"/api/stories/{sid}/evidence"
    page = f"""<!doctype html>
<html lang="ko"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title}</title>
<meta name="description" content="{desc}">
<meta property="og:type" content="article">
<meta property="og:locale" content="ko_KR">
<meta property="og:site_name" content="Heart &amp; Critique">
<meta property="og:title" content="{title}">
<meta property="og:description" content="{desc}">
<meta property="og:url" content="{canonical}">
<meta name="twitter:card" content="summary">
<meta name="twitter:title" content="{title}">
<meta name="twitter:description" content="{desc}">
<link rel="canonical" href="{canonical}">
<link rel="alternate" type="application/json" href="{evidence}">
<link rel="alternate" type="application/atom+xml" href="/feed/all.xml">
{_READ_STYLE}
<script>location.replace('{target}');</script></head>
<body>{_READ_HEADER}
<main><article>
<h1>{'선행' if kind else '비판'} · <time>{date}</time></h1>
<p>{escape(body)}</p>
{_source_links(story.get("citations") or [])}
</article></main>
<footer><a href="/read">전체 목록</a><a href="{target}">출처 확인과 투표</a>
<a href="{evidence}">인용 정보 JSON</a></footer>
</body></html>"""
    return HTMLResponse(page, headers={"Cache-Control": "public, max-age=300"})
