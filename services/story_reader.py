"""웹과 에이전트가 함께 쓰는 공개 기록 조회. 캡처 저장소는 조회하지 않는다."""

import logging
import re
from dataclasses import dataclass
from typing import Literal

from services.archive import PENDING_MARKER
from services.threshold import DEFAULT_THRESHOLD, compute_effective_threshold, count_citation_signals
from services.tracker import get_status_map, is_untrackable_source
from services.wayback import get_wayback_map

logger = logging.getLogger(__name__)

PublicView = Literal["all", "kindness", "critique", "archived", "deleted", "live"]
StorySort = Literal["newest", "oldest", "votes"]


@dataclass
class StoryPage:
    items: list[dict]
    total: int


class ArchiveUnavailable(Exception):
    """공개 기록을 불러올 수 없는 경우. DB 오류 내용은 서버에만 기록한다."""


# 목록(list_stories)용 컬럼. 캡처 승격(009)·가치 점수(012) 컬럼은 미적용 환경에서 400
# 나므로 한 번 시도 후 실패하면 해당 묶음만 빼고 폴백, 그 결과를 캐시한다(매 요청 이중질의 방지).
_LIST_BASE_COLS = (
    "id,category,body,vote_count,archived_at,arweave_tx_id,arweave_url,"
    "created_at,gap_score,community_count,news_count,poetic_reason,volatility_score"
)
_LIST_CAPTURE_COLS = ",from_capture,origin_captured_url,captured_hard_deleted_at"
_LIST_VALUE_COLS = ",value_score"
_capture_cols_ok: bool | None = None
_value_col_ok: bool | None = None


def _mask_pending(story: dict) -> None:
    """업로드 진행 중 임시 마커('__pending__')가 UI에 '박제됨'으로 새어나가지 않게 정리."""
    if story.get("arweave_tx_id") == PENDING_MARKER:
        story["arweave_tx_id"] = None
        story["arweave_url"] = None


def _augment_with_status(story: dict, status_by_url: dict, wayback_by_url: dict | None = None) -> dict:
    """citations 배열에 track_status / track_last_checked / deleted_count 머지.
    deleted_count/blocked_count 는 표시용 raw 카운트(soft 포함)다.
    wayback_by_url 가 있으면 각 출처에 archive_url(중립 외부 스냅샷)도 머지한다."""
    citations = [
        {"uri": c["uri"], "title": c["title"] if isinstance(c.get("title"), str) else c["uri"]}
        for c in (story.get("citations") or [])
        if isinstance(c, dict) and isinstance(c.get("uri"), str)
    ]
    wayback_by_url = wayback_by_url or {}
    deleted = 0
    blocked = 0
    for c in citations:
        info = status_by_url.get(c.get("uri"))
        if info:
            c["track_status"] = info["status"]
            c["track_last_checked"] = info["last_checked"]
            c["track_http_code"] = info["http_code"]
            c["track_reason"] = info.get("reason")
            c["track_first_seen"] = info.get("first_seen")
            c["track_check_count"] = info.get("check_count", 0)
            c["track_next_check_at"] = info.get("next_check_at")
            c["track_error_count"] = info.get("error_count", 0)
            # 콘텐츠 지문(투명성): 첫 생존 확인 시점 가시 텍스트의 sha256.
            # 원문 재공개 없이 '그 시각에 이 내용이 존재했음'을 제3자가 대조 가능.
            c["content_fingerprint"] = info.get("baseline_hash")
            c["fingerprint_at"] = info.get("baseline_at")
            c["track_untrackable"] = is_untrackable_source(
                c.get("uri"), info["http_code"], info.get("reason"))
            if info["status"] == "deleted":
                deleted += 1
            elif info["status"] == "blocked":
                blocked += 1
        else:
            c["track_status"] = "unchecked"
            c["track_untrackable"] = is_untrackable_source(c.get("uri"))
        # Wayback 위임 스냅샷: 성공분만 영속 링크를 노출('삭제 전 원본 스냅샷' 증거).
        wb = wayback_by_url.get(c.get("uri"))
        if wb:
            c["archive_status"] = wb.get("status")
            if wb.get("status") == "success" and wb.get("snapshot_url"):
                c["archive_url"] = wb["snapshot_url"]
    story["citations"] = citations
    story["deleted_count"] = deleted
    story["blocked_count"] = blocked
    return story


# 검색어 정제: PostgREST or_/ilike 구조 문자(* % _ , ( ) \ ")를 제거해 필터 깨짐·와일드카드
# 인젝션을 막고 정제된 부분일치 키워드만 남긴다(길이 상한 80). 한글·영문·공백·하이픈은 보존.
_SEARCH_STRIP_RE = re.compile(r'[%_,()*\\"]+')


def _sanitize_search(q: str | None) -> str:
    if not q:
        return ""
    cleaned = _SEARCH_STRIP_RE.sub(" ", q)
    return " ".join(cleaned.split())[:80]


def _get_list_status_map(db, story_ids: list[str]) -> dict:
    """목록 배지·임계값에 필요한 필드만 조회(상세의 추적 이력·지문은 제외)."""
    if not story_ids:
        return {}
    resp = (
        db.table("citation_checks")
        .select("story_id,url,status,http_code,baseline_at")
        .in_("story_id", story_ids)
        .execute()
    )
    out: dict = {}
    for row in resp.data or []:
        out.setdefault(row["story_id"], {})[row["url"]] = row
    return out


def _with_optional_columns(execute):
    """기존 Supabase 스키마에서도 사용 가능한 컬럼만 선택한다."""
    global _capture_cols_ok, _value_col_ok

    # tracker._is_missing_column_error 와 달리 '어느 컬럼이 없는가'의 귀속(아래 msg 검사)을
    # 따로 해야 해서 일반 판별만 하는 로컬 헬퍼를 둔다 — 공용 헬퍼는 generic-OR-특정컬럼
    # 판정이라 묶음별(009/012) 캐시 귀속에 그대로 쓰면 오귀속된다. 판별 문자열을 바꿀 땐
    # tracker 쪽과 함께 갱신할 것.
    def _is_missing_col(e: Exception) -> bool:
        msg = str(e).lower()
        return ("42703" in msg or "pgrst204" in msg
                or "does not exist" in msg or "could not find" in msg)

    # 선택 컬럼 묶음(009 캡처·012 가치)을 각각 시도하고, '컬럼 부재'만 영구 캐시(False)
    # 한다. 일시적 연결오류를 캐시하면 프로세스 기동 직후 한 번 실패했다는 이유로 배지가
    # 재시작 전까지 영영 사라진다 → 일시 오류는 캐시하지 말고 이번 요청만 폴백한다.
    # 묶음별 독립 캐시: 009만 적용된 환경에서 012 부재가 from_capture 배지를 끄지 않게.
    attempts = []
    if _capture_cols_ok is not False and _value_col_ok is not False:
        attempts.append((_LIST_BASE_COLS + _LIST_CAPTURE_COLS + _LIST_VALUE_COLS, "both"))
    if _capture_cols_ok is not False:
        attempts.append((_LIST_BASE_COLS + _LIST_CAPTURE_COLS, "capture"))
    if _value_col_ok is not False:
        attempts.append((_LIST_BASE_COLS + _LIST_VALUE_COLS, "value"))
    attempts.append((_LIST_BASE_COLS, "base"))

    resp = None
    last_err: Exception | None = None
    for cols, tier in attempts:
        # 바로 앞 시도에서 부재가 확인된 컬럼은 같은 요청 안에서도 다시 질의하지 않는다.
        if tier in ("both", "capture") and _capture_cols_ok is False:
            continue
        if tier in ("both", "value") and _value_col_ok is False:
            continue
        try:
            resp = execute(cols)
            if tier in ("both", "capture"):
                _capture_cols_ok = True
            if tier in ("both", "value"):
                _value_col_ok = True
            break
        except Exception as e:
            last_err = e
            if not _is_missing_col(e):
                logger.warning(f"[stories] 선택컬럼 일시 조회 실패(캐시 안 함, tier={tier}): {e!r}")
                continue   # 일시 오류: 캐시 없이 다음(더 좁은) 조합 시도
            msg = str(e).lower()
            if "from_capture" in msg or "origin_captured_url" in msg \
                    or "captured_hard_deleted_at" in msg:
                _capture_cols_ok = False
            if "value_score" in msg:
                _value_col_ok = False
    if resp is None:
        # 모든 조합 실패 = base(항상 마지막 시도)까지 이미 실패한 연쇄 일시 오류.
        # 같은 쿼리를 5번째로 재실행하지 않고(어차피 같은 장애) 503 으로 정직하게 알린다.
        logger.warning(f"[stories] 목록 조회 전 조합 실패: {last_err!r}")
        raise ArchiveUnavailable() from last_err
    return resp


def _story_query(
    db, cols: str, term: str, view: PublicView | Literal["extreme"], *,
    count: bool = False, voter_id: str | None = None, story_ids: list[str] | None = None,
):
    """웹 목록, 구독과 에이전트 검색에 같은 공개 조건을 적용한다."""
    # 빈 임베드로 관계 유무만 확인한다. 투표자 ID나 중복된 출처 행은 전송하지 않는다.
    if view in ("deleted", "live"):
        cols += ",citation_checks!inner()"
    if voter_id is not None:
        cols += ",votes!inner()"
    sel = db.table("stories").select(cols, count="exact" if count else None)
    if view in ("kindness", "critique"):
        sel = sel.eq("category", view)
    elif view == "archived":
        sel = sel.not_.is_("arweave_tx_id", "null").neq("arweave_tx_id", PENDING_MARKER)
    elif view in ("deleted", "live"):
        sel = sel.eq("citation_checks.status", view)
    elif view == "extreme":
        sel = sel.in_("gap_score", ["extreme", "high"])
    if voter_id is not None:
        sel = sel.eq("votes.user_id", voter_id)
    if story_ids is not None:
        sel = sel.in_("id", story_ids)
    if term:
        sel = sel.or_(f"body.ilike.*{term}*,poetic_reason.ilike.*{term}*")
    return sel


def read_feed_stories(db, view: PublicView | Literal["extreme"], query: str = "") -> list[dict]:
    """피드는 전문과 인용 링크만 필요하므로 별도 상태 조회 없이 한 페이지를 제공한다."""
    term = _sanitize_search(query)
    if query.strip() and not term:
        return []

    def execute(cols: str):
        sel = _story_query(db, cols + ",citations", term, view)
        date = "archived_at" if view == "archived" else "created_at"
        return sel.order(date, desc=True).order("id").limit(50).execute()

    return _with_optional_columns(execute).data or []


def read_story_page(
    db, *, query: str = "", view: PublicView = "all", sort: StorySort = "newest",
    offset: int = 0, limit: int = 50, voter_id: str | None = None,
    story_ids: list[str] | None = None,
) -> StoryPage:
    """검색·필터 후 안정적으로 정렬한다. 동일 시각은 ID로 구분한다."""
    term = _sanitize_search(query)
    if (query.strip() and not term) or story_ids == []:
        return StoryPage([], 0)

    def execute(cols: str) -> StoryPage:
        def filtered():
            return _story_query(db, cols, term, view, count=True, voter_id=voter_id, story_ids=story_ids)

        sel = filtered()
        if sort == "votes":
            sel = sel.order("vote_count", desc=True)
        sel = sel.order("created_at", desc=sort != "oldest").order("id")
        try:
            response = sel.range(offset, offset + limit - 1).execute()
        except Exception as exc:
            if not offset or getattr(exc, "code", None) != "PGRST103":
                raise
            # PostgREST는 마지막 행을 넘는 offset에 416을 반환한다. 클라이언트
            # 예외에는 Content-Range가 없어서 같은 조건으로 총건수만 다시 가져온다.
            return StoryPage([], filtered().limit(1).execute().count or 0)
        rows = response.data or []
        return StoryPage(rows, response.count if response.count is not None else len(rows))

    page = _with_optional_columns(execute)
    stories = page.items
    ids = [s["id"] for s in stories]
    # 출처 추적 상태는 배지/임계값 보조 정보일 뿐 — 조회가 실패해도 목록 자체는
    # 내려준다(추적 조회 한 번의 일시 오류로 전체 목록이 500 나지 않게).
    tracking_available = True
    try:
        status_map = _get_list_status_map(db, ids)
    except Exception as e:
        logger.warning(f"[stories] 목록 추적 조회 실패 — 추적 정보 없이 목록 반환: {e}")
        status_map = {}
        tracking_available = False
    for s in stories:
        if not tracking_available:
            s["tracking_unavailable"] = True
        s.pop("votes", None)
        s.pop("citation_checks", None)
        _mask_pending(s)
        urls_status = status_map.get(s["id"], {})
        sig = count_citation_signals(list(urls_status.values()))
        s["deleted_count"] = sig["deleted"]      # 표시용 raw (배지/필터)
        s["blocked_count"] = sig["blocked"]
        s["citation_count"] = len(urls_status)
        s["live_count"] = sum(r["status"] == "live" for r in urls_status.values())
        s["witnessed_deleted_count"] = sig["hard_deleted"]
        # 동적 임계값: 자동 박제 판단과 일치하도록 hard 신호(404/410/403)로만 인하
        eff = compute_effective_threshold(
            s.get("gap_score"), sig["hard_deleted"], sig["hard_blocked"]
        )
        s["effective_threshold"] = eff["threshold"]
        s["urgency"] = eff["urgency"]
        s["default_threshold"] = DEFAULT_THRESHOLD
    return page


def read_story(db, story_id: str) -> dict | None:
    """공개 필드와 기존 관측 기록만 조회한다. 누락된 출처를 등록하거나 외부에 접속하지 않는다."""
    resp = _with_optional_columns(
        lambda cols: db.table("stories").select(cols + ",citations")
        .eq("id", story_id).limit(1).execute()
    )
    if not resp.data:
        return None
    story = resp.data[0]
    _mask_pending(story)
    try:
        by_url = get_status_map([story_id]).get(story_id, {})
    except Exception as exc:
        logger.warning("[stories] 상세 추적 조회 실패: %s", exc)
        story["tracking_unavailable"] = True
        by_url = {}
    cite_urls = [c.get("uri") for c in story.get("citations") or [] if isinstance(c, dict)]
    try:
        wayback_by_url = get_wayback_map(cite_urls)
    except Exception:
        wayback_by_url = {}

    out = _augment_with_status(story, by_url, wayback_by_url)
    # 동적 임계값 머지: 자동 박제 판단과 일치하도록 hard 신호(404/410/403)로만 인하
    sig = count_citation_signals(list(by_url.values()))
    eff = compute_effective_threshold(
        out.get("gap_score"),
        sig["hard_deleted"],
        sig["hard_blocked"],
    )
    out["effective_threshold"] = eff["threshold"]
    out["urgency"] = eff["urgency"]
    out["urgency_reason"] = eff["reason"]
    out["default_threshold"] = DEFAULT_THRESHOLD
    out["witnessed_deleted_count"] = sig["hard_deleted"]
    return out
