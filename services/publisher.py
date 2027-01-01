"""확인된 로컬 원문에서 하루 분류별 한 건까지 공개 기록을 발행한다."""

import asyncio
import logging
import os
from collections import Counter
from datetime import UTC, datetime, timedelta

import httpx

from services.db import get_db
from services.publication_rules import KST, classify, render
from services.tracker import fetch_observation

logger = logging.getLogger(__name__)
ENABLED = os.getenv("PUBLISHER_ENABLED", "false").lower() == "true"
INTERVAL_SEC = 1800
CATEGORIES = ("kindness", "critique")
_FIELDS = ("id,source,url,title,body_text,content_hash,status,http_code,captured_at,"
           "hard_deleted_at,selection_reason")
_last_result = None
_last_run_at = None


def _now():
    return datetime.now(UTC)


def _history(db):
    return (db.table("publication_log").select("category,source,day_kst,published_at")
            .order("published_at", desc=True).limit(20).execute().data or [])


def get_status(db=None):
    """/api/stats용. 미설정 배포에서는 새 스키마를 요구하지 않는다."""
    status = {"enabled": ENABLED, "last_run_at": _last_run_at,
              "last_result": _last_result, "last_published_at": None,
              "recent": {category: 0 for category in CATEGORIES}, "stale": False}
    if not ENABLED:
        return status
    try:
        db = db or get_db()
        last = (db.table("stories").select("created_at").order("created_at", desc=True)
                .limit(1).execute().data)
        stamp = last[0]["created_at"] if last else None
        status["last_published_at"] = stamp
        status["stale"] = not stamp or _now() - datetime.fromisoformat(stamp) >= timedelta(hours=48)
        counts = Counter(r["category"] for r in _history(db))
        status["recent"] = {key: counts[key] for key in CATEGORIES}
    except Exception as exc:
        logger.warning("[publisher] 상태 조회 실패 %s", type(exc).__name__)
        status["last_result"] = dict.fromkeys(CATEGORIES, "error")
    return status


def _candidates(db, status, now, categories, history):
    # 페이지를 넘겨도 부적합한 글과 원격 참조가 뒤의 후보를 가리지 않게 한다.
    found = []
    page_size = 128
    offset = 0
    while True:
        query = (db.table("captured_posts").select(_FIELDS)
                 .eq("status", status).not_.is_("body_text", "null")
                 .not_.is_("captured_at", "null")
                 .is_("promoted_story_id", "null").is_("promotion_status", "null")
                 .is_("selection_reason", "null")
                 .or_(f"promotion_retry_at.is.null,promotion_retry_at.lte.{now.isoformat()}"))
        if status == "live":
            query = (query.eq("http_code", 200).is_("hard_deleted_at", "null")
                     .gte("captured_at", (now - timedelta(days=30)).isoformat()))
        else:
            query = query.in_("http_code", [404, 410]).not_.is_("hard_deleted_at", "null")
        rows = (query.order("captured_at", desc=True).order("id")
                .range(offset, offset + page_size - 1).execute().data or [])
        for row in rows:
            record = classify(row)
            if record and record.category in categories:
                found.append((record, row))
        if len(rows) < page_size:
            break
        offset += page_size
    # 드물게 발행된 출처부터, 건수가 같으면 최신 원문부터 확인한다.
    counts = Counter(r["source"] for r in history)
    return sorted(found, key=lambda pair: counts[pair[1]["source"]])


def _defer(db, row, now):
    (db.table("captured_posts")
     .update({"promotion_retry_at": (now + timedelta(hours=6)).isoformat()})
     .eq("id", row["id"]).is_("promoted_story_id", "null")
     .is_("promotion_status", "null").execute())


def _publish(db, row, record, now):
    body, title = render(record, row, now)
    return db.rpc("publish_capture", {
        "p_capture_id": row["id"], "p_hash": row["content_hash"],
        "p_category": record.category, "p_body": body, "p_citation_title": title,
        "p_expected_code": row["http_code"], "p_published_at": now.isoformat(),
    }).execute().data


async def _still_live(row, client):
    obs = await fetch_observation(row["url"], client, capture_text=True)
    return (obs.get("net") == "ok" and obs.get("http_code") == 200
            and obs.get("article_status") == "live" and not obs.get("bot_challenge")
            and not obs.get("html_truncated") and obs.get("final_url") == row["url"]
            and obs.get("article_hash") == row["content_hash"])


async def _try_candidates(db, category, candidates, client):
    tried = set()
    for record, row in candidates:
        if record.category != category or (row["status"] == "live" and row["source"] in tried):
            continue
        tried.add(row["source"])
        if row["status"] == "live":
            try:
                verified = await _still_live(row, client)
            except Exception as exc:
                logger.warning("[publisher] 원문 재검사 실패 %s", type(exc).__name__)
                verified = False
            if not verified:
                await asyncio.to_thread(_defer, db, row, _now())
                continue
        story_id = await asyncio.to_thread(_publish, db, row, record, _now())
        if story_id:
            return "published"
        # 같은 URL·해시, 동시 실행, 관측 상태 변경도 원자적 DB 검사에서 걸러진다.
        await asyncio.to_thread(_defer, db, row, _now())
    return "retry" if tried else "no_candidate"


async def publish_once(db):
    now = _now()
    day = now.astimezone(KST).date().isoformat()
    history = await asyncio.to_thread(_history, db)
    counts = Counter(item["category"] for item in history)
    result = {item["category"]: "quota" for item in history if item["day_kst"] == day}
    needed = sorted((key for key in CATEGORIES if key not in result), key=lambda k: counts[k])
    if not needed:
        return result
    deleted = await asyncio.to_thread(_candidates, db, "deleted", now, needed, history)
    async with httpx.AsyncClient() as client:
        for category in needed:
            try:
                outcome = await _try_candidates(db, category, deleted, client)
                if category == "kindness" and outcome != "published":
                    live = await asyncio.to_thread(_candidates, db, "live", now, [category], history)
                    fallback = await _try_candidates(db, category, live, client)
                    if fallback != "no_candidate":
                        outcome = fallback
                result[category] = outcome
            except Exception as exc:
                logger.warning("[publisher] %s 발행 실패 %s", category, type(exc).__name__)
                result[category] = "error"
    return result


async def background_loop(ready: asyncio.Event):
    global _last_result, _last_run_at
    await asyncio.sleep(10)
    while True:
        try:
            db = await asyncio.to_thread(get_db)
            _last_result = await publish_once(db)
            status = await asyncio.to_thread(get_status, db)
            if status["stale"]:
                logger.warning("[publisher] 48시간 내 공개 글 없음. 최근 결과 %s", _last_result)
            else:
                logger.info("[publisher] 발행 결과 %s", _last_result)
        except Exception as exc:
            _last_result = dict.fromkeys(CATEGORIES, "error")
            logger.warning("[publisher] 발행 주기 실패 %s", type(exc).__name__)
        _last_run_at = _now().isoformat()
        # 수집 직후에 한 번 확인하고, 수집기가 멈춰도 독립적으로 재시도한다.
        try:
            await asyncio.wait_for(ready.wait(), timeout=INTERVAL_SEC)
        except TimeoutError:
            pass
        ready.clear()
