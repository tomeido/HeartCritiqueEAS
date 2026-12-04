import asyncio
import hashlib
from datetime import datetime, timedelta, timezone

import pytest

from services import capture_bundles, collector, discovery, drive_store, originality, preservation, promoter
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
])
def test_selection_covers_private_originals(title, body, images, selected):
    assert originality.evaluate(title, body, images).selected is selected


@pytest.fixture
def db(monkeypatch):
    database = LocalClient(":memory:", engine="sqlite")
    monkeypatch.setenv("CAPTURE_BACKEND", "drive")
    monkeypatch.setattr(collector, "get_db", lambda: database)
    monkeypatch.setattr(promoter, "get_db", lambda: database)
    monkeypatch.setattr(collector, "COMMUNITY_FEEDS", [("source", "https://example.org/rss")])
    monkeypatch.setattr(collector, "_source_results", {})
    monkeypatch.setattr(collector, "_selection_day", None)
    monkeypatch.setattr(collector, "_selected_today", None)
    monkeypatch.setattr(collector, "_enqueue_wayback", lambda *_: None)
    monkeypatch.setattr(drive_store, "preflight", lambda: {"ready": True})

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
def test_remote_capture_never_persists_inline_body_and_records_selection(db, monkeypatch, use_recheck):
    url = "https://example.org/review"
    item = {"url": url, "title": "그래픽카드 사용기", "summary": None}
    text = "그래픽카드를 직접 장착했고, 이전 모델과 비교해 한 시간 동안 평균 전력을 측정했습니다."
    async def fetch(*args, **_kwargs):
        return live(url, text, [])
    async def preserve(*_args):
        return {"manifest_path": "versions/test/first/manifest.json", "manifest_sha256": "hash",
                "state": "complete", "body_ref": "versions/test/first/body.txt",
                "media_saved": 0, "article_text_sha256": hashlib.sha256(text.encode()).hexdigest()}
    monkeypatch.setattr(collector, "fetch_observation", fetch)
    monkeypatch.setattr(preservation, "preserve_capture", preserve)
    if use_recheck:
        db.table("captured_posts").insert({"url": url, "title": item["title"], "source": "source"}).execute()
        assert asyncio.run(collector.recheck_captured_batch()) == 1
    else:
        stub_feed(monkeypatch, [item])
        assert asyncio.run(collector.poll_feeds(None))["captured"] == 1
    row = db.table("captured_posts").select("*").execute().data[0]
    assert row["body_text"] is None and row["captured_at"] and row["selected_at"]
    assert row["body_ref"].endswith("body.txt") and row["content_hash"] == hashlib.sha256(text.encode()).hexdigest()
    assert collector.get_status()["selection"]["selected_today"] == 1


def test_drive_outage_keeps_work_queued_without_fetch(db, monkeypatch):
    stub_feed(monkeypatch, [{"url": "https://example.org/1", "title": "개발기"}])
    def unavailable():
        raise drive_store.DriveError("drive_archive_full")
    async def forbidden(*_args, **_kwargs):
        pytest.fail("No new article GET while destination is unavailable")
    monkeypatch.setattr(drive_store, "preflight", unavailable)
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
        pytest.fail("Verified copies should not upload again")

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


def test_remote_body_uses_same_pii_gate_in_both_promotion_paths(db, monkeypatch):
    rows = [
        {"url": f"https://example.org/{n}", "title": "목격담", "source": "source",
         "body_ref": ref, "hard_deleted_at": datetime.now(timezone.utc).isoformat(),
         "volatility_score": 7, "status": "deleted", "http_code": 404}
        for n, ref in [(1, "ref/body.txt"), (2, "ref2/body.txt"), (3, None)]
    ]
    for row in rows:
        db.table("captured_posts").insert(row).execute()
    monkeypatch.setattr(capture_bundles, "load_body", lambda row, db: "연락처 010-1234-5678 로 주세요")
    def no_generation(*_args, **_kwargs):
        pytest.fail("Private identifiers must be checked before generating a public story")
    monkeypatch.setattr(promoter, "generate_from_text", no_generation)
    candidates = promoter.find_promotable(db, 5)
    assert {r["url"] for r in candidates} == {r["url"] for r in rows[:2]}
    assert promoter.promote_one(db, candidates[0]) is None
    assert asyncio.run(promoter.promote_captured_url(rows[1]["url"]))["reason"] == "blocked_pii"
    assert all(r["promotion_status"] == "blocked_pii" for r in db.table("captured_posts")
               .select("promotion_status").not_.is_("body_ref", "null").execute().data)
