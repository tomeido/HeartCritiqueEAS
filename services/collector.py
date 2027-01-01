"""커뮤니티 화제글 선제 수집기 (Proactive Collector).

공개 목록에서 발견한 원문을 비공개로 보관하고 tracker로 삭제를 감시한다.

봇탐지 최소화 원칙(직접 긁는 양을 최소화):
  · 공식 RSS 또는 공개 HTML 목록을 폴링한다. 수집 대상·보류 사유는
    services.community_sources 의 카탈로그에서 한 번에 관리한다.
  · 신규 URL 을 DB 대기열에 먼저 저장하고, 실패는 지수 백오프로 재시도한다.
  · 첫 정상 본문·HTML·미디어를 보존하며 기존 원본은 덮어쓰지 않는다.
  · 요청 사이에 지터, 봇차단 코드(403/429/430/503)엔 그 출처를 이번 주기 건너뜀.
  · SSRF 방어·EUC-KR 디코딩·삭제 판정은 services.tracker 의 검증된 함수를 재사용.

captured_posts는 비공개이며 원문을 공개 피드나 이야기로 발행하지 않는다.
"""

import asyncio
import html as html_mod
import os
import random
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from typing import Optional
from urllib.parse import urlsplit, urlunsplit

import httpx

from services.community_sources import COMMUNITY_SOURCES, is_board_article, parse_html_source
from services.db import get_db
from services import discovery, local_archive, originality, preservation
from services.tracker import (
    BOT_BLOCK_CODES,
    MAX_REDIRECTS,
    RECHECK_QUEUE_FILTER,
    USER_AGENT,
    _baseline_from_row,
    _build_update,
    _due_filter,
    _is_missing_column_error,
    _visible_text,
    decide_status,
    fetch_observation,
)
from services.value import assess_value
from services.volatility import predict_volatility
from services.wayback import enqueue as wayback_enqueue

import logging
logger = logging.getLogger(__name__)


# migrations/009의 volatility_score·hard_deleted_at 컬럼 지원 여부.
_tracking_cols_supported: Optional[bool] = None


def _tracking_cols_state(db) -> Optional[bool]:
    """추적 컬럼 확인. 네트워크 등 일시 오류는 캐시하지 않고 재검사를 미룬다."""
    global _tracking_cols_supported
    if _tracking_cols_supported is None:
        try:
            (db.table("captured_posts")
             .select("volatility_score,hard_deleted_at").limit(1).execute())
            _tracking_cols_supported = True
        except Exception as e:
            if any(_is_missing_column_error(e, col) for col in ("volatility_score", "hard_deleted_at")):
                _tracking_cols_supported = False
                logger.info("[collector] 추적 컬럼(009) 미설치 — 삭제 위험·확정 삭제 시각 기록 생략.")
            else:
                logger.warning(f"[collector] 추적 컬럼 판별 일시 실패(캐시 안 함): {e!r}")
                return None
    return _tracking_cols_supported


def _tracking_cols(db) -> bool:
    """최초 캡처 시 추적 컬럼이 확인된 경우에만 추가 필드를 쓴다."""
    return bool(_tracking_cols_state(db))


# migrations/011(가치 점수) 컬럼 지원 여부 — value_score. 미설치 환경에서는 payload 에서
# 빼 400 을 피한다(_tracking_cols 와 동일 패턴).
_value_col_supported: Optional[bool] = None


def _value_col(db) -> bool:
    global _value_col_supported
    if _value_col_supported is None:
        try:
            db.table("captured_posts").select("value_score").limit(1).execute()
            _value_col_supported = True
        except Exception as e:
            # 컬럼 부재(010 미적용)일 때만 영구 캐시. 일시적 연결오류를 False 로 굳히면
            # 재시작 전까지 value_score 기록이 조용히 꺼진다(routers/stories 와 동일 교훈)
            # — 일시 오류는 캐시하지 않고 이번 호출만 생략, 다음 호출이 재판별한다.
            if _is_missing_column_error(e, "value_score"):
                _value_col_supported = False
                logger.info("[collector] captured_posts.value_score(010) 미설치 — 가치 점수 "
                            "기록 생략. migrations/011 적용 시 기록 가능.")
            else:
                logger.warning(f"[collector] value_score 판별 일시 실패(캐시 안 함): {e!r}")
                return False
    return _value_col_supported

# 기본 비활성: migrations/006 적용 후 COLLECTOR_ENABLED=true 로 명시적으로 켠다(외부 폴링 시작).
COLLECTOR_ENABLED = os.environ.get("COLLECTOR_ENABLED", "false").lower() == "true"
# 원글 선별은 migrations/014가 필요하므로 구버전 DB에서는 별도로 활성화한다.
COLLECTOR_ORIGINALS_ONLY = os.environ.get("COLLECTOR_ORIGINALS_ONLY", "false").lower() == "true"
WIDE_CAPTURE = os.environ.get("COLLECTOR_WIDE_CAPTURE", "false").lower() == "true"
REVISIT_BATCH = max(0, int(os.environ.get("COLLECTOR_REVISIT_BATCH", "0")))
COLLECTOR_INTERVAL_SEC = int(os.environ.get("COLLECTOR_INTERVAL_SEC", "600"))
COLLECTOR_INITIAL_DELAY_SEC = int(os.environ.get("COLLECTOR_INITIAL_DELAY_SEC", "90"))
# 한 주기당 새 본문 캡처 상한(백프레셔·정중함). 발견이 많아도 본문 GET 은 이 수로 제한.
COLLECTOR_MAX_CAPTURE_PER_CYCLE = int(os.environ.get("COLLECTOR_MAX_CAPTURE_PER_CYCLE", "20"))
COLLECTOR_RECHECK_BATCH = int(os.environ.get("COLLECTOR_RECHECK_BATCH", "15"))
COLLECTOR_FEED_ITEMS = int(os.environ.get("COLLECTOR_FEED_ITEMS", "30"))   # 피드당 상위 N개만
FEED_TIMEOUT = 15
MAX_FEED_BYTES = 2_000_000   # 피드 본문 상한 2MB
# 요청 사이 지터(초) — 사람 브라우징처럼 보이게 + 서버 부하 최소화
_JITTER_LO = float(os.environ.get("COLLECTOR_JITTER_LO", "1.5"))
_JITTER_HI = float(os.environ.get("COLLECTOR_JITTER_HI", "4.0"))

# 수집 루프와 공개 목록은 같은 카탈로그를 사용한다. 기존 (domain, url) 계약은 유지.
COMMUNITY_FEEDS = [
    (source["domain"], source["url"])
    for source in COMMUNITY_SOURCES if source["enabled"]
]
_SOURCE_BY_URL = {source["url"]: source for source in COMMUNITY_SOURCES}
_source_results: dict[str, dict] = {}
_feed_cursor = 0  # 예산이 피드 수보다 작아도 매 주기 시작점을 돌려 모든 출처에 기회를 준다.

# 모듈 상태 (대시보드/stats 용)
_last_poll_at: Optional[datetime] = None
_next_poll_at: Optional[datetime] = None
_last_result: Optional[dict] = None
_selection_day: str | None = None
_selected_today: int | None = None
_storage_status: dict | None = None
_blocked_sources: set[str] = set()


def _selection_status() -> dict:
    today = datetime.now(timezone.utc).date().isoformat()
    return {"date": today, "selected_today": _selected_today if today == _selection_day else None}


def _refresh_selection_count(db) -> None:
    global _selection_day, _selected_today
    now = datetime.now(timezone.utc)
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
    try:
        result = (db.table("captured_posts").select("id", head=True, count="exact")
                  .not_.is_("selected_at", "null")
                  .gte("selected_at", midnight).execute())
        _selected_today = result.count
        _selection_day = now.date().isoformat()
    except Exception:
        logger.warning("[collector] 일일 원글 선정 집계 실패")


async def _storage_available(db) -> bool:
    global _storage_status
    try:
        _storage_status = await asyncio.to_thread(local_archive.status, db)
        if _storage_status is not None:
            return _storage_status["available"]
        return await asyncio.to_thread(preservation.storage_available)
    except Exception as exc:
        _storage_status = {"backend": "local", "available": False, "error": "inventory"}
        logger.warning("[collector] 로컬 캡처 저장소 확인 실패 %s", type(exc).__name__)
        return False


def get_status() -> dict:
    """대시보드용 수집기 상태 스냅샷."""
    return {
        "enabled": COLLECTOR_ENABLED,
        "interval_sec": COLLECTOR_INTERVAL_SEC,
        "feeds": len(COMMUNITY_FEEDS),
        "next_poll_at": _next_poll_at.isoformat() if _next_poll_at else None,
        "last_poll_at": _last_poll_at.isoformat() if _last_poll_at else None,
        "last_result": _last_result,
        "selection": _selection_status(),
        **({"storage": dict(_storage_status)} if COLLECTOR_ENABLED and _storage_status else {}),
        "wide_capture": WIDE_CAPTURE and COLLECTOR_ORIGINALS_ONLY,
    }


def get_sources_status() -> dict:
    """DB 조회 없이 공개 카탈로그와 이 프로세스의 최근 폴링 결과만 반환한다.

    본문·제목·원문 작성자·DB 오류 메시지는 포함하지 않는다. 재시작 뒤에는 미확인으로
    돌아간다. enabled 는 수집 대상 설정이며 실제 작동 여부는 최상위 enabled 와 구분한다.
    """
    sources = []
    for source in COMMUNITY_SOURCES:
        result = {
            "status": "pending" if source["enabled"] else "disabled",
            "last_checked_at": None, "http_code": None, "discovered": 0,
            "captured": 0, "attempted": 0, "capture_errors": 0, "gone_before_capture": 0, "error": None,
        }
        if source["enabled"]:
            result.update(_source_results.get(source["url"], {}))
        sources.append({**source, **result})
    return {**get_status(), "sources": sources}


def _parse_source(source: str, feed_url: str, raw: bytes) -> list[dict]:
    parser = _SOURCE_BY_URL.get(feed_url, {}).get("parser", "rss")
    parsers = {
        "rss": _parse_feed, "clien": _parse_clien_html,
        "bobaedream": _parse_bobaedream_html, "theqoo": _parse_theqoo_html,
        "pann": _parse_pann_html,
    }
    if parser in parsers:
        return parsers[parser](raw)
    return parse_html_source(parser, raw)


def _local(tag: str) -> str:
    """네임스페이스를 떼고 로컬 태그명만(소문자). '{ns}item' → 'item'."""
    return tag.rsplit("}", 1)[-1].lower()


def _parse_feed(raw: bytes) -> list[dict]:
    """RSS 2.0 / Atom 피드에서 (title, url, guid, summary) 추출. 파싱 실패는 빈 리스트.
    ET.fromstring 은 XML 선언의 encoding(EUC-KR 등)을 존중하므로 bytes 를 그대로 넘긴다."""
    try:
        root = ET.fromstring(raw)
    except Exception:
        return []
    out: list[dict] = []
    for node in root.iter():
        if _local(node.tag) not in ("item", "entry"):
            continue
        title = link = guid = summary = None
        for ch in node:
            t = _local(ch.tag)
            if t == "title" and ch.text:
                title = ch.text.strip()
            elif t == "link":
                href = ch.get("href")          # Atom: <link href="...">
                if href:
                    link = href.strip()
                elif ch.text and ch.text.strip():  # RSS: <link>...</link>
                    link = ch.text.strip()
            elif t in ("guid", "id") and ch.text and not guid:
                guid = ch.text.strip()
            elif t in ("description", "summary", "content") and ch.text and not summary:
                summary = ch.text.strip()
        if not link and guid and guid.startswith("http"):
            link = guid
        if link and link.startswith("http"):
            # 공식 뽐뿌 RSS 는 HTTP 글 주소를 주지만 해당 페이지는 JS 로 HTTPS 이동한다.
            # JS 를 실행하지 않는 수집기도 실제 본문을 받을 수 있도록 정규화한다.
            parsed = urlsplit(link)
            if (parsed.scheme == "http" and parsed.hostname
                    and (parsed.hostname == "ppomppu.co.kr"
                         or parsed.hostname.endswith(".ppomppu.co.kr"))):
                link = urlunsplit(parsed._replace(scheme="https"))
            out.append({
                "title": title,
                "url": link,
                "guid": guid or link,
                # 요약은 HTML 이 섞이므로 가시 텍스트만, 길이 제한.
                "summary": (_visible_text(summary)[:2000] if summary else None) or None,
            })
    return out


def _parse_clien_html(raw: bytes) -> list[dict]:
    """클리앙 모두의공원 HTML 목록에서 (title, url, guid, summary) 추출."""
    try:
        text = raw.decode("utf-8", errors="ignore")
    except Exception:
        return []
    
    out = []
    pattern = re.compile(
        r'href="(/service/board/park/\d+[^"]*)"[^>]*>.*?title="([^"]+)"',
        re.DOTALL
    )
    for match in pattern.finditer(text):
        path, title = match.groups()
        clean_path = path.split("?")[0]
        url = f"https://www.clien.net{clean_path}"
        out.append({
            "title": title.strip(),
            "url": url,
            "guid": url,
            "summary": None
        })
    return out


def _parse_bobaedream_html(raw: bytes) -> list[dict]:
    """보배드림 자유게시판 HTML 목록에서 (title, url, guid, summary) 추출."""
    try:
        text = raw.decode("utf-8", errors="ignore")
    except Exception:
        return []
    
    out = []
    pattern = re.compile(
        r'<a\s+class="bsubject"[^>]*href="(/view\?[^"]*No=(\d+)[^"]*)"[^>]*>(.*?)</a>',
        re.DOTALL
    )
    for match in pattern.finditer(text):
        full_tag = match.group(0)
        path, no_val, content = match.groups()
        title_text = re.sub(r'<[^>]+>', '', content).strip()
        title_attr = re.search(r'title="([^"]+)"', full_tag)
        title = title_attr.group(1).strip() if title_attr else title_text
        
        url = f"https://www.bobaedream.co.kr/view?code=freeb&No={no_val}"
        out.append({
            "title": title,
            "url": url,
            "guid": url,
            "summary": None
        })
    return out


def _parse_theqoo_html(raw: bytes) -> list[dict]:
    """더쿠 HOT 게시판 HTML 목록에서 (title, url, guid, summary) 추출.
    구조(2026-07-04 실측): 일반 글은 <td class="title"><a href="/hot/<id>">제목</a>,
    공지는 <tr class="notice ...">, 댓글 수는 별도 앵커(#fragment) — 공지 행을 통째로
    걷어낸 뒤 td.title 의 첫 앵커만 취해 댓글 링크·장식 태그를 배제한다."""
    try:
        text = raw.decode("utf-8", errors="ignore")
    except Exception:
        return []

    # 운영 공지 행 제거 — 캡처 예산이 공지에 낭비되지 않게.
    text = re.sub(r'<tr class="notice[^"]*".*?</tr>', '', text, flags=re.DOTALL)

    out = []
    seen = set()
    pattern = re.compile(
        r'<td class="title">\s*<a href="(/hot/(\d+))">(.*?)</a>',
        re.DOTALL,
    )
    for match in pattern.finditer(text):
        path, _no, content = match.groups()
        # 태그 제거 후 엔티티 디코드(&quot; 등) — 제목은 가치 점수 계산 에 쓰인다.
        title = html_mod.unescape(re.sub(r'<[^>]+>', '', content)).strip()
        if not title:
            continue
        url = f"https://theqoo.net{path}"
        if url in seen:
            continue
        seen.add(url)
        out.append({
            "title": title,
            "url": url,
            "guid": url,
            "summary": None
        })
    return out


def _parse_pann_html(raw: bytes) -> list[dict]:
    """네이트판 랭킹/목록 HTML 에서 (title, url, guid, summary) 추출.
    구조(2026-07-04 실측): 제목은 <dt><h2><a href="/talk/<id>" … title="제목">,
    본문 미리보기는 <dd class="txt"><a href="/talk/<id>">…</a>. 미리보기를 RSS summary
    처럼 넘겨 본문 GET 전 예비 가치·삭제확률 점수의 정확도를 높인다."""
    try:
        text = raw.decode("utf-8", errors="ignore")
    except Exception:
        return []

    # 본문 미리보기 맵: /talk/<id> → 요약 텍스트
    summaries: dict = {}
    for m in re.finditer(
            r'<dd class="txt"><a href="(/talk/\d+)"[^>]*>(.*?)</a>', text, re.DOTALL):
        path, snippet = m.groups()
        snippet = html_mod.unescape(re.sub(r'<[^>]+>', '', snippet)).strip()
        if snippet and path not in summaries:
            summaries[path] = snippet

    out = []
    seen = set()
    pattern = re.compile(
        r'<dt><h2><a href="(/talk/(\d+))"[^>]*title="([^"]*)"[^>]*>',
        re.DOTALL,
    )
    for match in pattern.finditer(text):
        path, _no, title = match.groups()
        title = html_mod.unescape(title).strip()
        if not title:
            continue
        url = f"https://pann.nate.com{path}"
        if url in seen:
            continue
        seen.add(url)
        out.append({
            "title": title,
            "url": url,
            "guid": url,
            "summary": summaries.get(path)
        })
    return out


async def _sleep_jitter() -> None:
    """요청 사이 랜덤 지연(정중한 폴링)."""
    await asyncio.sleep(random.uniform(_JITTER_LO, _JITTER_HI))


async def _fetch_feed(url: str, client: httpx.AsyncClient) -> tuple[Optional[bytes], Optional[int]]:
    """RSS/Atom 피드/HTML 목록 GET. (raw_bytes|None, http_code|None) 반환.
    피드 URL 은 하드코딩된 신뢰 목록이라 SSRF 위험이 낮아 follow_redirects 를 허용한다."""
    headers = {
        "User-Agent": USER_AGENT,
        "Accept-Language": "ko-KR,ko;q=0.9,en;q=0.5",
        "Accept": "text/html,application/xhtml+xml,application/rss+xml,application/atom+xml,application/xml;q=0.9,*/*;q=0.8",
    }
    try:
        async with client.stream("GET", url, timeout=FEED_TIMEOUT,
                                 follow_redirects=True, headers=headers) as resp:
            code = resp.status_code
            if code >= 400:
                return None, code
            chunks: list[bytes] = []
            total = 0
            async for chunk in resp.aiter_bytes():
                chunks.append(chunk)
                total += len(chunk)
                if total >= MAX_FEED_BYTES:
                    break
            return b"".join(chunks), code
    except Exception as e:
        logger.info(f"[collector] feed fetch 실패 {url}: {type(e).__name__}")
        return None, None


def _existing_urls(db, urls: list[str]) -> set:
    """기존 URL 집합. 조회 실패는 호출부에서 해당 피드를 건너뛰고 오류로 표시한다."""
    if not urls:
        return set()
    try:
        cols = "url,captured_at,status,http_code"
        if COLLECTOR_ORIGINALS_ONLY:
            cols += ",selection_reason,body_ref"
        resp = (db.table("captured_posts").select(cols)
                .in_("url", urls).execute())
        # 최초 접근이 일시 차단/오류였던 글은 본문을 아직 확보하지 못했다.
        # 다음 폴링에서 다시 시도하되 이미 보관했거나 hard 삭제된 글은 건너뛴다.
        return {r["url"] for r in (resp.data or [])
                if r.get("captured_at") or r.get("selection_reason") or r.get("body_ref")
                or (r.get("status") == "deleted" and r.get("http_code") in (404, 410))}
    except Exception as e:
        logger.warning(f"[collector] existing 조회 실패: {e}")
        raise RuntimeError("captured URL lookup failed") from e


async def _first_capture_payload(obs: dict, res: dict, now_iso: str,
                                 client: httpx.AsyncClient, title: str | None = None, *,
                                 db=None, source=None, post_id=None) -> dict:
    """Prepare an immutable first snapshot only after article/artifact validation."""
    if obs.get("net") != "ok" or res["status"] != "live":
        return {}
    text = obs.get("text")
    if not text and not (obs.get("media_urls") and obs.get("capture")):
        return {}
    if COLLECTOR_ORIGINALS_ONLY:
        if not obs.get("capture"):
            return {}
        media_count = len(obs.get("media_urls") or [])
        decision = originality.evaluate(title, text, media_count)
        url = obs["capture"]["source_url"]
        wider = (WIDE_CAPTURE and is_board_article(source, url)
                 and obs.get("http_code") == 200 and obs.get("article_status") == "live"
                 and is_board_article(source, obs.get("final_url"))
                 and obs.get("final_url") == url
                 and originality.wider_candidate(title, text, media_count,
                     at_risk=predict_volatility(title, text, url)["hard"]))
        if not (decision.selected or wider):
            return {"selection_reason": decision.reason, "rss_summary": None}
        if db is not None and not media_count and len(text or "") >= 160 and obs.get("article_hash"):
            matches = await asyncio.to_thread(
                lambda: db.table("captured_posts").select("id").eq("content_hash", obs["article_hash"])
                .eq("capture_state", "complete").not_.is_("captured_at", "null")
                .is_("body_ref", "null")
                .neq("url", obs["capture"]["source_url"]).limit(1).execute().data
            )
            if matches:
                return {"selection_reason": "이미 보존된 동일 본문", "rss_summary": None}
    payload = {
        "body_text": text or None,
        "content_hash": obs.get("article_hash") or obs.get("text_hash"),
        "captured_at": now_iso,
    }
    if obs.get("capture"):
        try:
            manifest = await preservation.preserve_capture(obs["capture"], client, db=db, post_id=post_id)
        except preservation.MediaUnavailable:
            return {"body_text": None}  # Image-only retry, no manifest to attach.
        payload.update({
            "capture_manifest_path": manifest["manifest_path"],
            "capture_manifest_sha256": manifest["manifest_sha256"],
            "capture_state": manifest["state"],
        })
        # HTML referencing an unavailable image is insufficient evidence for an
        # image-only article. Keep the partial manifest, but retry first capture.
        if not text and not manifest.get("media_saved"):
            payload.pop("captured_at")
            payload.pop("content_hash")
        elif COLLECTOR_ORIGINALS_ONLY:
            payload["selected_at"] = now_iso
            payload["selection_reason"] = None
    return payload


def _enqueue_wayback(url: str) -> None:
    try:
        wayback_enqueue(url)
    except Exception as e:
        logger.warning(f"[collector] wayback enqueue 실패 {url}: {e}")


async def _capture(db, source: str, feed_url: str, item: dict,
                   client: httpx.AsyncClient) -> bool | None:
    """Return True on capture, False on failure, None after a saved metadata-only decision."""
    url = item["url"]
    # An idempotent metadata insert followed by a conditional update protects
    # earlier evidence even if another worker captures between discovery and GET.
    db.table("captured_posts").upsert({
        "source": source, "feed": feed_url, "url": url,
        "guid": item.get("guid"), "title": item.get("title"),
        "rss_summary": item.get("summary"),
        **({"first_seen": item["first_seen"]} if item.get("first_seen") else {}),
    }, on_conflict="url", ignore_duplicates=True).execute()
    current = db.table("captured_posts").select("*").eq("url", url).limit(1).execute().data[0]
    if current.get("captured_at") or current.get("body_text") or current.get("body_ref"):
        return True
    if current.get("selection_reason"):
        return None
    if current.get("status") == "deleted" and current.get("http_code") in (404, 410):
        return False
    obs = await fetch_observation(url, client, capture_text=True, capture_artifacts=True)
    res = decide_status(obs, url, _baseline_from_row(current))
    now_dt = datetime.now(timezone.utc)
    now_iso = now_dt.isoformat()
    try:
        capture = await _first_capture_payload(obs, res, now_iso, client, item.get("title"),
                                               db=db, source=source, post_id=current["id"])
        if capture and not (capture.get("captured_at") or capture.get("selection_reason")):
            res = {"status": "error", "http_code": obs.get("http_code"),
                   "reason": "image-only article media unavailable", "baseline": None}
    except preservation.CaptureStorageFull:
        raise
    except Exception:
        logger.exception("[collector] artifact 저장 실패: %s", source)
        capture = {}
        res = {"status": "error", "http_code": obs.get("http_code"),
               "reason": "capture artifact storage failed", "baseline": None}
    row = _build_update(res, current, now_iso, adaptive=True, now=now_dt)
    row.update(capture)
    if res["status"] == "deleted" and not current.get("deleted_at"):
        row["deleted_at"] = now_iso
    vsrc = obs.get("text") or item.get("summary") or ""
    if _tracking_cols(db):
        row["volatility_score"] = predict_volatility(item.get("title"), vsrc, url)["score"]
        if res["status"] == "deleted" and res.get("http_code") in (404, 410):
            row["hard_deleted_at"] = current.get("hard_deleted_at") or now_iso
    if _value_col(db):
        row["value_score"] = assess_value(item.get("title"), vsrc)["score"]
    try:
        query = (db.table("captured_posts").update(row).eq("url", url)
                 .is_("captured_at", "null").is_("body_text", "null"))
        if COLLECTOR_ORIGINALS_ONLY:
            query = query.is_("body_ref", "null")
            if not capture.get("captured_at"):
                query = query.is_("selection_reason", "null")
        saved = query.execute().data
    except Exception as e:
        logger.warning(f"[collector] capture 저장 실패 {url}: {e}")
        return False
    if saved and capture.get("selection_reason"):
        return None
    if not capture.get("captured_at") or not saved:
        return False
    _enqueue_wayback(url)
    return True


async def poll_feeds(client: httpx.AsyncClient) -> dict:
    """모든 피드를 정중하게 순회하며 신규 글을 발견·캡처.
    반환: {discovered, captured, skipped_ads}. 광고·거래 글(hard negative)은 캡처하지
    않으므로 DB 에 남지 않고, 피드에 머무는 동안 매 주기 재발견·재스킵된다(HTTP 비용 0).

    모든 발견 URL 은 예산 사용 전에 영속 대기열에 저장한다. 캡처는 도메인별 한 건씩
    돌아가며 주기 예산을 쓴다. 마지막 시도 시각·실패 백오프도 DB 에 저장하므로
    재시작하거나 글이 목록에서 사라져도 재시도와 출처별 공정 분배가 유지된다."""
    global _feed_cursor, _blocked_sources
    _blocked_sources = set()
    db = get_db()
    discovered = 0
    skipped_ads = 0
    reviewed_only = 0
    gone_before_capture = 0
    paused_feeds = set()
    scheduled_urls: set[str] = set()

    # 매 주기 시작점 회전: 신규 출처가 예산보다 많아져도 뒤쪽 피드를 굶기지 않는다.
    feeds = list(COMMUNITY_FEEDS)
    if feeds:
        offset = _feed_cursor % len(feeds)
        feeds = feeds[offset:] + feeds[:offset]
        _feed_cursor = (offset + 1) % len(feeds)

    # 1) 발견: 모든 피드에서 신규 항목만 추린다.
    for source, feed_url in feeds:
        result = {
            "status": "pending", "last_checked_at": datetime.now(timezone.utc).isoformat(),
            "http_code": None, "discovered": 0, "captured": 0,
            "attempted": 0, "capture_errors": 0, "gone_before_capture": 0, "error": None,
        }
        _source_results[feed_url] = result
        new_items: list = []
        if source in _blocked_sources:
            result.update(status="blocked", last_checked_at=None,
                          error="같은 사이트에서 접근을 거부해 이번 확인을 건너뛰었습니다.")
            continue
        try:
            raw, code = await _fetch_feed(feed_url, client)
            result["http_code"] = code
            if raw is None:
                result["status"] = "blocked" if code in BOT_BLOCK_CODES else "error"
                if code in BOT_BLOCK_CODES:
                    _blocked_sources.add(source)
                result["error"] = (f"HTTP {code}: 목록을 가져오지 못했습니다."
                                   if code else "목록 요청에 실패했습니다. 다음 주기에 재시도합니다.")
            else:
                items = _parse_source(source, feed_url, raw)[:COLLECTOR_FEED_ITEMS]
                result["status"] = "ok" if items else "empty"
                if not items:
                    result["error"] = "목록에서 글을 찾지 못했습니다. 접근 제한 또는 목록 구조를 확인해 주세요."
                urls = [it["url"] for it in items]
                existing = await asyncio.to_thread(_existing_urls, db, urls) if urls else set()
                for it in items:
                    if it["url"] in existing or it["url"] in scheduled_urls:
                        continue
                    scheduled_urls.add(it["url"])
                    new_items.append(it)
                result["discovered"] = len(new_items)
                discovered += len(new_items)
                kept = []
                for it in new_items:
                    va = assess_value(it.get("title"), it.get("summary"))
                    if va["hard_negative"]:
                        skipped_ads += 1
                        continue
                    if COLLECTOR_ORIGINALS_ONLY:
                        it["_priority"] = originality.preview_priority(it.get("title"), it.get("summary"))
                        if WIDE_CAPTURE and is_board_article(source, it["url"]):
                            risk = predict_volatility(it.get("title"), it.get("summary"), it["url"])
                            it["_priority"] += risk["score"] + (10 if risk["hard"] else 0)
                    else:
                        it["_priority"] = va["score"] + predict_volatility(
                            it.get("title"), it.get("summary") or "", it.get("url") or ""
                        )["score"]
                    kept.append(it)
                kept.sort(key=lambda it: it["_priority"], reverse=True)
                new_items = kept
                # Persist every eligible discovery before consuming capture budget.
                # Backlog survives feeds changing, application restart, and failures.
                await asyncio.to_thread(discovery.enqueue, db, source, feed_url, new_items)
        except Exception:
            # 한 사이트의 구조 변경/파싱 실패가 다른 출처의 수집을 막지 않는다.
            logger.exception("[collector] 목록 처리 실패: %s", source)
            result["status"] = "error"
            result["error"] = "목록 처리에 실패했습니다. 다음 주기에 재시도합니다."
            new_items = []
        await _sleep_jitter()

    # 2) Drain the durable backlog, including posts no longer present in any feed.
    # Source cooldowns and attempt order are persisted, so restarts stay fair.
    budget = max(0, COLLECTOR_MAX_CAPTURE_PER_CYCLE)
    available = await _storage_available(db)
    per_source = []
    if available and budget:
        domains = [source for source, _ in feeds if source not in _blocked_sources]
        per_source = await asyncio.to_thread(discovery.ready, db, domains, budget,
                                             rank_originals=COLLECTOR_ORIGINALS_ONLY,
                                             recover_failed=WIDE_CAPTURE)
    captured = 0
    idx = [0] * len(per_source)
    progressed = True
    while budget > 0 and progressed:
        progressed = False
        for i, (source, candidates) in enumerate(per_source):
            if budget <= 0:
                break
            if idx[i] >= len(candidates):
                continue
            candidate = candidates[idx[i]]
            idx[i] += 1
            progressed = True
            if candidate["feed"] in paused_feeds:
                continue
            it = discovery.claim(db, candidate)
            if it is None:
                continue
            feed_url = it["feed"]
            result = _source_results.get(feed_url)
            if result is not None:
                result["attempted"] += 1
            try:
                success = await _capture(db, source, feed_url, it, client)
            except preservation.CaptureStorageFull:
                # 저장 공간 부족은 출처의 장애가 아니다. 다음 주기까지 큐를 보존한다.
                discovery.defer_storage(db, it)
                available = False
                budget = 0
                break
            except Exception:
                logger.exception("[collector] 본문 캡처 실패: %s", source)
                success = False
            if success is None:
                # The durable exclusion in captured_posts prevents subsequent
                # discovery/rechecks. Release the duplicate queue entry only
                # after that decision is committed.
                (db.table("discovery_queue").delete().eq("id", it["id"])
                 .eq("status", "capturing").eq("attempts", it["attempts"]).execute())
                reviewed_only += 1
                if result is not None:
                    result["reviewed_only"] = result.get("reviewed_only", 0) + 1
            else:
                outcome = discovery.finish_attempt(db, it, success)
            if success:
                captured += 1
                if result is not None:
                    result["captured"] += 1
            elif success is False and outcome.status == "deleted":
                gone_before_capture += 1
                if result is not None:
                    result["gone_before_capture"] += 1
            elif success is False:
                if result is not None:
                    result["capture_errors"] += 1
                    result["status"] = "error"
                    result["error"] = f"본문 확보 또는 저장 실패 {result['capture_errors']}건."
                # A domain's blocked request pauses all its feeds for this cycle.
                if outcome.pause_feed:
                    paused_feeds.add(feed_url)
                if outcome.pause_source:
                    _blocked_sources.add(source)
                    idx[i] = len(candidates)
            budget -= 1
            await _sleep_jitter()

    if COLLECTOR_ORIGINALS_ONLY:
        await asyncio.to_thread(_refresh_selection_count, db)
    return {"discovered": discovered, "captured": captured, "skipped_ads": skipped_ads,
            "reviewed_only": reviewed_only, "gone_before_capture": gone_before_capture, "storage_available": available,
            **await asyncio.to_thread(discovery.summary, db)}


async def recheck_captured_batch(batch_size: int = COLLECTOR_RECHECK_BATCH, *,
                                 storage_available: bool | None = None) -> int:
    """만기 도래한 captured_posts 를 재검사해 삭제/변화를 감지(적응형 due 순). 검사 수 반환.
    tracker 와 동일하게 hard(404/410) deleted 만 큐에서 영구 제외하고, soft 는 정정 위해 유지."""
    if batch_size <= 0:
        return 0
    db = get_db()
    has_tracking_cols = _tracking_cols_state(db)
    if has_tracking_cols is None:
        logger.warning("[collector] 추적 컬럼 확인 실패로 확정 삭제 시각 기록을 다음 주기로 연기")
        return 0
    if storage_available is None:
        storage_available = await _storage_available(db)
    now = datetime.now(timezone.utc).replace(microsecond=0)
    now_iso = now.isoformat()
    cols = (
        "id,url,source,title,captured_at,body_text,check_count,status,http_code,error_count,"
        "baseline_final_url,baseline_len,baseline_hash,"
        "baseline_del_match,baseline_blk_match,baseline_at"
    )
    if has_tracking_cols:
        cols += ",hard_deleted_at"
    if COLLECTOR_ORIGINALS_ONLY:
        cols += ",body_ref"
    disabled_domains = {
        source["domain"] for source in COMMUNITY_SOURCES if not source["enabled"]
    } - {source["domain"] for source in COMMUNITY_SOURCES if source["enabled"]}
    disabled_domains.update(_blocked_sources)

    local = isinstance(db, local_archive.LocalClient)
    wide = COLLECTOR_ORIGINALS_ONLY and WIDE_CAPTURE

    def due(limit: int, *, recent: bool = False, first: bool = False) -> list[dict]:
        query = (
            db.table("captured_posts")
            .select(cols + ",next_check_at")
            .or_(RECHECK_QUEUE_FILTER)
        )
        # A disabled catalog domain must not continue receiving automated GETs
        # through previously captured rows. Existing evidence stays untouched.
        if disabled_domains:
            query = query.not_.in_("source", sorted(disabled_domains))
        if COLLECTOR_ORIGINALS_ONLY:
            query = query.is_("selection_reason", "null")
            if recent:
                query = query.gte("selected_at", (now - timedelta(days=30)).isoformat())
                if wide:
                    query = (query.not_.is_("selected_at", "null").is_("body_ref", "null")
                             .not_.is_("capture_manifest_path", "null").not_.is_("captured_at", "null"))
        if not storage_available:
            saved = "body_text.not.is.null,captured_at.not.is.null"
            if COLLECTOR_ORIGINALS_ONLY:
                saved += ",body_ref.not.is.null"
            query = query.or_(saved)
        if first:
            # Within the first-check share, take newly due pages before ancient
            # retries. The separate oldest-first share continues to drain them.
            return (query.eq("check_count", 1).lte("next_check_at", now_iso)
                    .order("next_check_at", desc=True, nullsfirst=False).limit(limit).execute().data or [])
        if local:
            # All future timestamps sort after every NULL/due timestamp. Take
            # the index prefix first, avoiding an OR + sort of the entire queue.
            earliest = query.order("next_check_at", nullsfirst=True).limit(limit).execute().data or []
            return [r for r in earliest if not r.get("next_check_at")
                    or datetime.fromisoformat(r["next_check_at"]) <= now]
        return (query.or_(_due_filter(now_iso)).order("next_check_at", nullsfirst=True)
                .order("id").limit(limit).execute().data or [])

    # 신규 원문 추적, 이전 저장소 자료 재확보, 밀린 재검사에 예산을 나눈다.
    reserved = (batch_size // 7 if wide else min(5, batch_size // 3)) if COLLECTOR_ORIGINALS_ONLY else 0
    first_checks = batch_size * 2 // 3 if wide else 0
    try:
        rows = await asyncio.to_thread(due, batch_size)
    except Exception as e:
        logger.warning(f"[collector] recheck 조회 실패: {e}")
        return 0

    if not rows:
        return 0
    if (reserved or first_checks) and len(rows) == batch_size:
        try:
            fresh = await asyncio.to_thread(due, reserved, recent=True) if reserved else []
            if first_checks:
                first = await asyncio.to_thread(due, first_checks, recent=True, first=True)
                first_ids = {r["id"] for r in first}
                fresh = first + [r for r in fresh if r["id"] not in first_ids]
        except Exception as e:
            logger.warning("[collector] 최근 선별 글 조회 실패, 기본 재검사 유지: %s", type(e).__name__)
        else:
            fresh_ids = {row["id"] for row in fresh}
            rows = (fresh + [row for row in rows if row["id"] not in fresh_ids])[:batch_size]
    revisit = set()
    if COLLECTOR_ORIGINALS_ONLY and storage_available and REVISIT_BATCH:
        try:
            sources = [source for source, _ in COMMUNITY_FEEDS if source not in disabled_domains]
            ids = await asyncio.to_thread(local_archive.revisit_ids, db, sources, now_iso,
                                          min(REVISIT_BATCH, batch_size // 3))
            if ids:
                legacy = await asyncio.to_thread(
                    lambda: db.table("captured_posts").select(cols).in_("id", ids).execute().data)
                revisit.update(ids)
                rows = (legacy + [r for r in rows if r["id"] not in revisit])[:batch_size]
        except Exception as exc:
            logger.warning("[collector] 이전 저장소 대상 확인 실패 %s", type(exc).__name__)

    newly_deleted = 0
    newly_hard = 0
    checked = 0
    async with httpx.AsyncClient(max_redirects=MAX_REDIRECTS) as client:
        for row in rows:
            if row["source"] in disabled_domains:
                continue
            needs_capture = not (row.get("captured_at") or row.get("body_text") or row.get("body_ref"))
            refetch = (row["id"] in revisit and storage_available and not row.get("body_text")
                       and is_board_article(row["source"], row["url"]))
            if needs_capture and not storage_available:
                continue
            obs = await fetch_observation(row["url"], client, capture_text=needs_capture or refetch,
                                          capture_artifacts=needs_capture or refetch)
            if obs.get("http_code") in BOT_BLOCK_CODES or obs.get("bot_challenge"):
                disabled_domains.add(row["source"])
            checked += 1
            res = decide_status(obs, row["url"], _baseline_from_row(row))
            prev = row.get("status")
            now_dt = datetime.now(timezone.utc)
            ni = now_dt.isoformat()
            # tracker 와 동일한 payload(상태·기준선·적응형 스케줄)를 공용 헬퍼로 생성.
            # captured_posts 는 적응형 컬럼이 항상 있으므로 adaptive=True. deleted_at·
            # newly_deleted 는 _build_update 가 다루지 않으므로 여기서 처리한다.
            capture = {}
            if (refetch and res["status"] == "live" and res["http_code"] == 200
                    and obs.get("capture") and obs.get("article_status") == "live"
                    and obs.get("final_url") == row["url"] and not obs.get("html_truncated")):
                try:
                    snapshot = {**obs["capture"], "provenance": {
                        "provider": "revisit", "original_url": row["url"], "retrieved_at": ni}}
                    await preservation.preserve_capture(snapshot, client, db=db, post_id=row["id"])
                except preservation.MediaUnavailable:
                    pass  # Leave the old reference eligible for a later retry.
                except preservation.CaptureStorageFull:
                    storage_available = False
                except Exception as exc:
                    logger.warning("[collector] 이전 저장소 글 재확보 실패 %s", type(exc).__name__)
            elif needs_capture:
                try:
                    capture = await _first_capture_payload(obs, res, ni, client, row.get("title"),
                                                           db=db, source=row["source"], post_id=row["id"])
                    if capture and not (capture.get("captured_at") or capture.get("selection_reason")):
                        res = {"status": "error", "http_code": obs.get("http_code"),
                               "reason": "image-only article media unavailable", "baseline": None}
                except preservation.CaptureStorageFull:
                    storage_available = False
                    continue
                except Exception:
                    logger.exception("[collector] 재검사 artifact 저장 실패")
                    res = {"status": "error", "http_code": obs.get("http_code"),
                           "reason": "capture artifact storage failed", "baseline": None}
            upd = _build_update(res, row, ni, adaptive=True, now=now_dt)
            upd.update(capture)
            if capture.get("captured_at") and _value_col(db):
                upd["value_score"] = assess_value(row.get("title"), obs.get("text"))["score"]
            if res["status"] == "deleted" and prev != "deleted":
                upd["deleted_at"] = ni
                newly_deleted += 1
            # 일시적인 본문 변화는 제외하고 HTTP 404/410 최초 확인 시각만 기록한다.
            if (has_tracking_cols and res["status"] == "deleted"
                    and res.get("http_code") in (404, 410)
                    and not row.get("hard_deleted_at")):
                upd["hard_deleted_at"] = ni
                newly_hard += 1
            try:
                query = db.table("captured_posts").update(upd).eq("id", row["id"])
                if capture:
                    query = query.is_("captured_at", "null").is_("body_text", "null")
                if COLLECTOR_ORIGINALS_ONLY and needs_capture:
                    query = query.is_("body_ref", "null")
                    if not capture.get("captured_at"):
                        query = query.is_("selection_reason", "null")
                saved = query.execute().data
                if capture.get("captured_at") and saved:
                    _enqueue_wayback(row["url"])
                    discovery.resolve(db, row["url"], "captured")
                elif saved and capture.get("selection_reason"):
                    db.table("discovery_queue").delete().eq("url", row["url"]).execute()
                elif (saved and res["status"] == "deleted"
                      and res.get("http_code") in (404, 410)):
                    discovery.resolve(db, row["url"], "deleted")
            except Exception as e:
                logger.warning(f"[collector] recheck 갱신 실패 {row['id']}: {e}")
            await _sleep_jitter()

    if newly_deleted or newly_hard:
        logger.info(f"[collector] captured {newly_deleted}건 새로 삭제 감지"
                    f"(hard 확정 {newly_hard}건)")
    if COLLECTOR_ORIGINALS_ONLY:
        await asyncio.to_thread(_refresh_selection_count, db)
    return checked


def _table_exists() -> bool:
    try:
        db = get_db()
        db.table("captured_posts").select("id,capture_manifest_path").limit(1).execute()
        db.table("discovery_queue").select("id").limit(1).execute()
        return True
    except Exception:
        return False


async def background_loop(publication_ready: asyncio.Event | None = None) -> None:
    """앱 lifespan 동안 도는 선제 수집 루프 (피드 폴링 → 캡처 → 삭제 재검사)."""
    global _next_poll_at, _last_poll_at, _last_result

    if not COLLECTOR_ENABLED:
        logger.info("[collector] 비활성화 (COLLECTOR_ENABLED=false)")
        return
    if not _table_exists():
        logger.warning("[collector] 수집 스키마 없음 — migrations/006 및 013 적용 후 "
                       "COLLECTOR_ENABLED=true 로 켜세요. 루프 중단.")
        return

    logger.info(f"[collector] 시작 · feeds={len(COMMUNITY_FEEDS)} · interval={COLLECTOR_INTERVAL_SEC}s")
    await _storage_available(get_db())
    _next_poll_at = datetime.now(timezone.utc) + timedelta(seconds=COLLECTOR_INITIAL_DELAY_SEC)
    try:
        await asyncio.sleep(COLLECTOR_INITIAL_DELAY_SEC)
    except asyncio.CancelledError:
        return

    if COLLECTOR_ORIGINALS_ONLY:
        try:
            boosted = await asyncio.to_thread(
                discovery.prioritize_queued_leads, get_db(), [source for source, _ in COMMUNITY_FEEDS]
            )
            logger.info("[collector] 최근 14일 미시도 선행 후보 %d건 우선순위 조정", boosted)
        except Exception as e:
            # 기존 대기열 보정이 불가능해도 새 글 발견과 재검사는 계속한다.
            logger.warning("[collector] 기존 대기열 우선순위 조정 실패: %s", type(e).__name__)

    while True:
        try:
            _next_poll_at = None
            async with httpx.AsyncClient(max_redirects=MAX_REDIRECTS) as client:
                poll = await poll_feeds(client)
            rechecked = await recheck_captured_batch(storage_available=poll["storage_available"])
            available = await _storage_available(get_db())
            poll["storage_available"] = poll["storage_available"] and available
            if publication_ready is not None and (poll["captured"] or rechecked):
                publication_ready.set()
            _last_poll_at = datetime.now(timezone.utc)
            _last_result = {**poll, "rechecked": rechecked, "at": _last_poll_at.isoformat()}
            if poll["captured"] or rechecked:
                logger.info(f"[collector] 발견 {poll['discovered']} · 캡처 {poll['captured']} "
                            f"· 재검사 {rechecked}")
        except asyncio.CancelledError:
            logger.info("[collector] cancelled")
            return
        except Exception as e:
            logger.warning(f"[collector] loop error: {e}")

        jitter = random.uniform(0.9, 1.1)
        delay = max(60, int(COLLECTOR_INTERVAL_SEC * jitter))
        _next_poll_at = datetime.now(timezone.utc) + timedelta(seconds=delay)
        try:
            await asyncio.sleep(delay)
        except asyncio.CancelledError:
            return
