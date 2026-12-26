"""공개 기록 조회, 개인 목록과 출처 재검사."""

import asyncio
import hashlib
import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Header, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from routers.votes import _verify_token
from services.db import get_db
from services.ratelimit import check_recheck_ratelimit
from services.story_reader import (
    ArchiveUnavailable,
    PublicView,
    StoryPage,
    StorySort,
    _sanitize_search as _sanitize_search,
    read_story,
    read_story_page,
)
from services.tracker import get_status_map, recheck_one_story, register_citations

router = APIRouter(prefix="/api", tags=["Stories"])


def _ensure_uuid(story_id: str) -> None:
    """uuid 컬럼에 잘못된 형식을 넘기면 PostgREST 가 22P02 로 500 을 내므로 선검증."""
    try:
        uuid.UUID(story_id)
    except (ValueError, AttributeError, TypeError):
        raise HTTPException(404, "스토리를 찾을 수 없습니다")


def _page(**kwargs) -> StoryPage:
    try:
        return read_story_page(get_db(), **kwargs)
    except ArchiveUnavailable as exc:
        raise HTTPException(503, "목록 조회에 일시적으로 실패했습니다. 잠시 후 다시 시도하세요.") from exc


@router.get("/stories", responses={200: {"headers": {
    "X-Total-Count": {"description": "필터를 적용한 전체 글 수", "schema": {"type": "integer"}},
}}})
def list_stories(
    request: Request,
    limit: int = 50,
    q: str = "",
    view: PublicView | Literal["mine"] = "all",
    sort: StorySort = "newest",
    offset: Annotated[int, Query(ge=0, le=2_147_483_647)] = 0,
    authorization: str | None = Header(default=None),
):
    """공개 글의 본문과 해설을 검색한다. mine은 본인의 Bearer 토큰이 필요하다."""
    mine = view == "mine"
    voter_id = _verify_token(authorization) if mine else None
    page = _page(
        query=q, view="all" if mine else view, sort=sort, voter_id=voter_id,
        limit=max(1, min(limit, 200)), offset=offset,
    )
    headers = {"X-Total-Count": str(page.total)}
    response = JSONResponse(page.items, headers=headers)
    if q or mine:
        response.headers["Cache-Control"] = "private, no-store" if mine else "no-store"
        if mine:
            response.headers["Vary"] = "Authorization"
        return response

    # 현재 페이지가 같아도 전체 건수가 바뀌면 더 보기 버튼을 갱신해야 한다.
    digest = hashlib.blake2s(response.body, digest_size=16)
    digest.update(str(page.total).encode())
    tag = f'"{digest.hexdigest()}"'
    headers.update({"ETag": "W/" + tag, "Cache-Control": "private, no-cache"})
    for value in request.headers.getlist("if-none-match"):
        if value.strip() == "*" or any(
            part.strip().removeprefix("W/") == tag for part in value.split(",")
        ):
            return Response(status_code=304, headers=headers)
    response.headers.update(headers)
    return response


class BookmarkLookup(BaseModel):
    ids: list[uuid.UUID] = Field(max_length=100)
    q: str = Field(default="", max_length=80)
    sort: StorySort = "newest"


@router.post("/stories/lookup")
def lookup_bookmarks(payload: BookmarkLookup):
    """이 브라우저가 저장한 ID만 다시 조회한다. 목록을 서버에 저장하지 않는다."""
    page = _page(
        query=payload.q, story_ids=[str(sid) for sid in payload.ids],
        sort=payload.sort, limit=100,
    )
    return JSONResponse(page.items, headers={
        "Cache-Control": "private, no-store", "X-Total-Count": str(page.total),
    })


@router.get("/stories/{story_id}")
def get_story(story_id: str):
    """공개 본문, 참고 링크 및 출처별 최근 관측 결과를 제공한다."""
    _ensure_uuid(story_id)
    sid = str(uuid.UUID(story_id))
    try:
        story = read_story(get_db(), sid)
    except ArchiveUnavailable as exc:
        raise HTTPException(503, "글을 불러오지 못했습니다. 잠시 후 다시 시도하세요.") from exc
    if not story:
        raise HTTPException(404, "스토리를 찾을 수 없습니다")
    # 웹에서 옛 글을 열 때 추적 레코드가 하나도 없으면 기존처럼 등록한다.
    citations = story["citations"]
    if citations and not story.get("tracking_unavailable") and all(
        "track_last_checked" not in c for c in citations
    ):
        register_citations(sid, citations)
    return story


@router.post("/recheck/{story_id}")
async def manual_recheck(story_id: str, request: Request):
    """수동 재검사 트리거. 응답에 새 상태 포함."""
    if getattr(request.app.state, "demo", False):
        raise HTTPException(409, "예시 출처는 외부에 접속해 재검사하지 않습니다.")
    _ensure_uuid(story_id)
    allowed, retry_after, reason = check_recheck_ratelimit(request)
    if not allowed:
        raise HTTPException(
            429, f"{reason}. {retry_after}초 후 다시 시도하세요.",
            headers={"Retry-After": str(retry_after)},
        )
    n = await recheck_one_story(story_id)
    if n == 0:
        # 추적 레코드가 없으면 등록 후 한 번 검사
        resp = await asyncio.to_thread(
            lambda: get_db().table("stories").select("citations").eq("id", story_id).limit(1).execute()
        )
        if not resp.data:
            raise HTTPException(404, "스토리를 찾을 수 없습니다")
        citations = resp.data[0].get("citations") or []
        if not citations:
            return {"checked": 0}
        await asyncio.to_thread(register_citations, story_id, citations)
        n = await recheck_one_story(story_id)

    status_map = await asyncio.to_thread(get_status_map, [story_id])
    return {"checked": n, "statuses": status_map.get(story_id, {})}
