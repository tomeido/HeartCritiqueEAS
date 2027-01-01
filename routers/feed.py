"""공개 기록과 검색 조건을 Atom 리더에서 구독한다."""

import re
from datetime import datetime, timezone
from typing import Annotated, Literal
from urllib.parse import urlencode
from xml.sax.saxutils import escape as xml_escape

from fastapi import APIRouter, HTTPException, Query, Request, Response

from services.archive import PENDING_MARKER
from services.db import get_db
from services.public_urls import http_url, public_origin
from services.story_reader import ArchiveUnavailable, PublicView, read_feed_stories

router = APIRouter(tags=["Atom"])
_LABELS = {
    "all": "전체 이야기", "archived": "보존된 글", "extreme": "언론 보도 격차가 큰 글",
    "deleted": "삭제 신호가 있는 글", "live": "열리는 출처가 있는 글",
    "kindness": "선행", "critique": "비판",
}
_INVALID_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")


def _attr(value) -> str:
    """XML 속성 안의 따옴표도 이스케이프한다."""
    return xml_escape(str(value), {'"': "&quot;", "'": "&apos;"})


def _content(story: dict) -> str:
    """Atom HTML 본문은 먼저 HTML로, 피드에 포함할 때 다시 XML로 이스케이프한다."""
    parts = []
    if story.get("from_capture"):
        parts.append("<p>보관 자료를 바탕으로 작성한 공개 기록입니다. 수집한 원문과 이미지는 비공개로 보관합니다.</p>")
    parts.append("<p>" + xml_escape(story.get("body") or "").replace("\n", "<br/>") + "</p>")
    items = []
    for citation in story.get("citations") or []:
        if not isinstance(citation, dict):
            continue
        url = http_url(citation.get("uri"))
        if url:
            title = xml_escape(str(citation.get("title") or url))
            items.append(f'<li><a href="{_attr(url)}" rel="noreferrer">{title}</a></li>')
    if items:
        parts.append("<p>참고 출처</p><ul>" + "".join(items) + "</ul>")
    tx = story.get("arweave_tx_id")
    if tx and tx != PENDING_MARKER and (url := http_url(story.get("arweave_url"))):
        parts.append(f'<p><a href="{_attr(url)}">서명된 보존본 보기</a></p>')
    return "".join(parts)


def _make_atom(stories: list[dict], root: str, feed_url: str, home_url: str, label: str) -> str:
    now = datetime.now(timezone.utc).isoformat()
    updated = max(
        (s.get("archived_at") or s.get("created_at") or now for s in stories), default=now,
    )
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<feed xmlns="http://www.w3.org/2005/Atom" xml:lang="ko">',
        f"  <title>Heart &amp; Critique — {xml_escape(label)}</title>",
        "  <subtitle>공개 기록과 참고 출처입니다. 삭제 신호만으로 원인을 알 수 없습니다.</subtitle>",
        f'  <link href="{_attr(feed_url)}" rel="self" type="application/atom+xml"/>',
        f'  <link href="{_attr(home_url)}" rel="alternate" type="text/html"/>',
        f"  <id>{xml_escape(feed_url)}</id>",
        f"  <updated>{xml_escape(updated)}</updated>",
        "  <author><name>Heart &amp; Critique</name></author>",
    ]
    for story in stories:
        sid = story["id"]
        # 기존 독자의 읽음 상태를 유지하려고 ID는 종전 해시 주소를 쓴다.
        entry_id = f"{root}/#story={sid}"
        link = f"{root}/s/{sid}"
        category = story.get("category") or "unknown"
        text = " ".join((story.get("body") or "").split())
        title = f"[{_LABELS.get(category, '기록')}] {text[:80]}" + ("…" if len(text) > 80 else "")
        published = story.get("created_at") or now
        lines.extend([
            "  <entry>",
            f"    <id>{xml_escape(entry_id)}</id>",
            f"    <title>{xml_escape(title)}</title>",
            f'    <link href="{_attr(link)}" rel="alternate" type="text/html"/>',
            f'    <link href="{_attr(root)}/api/stories/{_attr(sid)}/evidence" rel="related" type="application/json"/>',
            f"    <published>{xml_escape(published)}</published>",
            f"""    <updated>{xml_escape(story.get("archived_at") or published)}</updated>""",
            f'    <category term="{_attr(category)}"/>',
            f"    <summary>{xml_escape(text[:200])}</summary>",
            f'    <content type="html">{xml_escape(_content(story))}</content>',
            "  </entry>",
        ])
    lines.append("</feed>")
    return _INVALID_XML.sub("", "\n".join(lines))


def _feed(
    request: Request, view: PublicView | Literal["extreme"], *, search: str | None = None,
) -> Response:
    root = public_origin(request)
    label = _LABELS[view]
    feed_url = f"{root}/feed/{view}.xml"
    home_url = f"{root}/"
    if search is not None:
        params = urlencode({"view": view, "q": search})
        feed_url = f"{root}/feed/search.xml?{params}"
        home_url += "?" + params
        if search:
            label += f" · {search}"
    elif view not in ("all", "extreme"):
        home_url += "?view=" + view
    try:
        stories = read_feed_stories(get_db(), view, search or "")
    except ArchiveUnavailable as exc:
        raise HTTPException(503, "구독 목록을 불러오지 못했습니다.") from exc
    return Response(
        content=_make_atom(stories, root, feed_url, home_url, label),
        media_type="application/atom+xml",
        headers={"Cache-Control": "no-store" if search is not None else "public, max-age=120"},
    )


@router.get("/feed/search.xml", response_class=Response)
def feed_search(
    request: Request, q: Annotated[str, Query(max_length=80)] = "", view: PublicView = "all",
):
    """특정 검색어나 공개 분류에 맞는 최근 글을 최대 50건 제공한다."""
    return _feed(request, view, search=q.strip())


@router.get("/feed/all.xml", response_class=Response)
def feed_all(request: Request):
    return _feed(request, "all")


@router.get("/feed/archived.xml", response_class=Response)
def feed_archived(request: Request):
    return _feed(request, "archived")


@router.get("/feed/extreme.xml", response_class=Response)
def feed_extreme(request: Request):
    return _feed(request, "extreme")


@router.get("/feed/deleted.xml", response_class=Response)
def feed_deleted(request: Request):
    return _feed(request, "deleted")
