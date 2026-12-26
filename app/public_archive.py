"""에이전트용 검색과 인용. 출처별 근거와 공개 글을 분리해 제공한다."""

from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from services.db import get_db
from services.public_urls import http_url
from services.story_reader import PublicView, StorySort, _sanitize_search, read_story, read_story_page
from services.threshold import count_citation_signals

QueryText = Annotated[str, Field(max_length=80)]
PageSize = Annotated[int, Field(ge=1, le=20)]
PageOffset = Annotated[int, Field(ge=0, le=2_147_483_647)]


class SearchInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: QueryText = ""
    view: PublicView = "all"
    sort: StorySort = "newest"
    limit: PageSize = 5
    offset: PageOffset = 0


class SearchHit(BaseModel):
    id: str
    title: str
    url: str
    excerpt: str
    category: str
    created_at: str
    archived: bool
    tracking_available: bool
    live_count: int
    deleted_count: int
    witnessed_deleted_count: int


class SearchResults(BaseModel):
    results: list[SearchHit]
    total: int
    next_offset: int | None


class Source(BaseModel):
    title: str
    url: str | None
    status: str
    checked_at: str | None
    http_code: int | None
    witnessed_deletion: bool
    snapshot_url: str | None
    fingerprint: str | None
    fingerprint_at: str | None


class Evidence(BaseModel):
    category: str
    created_at: str
    from_capture: bool
    tracking_available: bool
    sources: list[Source]
    archive_url: str | None
    verify_url: str | None
    archived_at: str | None


class Document(BaseModel):
    id: str
    title: str
    url: str
    text: str
    metadata: Evidence


def _short(text: str, size: int, term: str = "") -> str:
    clean = " ".join(text.split())
    if len(clean) <= size:
        return clean
    index = clean.lower().find(term.lower())
    start = max(0, min(len(clean) - size, index - 45))
    end = start + size
    return ("…" if start else "") + clean[start:end].rstrip() + ("…" if end < len(clean) else "")


def search_public(origin: str, args: SearchInput) -> SearchResults:
    """공개 목록에서 일부만 반환한다. 전문과 출처 확인에는 fetch를 쓴다."""
    page = read_story_page(get_db(), **args.model_dump())
    term = _sanitize_search(args.query)
    hits = []
    for row in page.items:
        sid, body = row["id"], row["body"]
        excerpt = _short(body, 180, term)
        if term and term.lower() not in body.lower() and row.get("poetic_reason"):
            excerpt = "해설 · " + _short(row["poetic_reason"], 180, term)
        hits.append(SearchHit(
            id=sid, title=_short(body, 72) or "공개 기록", url=f"{origin}/s/{sid}",
            excerpt=excerpt, category=row["category"], created_at=row["created_at"],
            archived=bool(row.get("arweave_tx_id")), tracking_available=not row.get("tracking_unavailable"),
            live_count=row["live_count"],
            deleted_count=row["deleted_count"], witnessed_deleted_count=row["witnessed_deleted_count"],
        ))
    end = args.offset + len(hits)
    return SearchResults(results=hits, total=page.total, next_offset=end if hits and end < page.total else None)


def _source(citation: dict) -> Source:
    status = citation["track_status"]
    code = citation.get("track_http_code")
    baseline = citation.get("fingerprint_at")
    signals = count_citation_signals([{"status": status, "http_code": code, "baseline_at": baseline}])
    return Source(
        title=citation["title"], url=http_url(citation["uri"]), status=status, http_code=code,
        checked_at=citation.get("track_last_checked"), witnessed_deletion=bool(signals["hard_deleted"]),
        snapshot_url=http_url(citation.get("archive_url")), fingerprint=citation.get("content_fingerprint"),
        fingerprint_at=baseline,
    )


def fetch_public(origin: str, story_id: UUID) -> Document | None:
    """허용된 필드만 반환한다. 사용자가 전달한 URL에 직접 접속하지 않는다."""
    sid = str(story_id)
    row = read_story(get_db(), sid)
    if row is None:
        return None
    archived = bool(row.get("arweave_tx_id"))
    return Document(
        id=sid, title=_short(row["body"], 72) or "공개 기록", url=f"{origin}/s/{sid}", text=row["body"],
        metadata=Evidence(
            category=row["category"], created_at=row["created_at"], from_capture=bool(row.get("from_capture")),
            tracking_available=not row.get("tracking_unavailable"),
            sources=[_source(c) for c in row["citations"]],
            archive_url=http_url(row.get("arweave_url")) if archived else None,
            verify_url=f"{origin}/api/verify/{sid}" if archived else None,
            archived_at=row.get("archived_at") if archived else None,
        ),
    )
