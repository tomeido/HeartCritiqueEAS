import asyncio
import hashlib
from datetime import datetime, timedelta, timezone

import pytest

from services import collector, discovery, originality, preservation
from services.localdb import LocalClient


@pytest.mark.parametrize("title,body,images,selected", [
    ("보드게임을 PC로 옮긴 개발기", "첫 구현에서는 규칙이 어려워서 플레이 순서를 설명하는 튜토리얼을 추가했습니다.", 0, True),
    ("직접 다녀온 여행기", "일정별 사진", 4, True),
    ("주말에 직접 그린 스케치", "", 1, True),
    ("그래픽카드 비교 사용기", "집에서 그래픽카드를 장착했습니다. 기존 팬과 비교해 테스트해 보니 소음이 줄었습니다.", 0, True),
    ("[펌] 직접 다녀온 여행기", "인기글을 가져왔습니다", 3, False),
    ("노트북 팝니다", "문의는 카톡", 2, False),
    ("오늘 점심", "맛있어요", 1, False),
    ("긴 글", "별다른 의견은 없습니다. " * 100, 0, False),
    ("버스에서 있었던 일", "제가 잃어버린 지갑을 찾아주신 버스 기사님께 인사를 전합니다.", 0, True),
    ("감사합니다", "오늘 아침 계단에서 저희 어머니를 옆자리 학생이 도와줬습니다.", 0, True),
    ("마지막 헌혈", "올해도 헌혈 횟수를 하나씩 늘리다가 올해 마지막 헌혈을 하고 왔네요.", 0, True),
    ("기부 인증", "걸을 때마다 모은 포인트를 처음 기부한 곳이 이웃의 작은 도서관입니다.", 0, True),
    ("선물 감사합니다", "책을 나눔해 주신 분께 감사드립니다. 저희 가족이 함께 읽고 있어요.", 0, True),
    ("지갑을 찾아주신 분", "도움에 감사드려요.", 0, False),
    ("[펌] 고마운 이웃", "제가 잃어버린 지갑을 찾아주신 버스 기사님께 인사를 전합니다.", 0, False),
    ("가방 팝니다", "제가 잃어버린 지갑을 찾아주신 버스 기사님께 인사를 전합니다.", 0, False),
    ("고마운 이웃", "제가 잃어버린 지갑을 찾아주신 버스 기사님께 인사를 전합니다. 연합뉴스", 0, False),
])
def test_selection_covers_private_originals(title, body, images, selected):
    assert originality.evaluate(title, body, images).selected is selected


@pytest.fixture
def db(monkeypatch, tmp_path):
    database = LocalClient(":memory:", engine="sqlite")
    monkeypatch.setattr(collector, "COLLECTOR_ORIGINALS_ONLY", True)
    monkeypatch.setattr(collector, "get_db", lambda: database)
    monkeypatch.setattr(collector, "COMMUNITY_FEEDS", [("source", "https://example.org/rss")])
    monkeypatch.setattr(collector, "_source_results", {})
    monkeypatch.setattr(collector, "_selection_day", None)
    monkeypatch.setattr(collector, "_selected_today", None)
    monkeypatch.setattr(collector, "_enqueue_wayback", lambda *_: None)
    monkeypatch.setattr(preservation, "CAPTURE_ROOT", tmp_path / "captures")

    async def no_sleep():
        pass
    monkeypatch.setattr(collector, "_sleep_jitter", no_sleep)
    return database


def stub_feed(monkeypatch, items):
    async def listing(*_args):
        return b"feed", 200
    monkeypatch.setattr(collector, "_fetch_feed", listing)
    monkeypatch.setattr(collector, "_parse_source", lambda *_: items)


def live(url, body, media):
    return {"net": "ok", "http_code": 200, "final_url": url, "text": body, "media_urls": media,
            "text_len": 600, "text_hash": "page", "article_hash": "article",
            "bot_challenge": False, "del_match": False, "blk_match": False,
            "capture": {"source_url": url, "body_text": body, "media_urls": media}}


def test_metadata_only_review_released_without_media_retry_or_host_cooldown(db, monkeypatch):
    items = [{"url": f"https://example.org/{n}", "title": "오늘 점심", "summary": "짧은 요약"}
             for n in (1, 2)]
    stub_feed(monkeypatch, items)
    calls = []
    async def fetch(url, *_args, **_kwargs):
        calls.append(url)
        return live(url, "그냥 맛있어요", ["https://example.org/photo.jpg"])
    async def forbidden(*_args, **_kwargs):
        pytest.fail("Unselected media and HTML must never leave the selection stage")
    monkeypatch.setattr(collector, "fetch_observation", fetch)
    monkeypatch.setattr(preservation, "preserve_capture", forbidden)
    result = asyncio.run(collector.poll_feeds(None))
    assert result["reviewed_only"] == 2 and result["captured"] == 0 and result["queue_pending"] == 0
    rows = db.table("captured_posts").select("*").execute().data
    assert all(row["selection_reason"] and not row["captured_at"] and row["rss_summary"] is None for row in rows)
    assert collector.get_status()["selection"]["selected_today"] == 0
    assert asyncio.run(collector.poll_feeds(None))["discovered"] == 0
    assert asyncio.run(collector.recheck_captured_batch()) == 0
    assert len(calls) == 2


@pytest.mark.parametrize("use_recheck", [True, False])
def test_selected_article_is_saved_and_verified_locally(db, monkeypatch, use_recheck):
    url = "https://example.org/review"
    item = {"url": url, "title": "그래픽카드 사용기", "summary": None}
    text = "그래픽카드를 직접 장착했고, 이전 모델과 비교해 한 시간 동안 평균 전력을 측정했습니다."
    async def fetch(*args, **_kwargs):
        obs = live(url, text, [])
        obs["article_hash"] = hashlib.sha256(text.encode()).hexdigest()
        obs["capture"].update(raw_body=f"<article>{text}</article>".encode(), final_url=url,
                              http_code=200, fetched_at=datetime.now(timezone.utc).isoformat())
        return obs
    monkeypatch.setattr(collector, "fetch_observation", fetch)
    if use_recheck:
        db.table("captured_posts").insert({"url": url, "title": item["title"], "source": "source"}).execute()
        assert asyncio.run(collector.recheck_captured_batch()) == 1
    else:
        stub_feed(monkeypatch, [item])
        assert asyncio.run(collector.poll_feeds(None))["captured"] == 1
    row = db.table("captured_posts").select("*").execute().data[0]
    assert row["body_text"] == text and row["captured_at"] and row["selected_at"]
    assert row["body_ref"] is None and row["content_hash"] == hashlib.sha256(text.encode()).hexdigest()
    report = preservation.verify_capture(row["capture_manifest_path"], row["capture_manifest_sha256"])
    assert report["valid"]
    assert not db.table("stories").select("*").execute().data
    assert collector.get_status()["selection"]["selected_today"] == 1


def test_full_disk_keeps_work_queued_without_fetch(db, monkeypatch):
    stub_feed(monkeypatch, [{"url": "https://example.org/1", "title": "개발기"}])
    monkeypatch.setattr(preservation, "MAX_STORE_BYTES", 0)
    async def forbidden(*_args, **_kwargs):
        pytest.fail("No new article GET while destination is unavailable")
    monkeypatch.setattr(collector, "fetch_observation", forbidden)
    poll = asyncio.run(collector.poll_feeds(None))
    assert poll["storage_available"] is False and poll["queue_pending"] == 1
    assert db.table("discovery_queue").select("attempts").execute().data == [{"attempts": 0}]


def test_verbatim_text_copy_uses_existing_evidence(db, monkeypatch):
    body = ("직접 만들어 본 구성품을 장착하고 기존 구성과 비교해 전력을 측정했습니다. " * 4)
    checksum = hashlib.sha256(body.encode()).hexdigest()
    db.table("captured_posts").insert({"url": "https://original.example/post", "source": "original",
        "capture_state": "complete", "captured_at": datetime.now(timezone.utc).isoformat(),
        "content_hash": checksum}).execute()
    url = "https://example.org/copy"
    stub_feed(monkeypatch, [{"url": url, "title": "그래픽카드 비교 사용기"}])

    async def fetch(*_args, **_kwargs):
        return {**live(url, body, []), "article_hash": checksum}

    async def forbidden(*_args, **_kwargs):
        pytest.fail("Verified copies should not be saved again")

    monkeypatch.setattr(collector, "fetch_observation", fetch)
    monkeypatch.setattr(preservation, "preserve_capture", forbidden)
    result = asyncio.run(collector.poll_feeds(None))
    assert result["reviewed_only"] == 1
    assert db.table("captured_posts").select("selection_reason").eq("url", url).execute().data == [
        {"selection_reason": "이미 보존된 동일 본문"}]


def test_title_only_and_old_candidates_compete_with_recent_high_priority(db):
    now = datetime.now(timezone.utc)
    for idx in range(6):
        seen = now - timedelta(days=4 if idx == 0 else 0, minutes=idx + 1)
        db.table("discovery_queue").insert({"url": str(idx), "source": "src", "feed": "feed",
            "summary": None if idx == 5 else "summary", "priority": 30 - idx if idx in (1, 2, 3) else 0,
            "first_seen": seen.isoformat(), "next_attempt_at": seen.isoformat()}).execute()
    rows = discovery.ready(db, ["src"], 5, now, rank_originals=True)[0][1]
    assert {row["url"] for row in rows} == {"0", "1", "2", "3", "5"}


def test_priority_rewards_concrete_help_only_and_does_not_select_title_alone(db, monkeypatch):
    stub_feed(monkeypatch, [
        {"url": "lead", "title": "어제 잃어버린 지갑을 찾아주신 분을 찾습니다"},
        {"url": "other", "title": "직접 다녀온 여행기"},
        {"url": "ambiguous", "title": "선행 학습 결과 비교"},
        {"url": "repost", "title": "[펌] 지갑을 찾아준 이웃"},
        {"url": "ad", "title": "지갑을 찾아준 이웃의 가방 팝니다"},
    ])
    monkeypatch.setattr(collector, "COLLECTOR_MAX_CAPTURE_PER_CYCLE", 0)
    result = asyncio.run(collector.poll_feeds(None))
    rows = db.table("discovery_queue").select("url,priority").execute().data
    priorities = {row["url"]: row["priority"] for row in rows}
    assert result["skipped_ads"] == 1 and "ad" not in priorities
    assert priorities["lead"] > priorities["other"] > priorities["ambiguous"] > priorities["repost"]
    assert not originality.evaluate("어제 잃어버린 지갑을 찾아주신 분", None).selected


def test_existing_low_priority_lead_gets_ranked_turn_without_losing_old_and_title_only_turns(db):
    now = datetime.now(timezone.utc)
    for i in range(9):
        seen = now - timedelta(days={0: 30, 8: 11}.get(i, 0), minutes=i + 1)
        db.table("discovery_queue").insert({
            "url": str(i), "source": "src", "feed": "feed",
            "title": "지갑을 찾아준 이웃" if i == 8 else "사용기",
            "summary": None if i == 1 else "summary", "priority": 0 if i == 8 else 4,
            "first_seen": seen.isoformat(), "next_attempt_at": seen.isoformat(),
        }).execute()
    assert discovery.prioritize_queued_leads(db, ["src"], now) == 1
    rows = discovery.ready(db, ["src"], 5, now, rank_originals=True)[0][1]
    assert {"0", "1", "8"} <= {row["url"] for row in rows}
    assert len({row["id"] for row in rows}) == 5


def test_reprioritization_runs_once_outside_event_loop_and_never_blocks_collection(db, monkeypatch):
    import threading

    main = threading.get_ident()
    calls = []

    def fail(db, sources):
        calls.append(("boost", threading.get_ident() != main))
        raise RuntimeError("no connection")

    async def poll(client):
        calls.append(("poll", True))
        if len(calls) >= 3:
            raise asyncio.CancelledError()
        return {"captured": 0, "storage_available": True}

    async def no_sleep(seconds):
        pass

    monkeypatch.setattr(collector, "COLLECTOR_ENABLED", True)
    monkeypatch.setattr(collector, "_last_result", None)
    monkeypatch.setattr(collector, "_last_poll_at", None)
    monkeypatch.setattr(collector, "_next_poll_at", None)
    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    monkeypatch.setattr(discovery, "prioritize_queued_leads", fail)
    monkeypatch.setattr(collector, "poll_feeds", poll)
    asyncio.run(collector.background_loop())
    assert calls == [("boost", True), ("poll", True), ("poll", True)]


def test_overflow_during_write_releases_claim_and_keeps_queue(db, monkeypatch):
    url = "https://example.org/review"
    stub_feed(monkeypatch, [{"url": url, "title": "그래픽카드 사용기"}])
    monkeypatch.setattr(preservation, "MAX_STORE_BYTES", 1)

    async def fetch(*args, **kwargs):
        text = "그래픽카드를 직접 장착했고, 이전 모델과 비교해 한 시간 동안 평균 전력을 측정했습니다."
        obs = live(url, text, [])
        obs["capture"].update(raw_body=text.encode(), final_url=url, http_code=200,
                              fetched_at=datetime.now(timezone.utc).isoformat())
        return obs

    monkeypatch.setattr(collector, "fetch_observation", fetch)
    poll = asyncio.run(collector.poll_feeds(None))
    assert not poll["storage_available"] and poll["queue_pending"] == 1
    row = db.table("captured_posts").select("*").execute().data[0]
    assert not row["captured_at"] and not row["body_text"]
    assert not list(preservation.CAPTURE_ROOT.rglob("manifest.json"))


@pytest.mark.parametrize("storage_available", [True, False])
def test_recheck_preserves_legacy_reference_without_refetching_an_original(db, monkeypatch, storage_available):
    url = "https://example.org/old"
    original = {"body_ref": "legacy/article/body.txt", "content_hash": "first-hash",
                "capture_manifest_path": "versions/old/manifest.json"}
    db.table("captured_posts").insert({
        "source": "source", "url": url, "status": "live", **original,
    }).execute()

    async def deleted(url, client, capture_text=False, capture_artifacts=False):
        assert not capture_text and not capture_artifacts
        return {"net": "http", "http_code": 404, "final_url": url}

    monkeypatch.setattr(collector, "fetch_observation", deleted)
    assert collector._existing_urls(db, [url]) == {url}
    assert asyncio.run(collector._capture(db, "source", "feed", {"url": url}, None))
    assert asyncio.run(collector.recheck_captured_batch(storage_available=storage_available)) == 1
    row = db.table("captured_posts").select("*").execute().data[0]
    assert row["status"] == "deleted" and row["hard_deleted_at"]
    assert row["body_text"] is None and all(row[key] == value for key, value in original.items())
    assert not db.table("stories").select("*").execute().data
    assert not list(preservation.CAPTURE_ROOT.rglob("manifest.json"))
