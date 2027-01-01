"""출처 관측 → 익명 공개 → 통계. 테스트는 인터넷이나 운영 DB를 사용하지 않는다."""

import asyncio
import hashlib
from datetime import UTC, datetime, timedelta

import pytest

from services import localdb, publisher
from services.publication_rules import classify, render

NOW = datetime(2026, 12, 31, 14, 59, tzinfo=UTC)
HELP = "퇴근길에 버스에서 지갑을 잃어버려 몹시 걱정했습니다. 기사님이 지갑을 찾아 주셨어요. 정말 감사합니다."
HARM = "제가 지난달에 퇴사했는데 아직 월급을 받지 못했습니다. 회사에 여러 번 문의한 후 노동청에 신고했습니다."
DONATION = "올해의 마지막 헌혈을 하고 왔네요. 조금이라도 필요한 분들에게 보탬이 되었으면 좋겠습니다."


def capture(body=HELP, number=1, code=404, **changes):
    deleted = code in (404, 410)
    return {
        "url": f"https://www.clien.net/service/board/park/{number}",
        "source": "clien.net", "title": "비공개제목", "body_text": body,
        "captured_at": (NOW - timedelta(days=2)).isoformat(),
        "last_checked": (NOW - timedelta(hours=1)).isoformat(),
        "status": "deleted" if deleted else "live", "http_code": code,
        "hard_deleted_at": (NOW - timedelta(hours=1)).isoformat() if deleted else None,
        "content_hash": hashlib.sha256(body.encode()).hexdigest(), **changes,
    }


@pytest.fixture(params=["sqlite", "turso"])
def db(request, monkeypatch):
    if localdb.resolve_engine(request.param) != request.param:
        pytest.skip("Turso 미설치")
    monkeypatch.setattr(publisher, "_now", lambda: NOW)
    monkeypatch.setattr(publisher, "ENABLED", True)
    return localdb.LocalClient(":memory:", engine=request.param)


@pytest.mark.parametrize("row", [
    capture("요즘 선행 학습에 대한 이야기가 많아요. 아이들 공부를 어떻게 시킬지 저는 아직 잘 모르겠습니다."),
    capture("제가 오늘은 헌혈을 했다면 좋았을 텐데 야근을 하게 되어 내일 갈 수 있을지도 잘 모르겠습니다."),
    capture(HARM, code=200), capture(HARM, code=403), capture(HARM, code=410, status="blocked"),
    capture(HELP + HARM), capture(HELP + " 판매합니다"), capture(HELP + " 010-1234-5678"),
    capture(HELP + "연락처는010-1234-5678입니다"), capture(HELP + "test@example.org입니다"),
    capture("이번에 제가 직접 겪은 일입니다. 담당자가 신청서를 확인했고 환불을 거부한 적은 없었습니다."),
    capture("지하철에서 누가 제 지갑을 훔쳐 가서 찾아 주셨으면 좋겠습니다. 선물로 받은 소중한 지갑입니다."),
    capture("상당히 복잡한 문제가 있었다고 합니다. 그 회사에서 임금 체불 신고가 들어온 건 처음입니다."),
    capture(HELP + " [단독] 뉴스"), capture(title="contact@example.org"),
    capture(url="https://www.clien.net/service/board/park/33?user=private"),
    capture(source="unknown.net"), capture(body_text=None, body_ref="remote/only"),
    capture(content_hash="mismatch"), capture(hard_deleted_at="2025-01-01T10:00:00Z"),
    capture(hard_deleted_at=None), capture(selection_reason="중복"), capture(promotion_status="blocked_pii"),
    capture(promotion_status="pending_review"), capture(promoted_story_id="existing"),
])
def test_unsuitable_evidence_never_qualifies(row):
    assert classify(row) is None


def test_only_fixed_words_and_dates_reach_public_text():
    row = capture(HARM + " 비공개메모", code=410)
    record = classify(row)
    assert record.category == "critique"
    body, title = render(record, row, NOW)
    assert "임금" in body and "확인되지 않았습니다" in body and "410" in body
    assert "비공개" not in body + title and "노동청" not in body
    assert "2026년 12월 31일" in body and "2026년 12월 29일" in body


def test_category_quota_and_korean_midnight(db, monkeypatch):
    db.table("captured_posts").insert([
        capture(), capture(HARM, 2, 410), capture(DONATION, 3),
        capture(HELP, 4, 200), capture(body_text=None, number=5, body_ref="private"),
    ]).execute()
    assert asyncio.run(publisher.publish_once(db)) == {"kindness": "published", "critique": "published"}
    assert asyncio.run(publisher.publish_once(db)) == {"kindness": "quota", "critique": "quota"}
    assert publisher.get_status(db)["recent"] == {"kindness": 1, "critique": 1}
    monkeypatch.setattr(publisher, "_now", lambda: NOW + timedelta(minutes=1))
    assert asyncio.run(publisher.publish_once(db)) == {"kindness": "published", "critique": "no_candidate"}
    assert len(db.table("stories").select("id").execute().data) == 3
    assert db.rpc("delete_orphan_pending_stories", {
        "p_cutoff": (NOW + timedelta(days=30)).isoformat(), "p_max_votes": 2,
    }).execute().data == 0


@pytest.mark.parametrize("override", [{"http_code": 403}, {"article_hash": "edited"},
                                      {"final_url": "https://www.clien.net/"}, {"html_truncated": True},
                                      {"bot_challenge": True}, {"article_status": "deleted"}])
def test_live_source_reverification_and_retry(monkeypatch, db, override):
    override = override.copy()
    row = capture(DONATION, code=200)
    db.table("captured_posts").insert(row).execute()
    seen = []

    async def observe(url, client, *, capture_text):
        assert capture_text
        seen.append(url)
        return {"net": "ok", "http_code": 200, "final_url": url, "article_status": "live",
                "article_hash": row["content_hash"], **override}

    monkeypatch.setattr(publisher, "fetch_observation", observe)
    assert asyncio.run(publisher.publish_once(db))["kindness"] == "retry"
    assert asyncio.run(publisher.publish_once(db))["kindness"] == "no_candidate"
    assert seen == [row["url"]]
    assert not db.table("stories").select("id").execute().data
    override.clear()
    monkeypatch.setattr(publisher, "_now", lambda: NOW + timedelta(hours=6))
    assert asyncio.run(publisher.publish_once(db))["kindness"] == "published"
    story, = db.table("stories").select("*").execute().data
    assert story["from_capture"] and not story["captured_hard_deleted_at"]
    assert "헌혈" in story["body"] and "삭제" not in story["body"]
    assert "비공개제목" not in str(story) and DONATION not in str(story)
    assert seen == [row["url"], row["url"]]


def test_health_and_stats_do_not_treat_running_task_as_fresh(monkeypatch, db):
    from fastapi.testclient import TestClient

    import main

    db.table("stories").insert({"category": "critique", "body": "과거 공개 글",
                                "created_at": (NOW - timedelta(hours=48)).isoformat()}).execute()
    monkeypatch.setattr(publisher, "get_db", lambda: db)
    with TestClient(main.app) as client:
        assert client.get("/health").json()["background"]["publisher"] == "running"
        snapshot = client.get("/api/stats").json()["publisher"]
        assert snapshot["stale"] and snapshot["recent"] == {"kindness": 0, "critique": 0}
        assert "과거 공개 글" not in str(snapshot)
        db.table("captured_posts").insert(capture()).execute()
        asyncio.run(publisher.publish_once(db))
        assert not client.get("/api/stats").json()["publisher"]["stale"]


def test_ineligible_page_and_source_rotation(db):
    db.table("captured_posts").insert([
        capture(number=i, content_hash="not-matching", captured_at=(NOW - timedelta(hours=3)).isoformat())
        for i in range(130)
    ] + [capture(number=201), capture(DONATION, source="dogdrip.net", url="https://www.dogdrip.net/302")]).execute()
    options = publisher._candidates(db, "deleted", NOW, ["kindness"], [{"source": "clien.net"}])
    assert [row["source"] for _, row in options] == ["dogdrip.net", "clien.net"]


def test_bad_source_does_not_block_another_source(db, monkeypatch):
    first = capture(HELP, code=200, captured_at=(NOW - timedelta(hours=4)).isoformat())
    other = capture(DONATION, code=200, source="dogdrip.net", url="https://www.dogdrip.net/11")
    db.table("captured_posts").insert([first, other]).execute()

    async def observe(url, client, *, capture_text):
        if url == first["url"]:
            raise ValueError("parser failed")
        return {"net": "ok", "http_code": 200, "final_url": url, "article_status": "live",
                "article_hash": other["content_hash"]}

    monkeypatch.setattr(publisher, "fetch_observation", observe)
    assert asyncio.run(publisher.publish_once(db))["kindness"] == "published"
    assert db.table("captured_posts").select("promotion_retry_at").eq(
        "url", first["url"]).execute().data[0]["promotion_retry_at"]
    assert db.table("publication_log").select("source").execute().data == [{"source": "dogdrip.net"}]


def test_balance_uses_only_last_twenty_new_records(db):
    db.table("stories").insert({"category": "critique", "body": "옛 글", "created_at": NOW.isoformat()}).execute()
    db.table("publication_log").insert([
        {"category": "kindness" if i < 12 else "critique", "source": "clien.net",
         "content_hash": str(i), "published_at": (NOW - timedelta(days=i)).isoformat(),
         "day_kst": (NOW - timedelta(days=i)).date().isoformat()}
        for i in range(21)
    ]).execute()
    assert publisher.get_status(db)["recent"] == {"kindness": 12, "critique": 8}


def test_collection_wakes_waiting_publisher_without_a_second_publication(db, monkeypatch, caplog):
    # 수집이 없을 때 '실행 중' 상태여도 오래된 목록을 감지한다.
    db.table("stories").insert({"category": "critique", "body": "이전 공개 기록",
                                "created_at": (NOW - timedelta(days=3)).isoformat()}).execute()
    monkeypatch.setattr(publisher, "get_db", lambda: db)
    monkeypatch.setattr(publisher, "_last_result", None)
    monkeypatch.setattr(publisher, "_last_run_at", None)
    sleep = asyncio.sleep

    async def skip_startup_delay(seconds):
        await sleep(0)

    monkeypatch.setattr(asyncio, "sleep", skip_startup_delay)

    async def exercise():
        ready = asyncio.Event()
        worker = asyncio.create_task(publisher.background_loop(ready))
        try:
            async with asyncio.timeout(8):
                while publisher._last_run_at is None:
                    await sleep(0.01)
                assert publisher._last_result == {"kindness": "no_candidate", "critique": "no_candidate"}
                db.table("captured_posts").insert(capture()).execute()
                ready.set()
                while publisher._last_result["kindness"] != "published":
                    await sleep(0.01)
                ready.set()
                while publisher._last_result["kindness"] != "quota":
                    await sleep(0.01)
                assert publisher.get_status(db)["recent"] == {"kindness": 1, "critique": 0}
        finally:
            worker.cancel()
            with pytest.raises(asyncio.CancelledError):
                await worker

    asyncio.run(exercise())
    assert "48시간" in caplog.text
