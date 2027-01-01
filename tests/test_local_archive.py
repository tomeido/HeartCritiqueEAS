"""Full local capture volume, recovery and retirement tests, always offline."""

import asyncio
import hashlib
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from scripts.import_recovered import import_recovered, import_rss
from services import collector, local_archive as store, localdb, preservation as p

ENGINES = ["sqlite"] + (["turso"] if localdb.resolve_engine("turso") == "turso" else [])
DOMAIN = "clien.net"
URL = "https://www.clien.net/service/board/park/"
BODY = "새벽부터 버스를 타고 동네의 조용한 도서관에서 수필을 한 편 읽었습니다."
NOW = datetime.now(UTC)
PAST = (NOW - timedelta(days=20)).isoformat()
EARLIER = (NOW - timedelta(days=30)).isoformat()


@pytest.fixture(params=ENGINES)
def volume(tmp_path, monkeypatch, request):
    db = localdb.LocalClient(str(tmp_path / "test.db"), engine=request.param)
    monkeypatch.setattr(p, "CAPTURE_ROOT", tmp_path / "store")
    monkeypatch.setattr(p, "MIN_FREE_BYTES", 0)
    monkeypatch.setattr(p, "MAX_STORE_BYTES", 1_000_000)
    monkeypatch.setattr(store, "ROTATE", True)
    monkeypatch.setattr(collector, "get_db", lambda: db)
    monkeypatch.setattr(collector, "COLLECTOR_ORIGINALS_ONLY", True)
    monkeypatch.setattr(collector, "WIDE_CAPTURE", True)
    monkeypatch.setattr(collector, "REVISIT_BATCH", 1)
    monkeypatch.setattr(collector, "_blocked_sources", set())
    monkeypatch.setattr(collector, "_storage_status", None)
    monkeypatch.setattr(collector, "_tracking_cols_supported", True)
    monkeypatch.setattr(collector, "_value_col_supported", True)
    monkeypatch.setattr(collector, "_enqueue_wayback", lambda *_: None)
    monkeypatch.setattr(collector, "_sleep_jitter", lambda: asyncio.sleep(0))
    return db


def insert(db, n, **fields):
    return db.table("captured_posts").insert({
        "url": URL + str(n), "title": "어제의 하루", "source": DOMAIN, "status": "live",
        "http_code": 200, **fields,
    }).execute().data[0]


def post(db, n):
    return db.table("captured_posts").select("*").eq("url", URL + str(n)).execute().data[0]


def data(url, body=BODY):
    return {"source_url": url, "final_url": url, "fetched_at": PAST, "http_code": 200,
            "raw_body": f'<div class="post_article">{body}</div>'.encode(),
            "response_headers": {"content-type": "text/html; charset=utf-8"},
            "media_urls": [], "body_text": body}


def original(db, n, *, body=BODY, managed=True):
    row = insert(db, n, rss_summary="private summary")
    saved = asyncio.run(p.preserve_capture(
        data(row["url"], body), None, db=db if managed else None, post_id=row["id"]))
    db.table("captured_posts").update({
        "body_text": body, "content_hash": hashlib.sha256(body.encode()).hexdigest(),
        "capture_manifest_path": saved["manifest_path"],
        "capture_manifest_sha256": saved["manifest_sha256"],
        "capture_state": saved["state"], "captured_at": PAST,
    }).eq("id", row["id"]).execute()
    return p.CAPTURE_ROOT / saved["manifest_path"]


def state(db):
    return [(r[0], r[1]) for r in db._conn.execute(
        "SELECT state,kind FROM local_capture_files ORDER BY stored_at,path").fetchall()]


def test_strict_fifo_survives_restart_and_retains_public_evidence(volume, monkeypatch):
    first = original(volume, 1, managed=False)
    second = original(volume, 2)
    # Working with an old backup or touching files must never change FIFO order.
    os.utime(second, (1000, 1000))
    published = volume.table("stories").insert({
        "category": "kindness", "body": "published summary",
        "origin_captured_url": URL + "1", "from_capture": True,
    }).execute().data[0]
    volume.table("votes").insert({"story_id": published["id"], "user_id": "u"}).execute()
    volume.table("captured_posts").update({
        "promoted_story_id": published["id"], "status": "deleted",
        "http_code": 404, "hard_deleted_at": NOW.isoformat(),
    }).eq("url", URL + "1").execute()
    volume.table("discovery_queue").insert({
        "url": URL + "1", "source": DOMAIN, "feed": "feed", "summary": "private", "status": "captured",
    }).execute()
    before = store.status(volume)
    assert before["deleted_copies"] == 1 and before["copies"] == 2
    monkeypatch.setattr(p, "MAX_STORE_BYTES", before["used_bytes"] + 100)
    third = original(volume, 3)
    assert not first.parent.exists() and second.exists() and third.exists()
    assert p._store_bytes(p.CAPTURE_ROOT) <= p.MAX_STORE_BYTES
    old = post(volume, 1)
    assert all(old[k] is None for k in ("body_text", "rss_summary", "capture_manifest_path",
                                      "capture_manifest_sha256", "capture_state"))
    assert old["captured_at"] and old["content_hash"] and old["hard_deleted_at"] and old["selection_reason"]
    assert old["promoted_story_id"] == published["id"]
    assert volume.table("discovery_queue").select("summary").execute().data[0]["summary"] is None
    assert volume.table("stories").select("body").execute().data[0]["body"] == "published summary"
    assert len(volume.table("votes").select("*").execute().data) == 1
    assert collector._existing_urls(volume, [old["url"]]) == {old["url"]}
    volume._capture_usage = None
    stats = store.status(volume)
    assert stats["retired"] == 1 and stats["copies"] == 2 and stats["deleted_copies"] == 0
    assert stats["used_bytes"] == p._store_bytes(p.CAPTURE_ROOT)
    assert DOMAIN not in json.dumps(stats) and "manifest" not in json.dumps(stats)


def test_new_file_needs_multiple_versions_and_full_check_continues(volume, monkeypatch):
    a, b, c = (original(volume, i) for i in range(3))
    used = p._store_bytes(p.CAPTURE_ROOT)
    monkeypatch.setattr(p, "MAX_STORE_BYTES", used)
    assert asyncio.run(collector._storage_available(volume))
    d = original(volume, 4, body=BODY * 3)
    assert not a.exists() and not b.exists() and c.exists() and d.exists()
    assert store.status(volume)["retired"] == 2
    assert p._store_bytes(p.CAPTURE_ROOT) <= used


def test_oversize_unsupported_and_unrelated_files_do_not_cause_data_loss(volume, monkeypatch):
    first = original(volume, 1)
    monkeypatch.setattr(p, "MAX_STORE_BYTES", 500)
    with pytest.raises(p.CaptureStorageFull):
        original(volume, 2)
    assert first.exists() and post(volume, 1)["body_text"] == BODY
    extra = p.CAPTURE_ROOT / "personal"
    extra.write_bytes(b"x" * 10000)
    volume._capture_usage = None
    monkeypatch.setattr(p, "MAX_STORE_BYTES", 8000)
    with pytest.raises(p.CaptureStorageFull, match="insufficient"):
        original(volume, 3)
    assert first.exists() and extra.exists()
    monkeypatch.setattr(store, "ROTATE", False)
    assert not store.status(volume)["available"]
    with pytest.raises(p.CaptureStorageFull):
        original(volume, 4)
    assert state(volume) == [("active", "original")]


def test_directory_with_foreign_file_or_symlink_never_removed(volume, monkeypatch, tmp_path):
    first = original(volume, 1)
    other = tmp_path / "private"
    other.write_text("never remove")
    linked = first.parent / "copy"
    linked.symlink_to(other)
    monkeypatch.setattr(p, "MAX_STORE_BYTES", p._store_bytes(p.CAPTURE_ROOT) + 128)
    with pytest.raises(ValueError, match="unmanaged"):
        original(volume, 2)
    assert first.exists() and other.exists() and post(volume, 1)["body_text"]
    linked.unlink()
    linked.write_text("unknown")
    volume._capture_usage = None
    with pytest.raises(p.CaptureStorageFull):
        original(volume, 3)
    assert store.status(volume)["missing"] == 1
    assert first.exists() and linked.exists()


def test_staging_failure_does_not_apply_retirement(volume, monkeypatch):
    first = original(volume, 1)
    monkeypatch.setattr(p, "MAX_STORE_BYTES", p._store_bytes(p.CAPTURE_ROOT) + 100)
    def fail(*args):
        raise OSError("disk failure")
    monkeypatch.setattr(p, "_write_file", fail)
    with pytest.raises(OSError, match="disk failure"):
        original(volume, 2)
    assert first.exists() and post(volume, 1)["body_text"] == BODY
    assert store.status(volume)["retired"] == 0


def test_recovery_finishes_interrupted_unlink_once(volume, monkeypatch):
    first = original(volume, 1)
    monkeypatch.setattr(p, "MAX_STORE_BYTES", p._store_bytes(p.CAPTURE_ROOT) + 100)
    real = Path.unlink
    def fail(path, *a, **kw):
        if path.name == "index.html" and path.parent.name.startswith(".retiring"):
            raise OSError("interrupted")
        real(path, *a, **kw)
    with monkeypatch.context() as m:
        m.setattr(Path, "unlink", fail)
        original(volume, 2)
    assert state(volume)[0][0] == "retiring"
    assert post(volume, 1)["body_text"] is None
    assert post(volume, 2)["body_text"] == BODY
    assert not first.parent.exists()
    assert store.status(volume)["retired"] == 1
    assert store.status(volume)["retired"] == 1
    assert not list(p.CAPTURE_ROOT.rglob(".retiring-*"))
    assert len(list(p.CAPTURE_ROOT.rglob("manifest.json"))) == 1


def test_no_full_walk_per_write_and_cold_scan_checks_actual_disk(volume, monkeypatch):
    calls = []
    real = p._store_bytes
    def watch(*a, **kw):
        calls.append(1)
        return real(*a, **kw)
    monkeypatch.setattr(p, "_store_bytes", watch)
    for n in range(7):
        original(volume, n)
    assert store.status(volume)["copies"] == 7
    assert len(calls) == 1
    missing = post(volume, 1)
    (p.CAPTURE_ROOT / missing["capture_manifest_path"]).unlink()
    volume._capture_usage = None
    stats = store.status(volume)
    assert len(calls) == 2 and stats["copies"] == 6 and stats["missing"] == 1


def test_disk_reserve_rotates_only_small_deficit(volume, monkeypatch):
    from types import SimpleNamespace
    first = original(volume, 1)
    second = original(volume, 2)
    monkeypatch.setattr(p, "MIN_FREE_BYTES", 100 * 1024**2)
    monkeypatch.setattr(p.shutil, "disk_usage", lambda _: SimpleNamespace(free=p.MIN_FREE_BYTES + 128))
    original(volume, 3)
    assert not first.exists() and second.exists()
    monkeypatch.setattr(p.shutil, "disk_usage", lambda _: SimpleNamespace(free=100_000))
    with pytest.raises(p.CaptureStorageFull):
        original(volume, 4)
    assert second.exists() and not store.status(volume)["available"]


def test_no_image_bytes_never_count_as_recovery_or_displace_a_post(volume, monkeypatch):
    old = insert(volume, 1, body_ref="old/1", captured_at=EARLIER)
    media = ["https://www.clien.net/test.png"]
    empty = {**data(old["url"], ""), "media_urls": media, "provenance": {"provider": "revisit"}}
    asyncio.run(p.preserve_capture(empty, None, fetch_media=False, db=volume, post_id=old["id"]))
    assert state(volume) == [("active", "incomplete")]
    assert store.status(volume)["revisited"] == store.status(volume)["copies"] == 0
    assert store.revisit_ids(volume, [DOMAIN], NOW.isoformat(), 1) == [old["id"]]
    good = original(volume, 2)
    monkeypatch.setattr(p, "MAX_STORE_BYTES", store.status(volume)["used_bytes"])

    async def fetch(url, *args, **kwargs):
        return {**observation(url, ""), "media_urls": media,
                "capture": {**data(url, ""), "media_urls": media}}

    monkeypatch.setattr(collector, "fetch_observation", fetch)
    monkeypatch.setattr(p, "MAX_MEDIA", 0)
    assert asyncio.run(collector._capture(volume, DOMAIN, "feed",
                                         {"url": URL + "3", "title": "사진"}, None)) is False
    assert post(volume, 3)["reason"] == "image-only article media unavailable"
    assert good.exists() and store.status(volume)["retired"] == 0


def observation(url, text):
    return {"net": "ok", "http_code": 200, "final_url": url, "article_status": "live",
            "article_hash": hashlib.sha256(text.encode()).hexdigest(), "text": text, "text_hash": "page",
            "text_len": len(text), "media_urls": [], "capture": data(url, text)}


def test_broader_board_posts_skip_ads_and_unrecognized_urls(volume, monkeypatch):
    texts = {"1": BODY, "2": "짧은 인사", "3": BODY + " 상품을 판매합니다", "4": BODY, "5": BODY + "펌글"}
    async def fetch(url, *_args, **kw):
        return observation(url, texts[url[-1]])
    monkeypatch.setattr(collector, "fetch_observation", fetch)
    for n in ("1", "2", "3", "4", "5"):
        url = URL + n if n != "4" else "https://somewhere.invalid/4"
        title = "[펌] 다른 글" if n == "5" else "하루"
        saved = asyncio.run(collector._capture(volume, DOMAIN, "feed", {"url": url, "title": title}, None))
        assert saved is (True if n == "1" else None)
    assert store.status(volume)["copies"] == 1


def test_legacy_revisit_keeps_prior_evidence_and_uses_only_public_board(volume, monkeypatch):
    old = insert(volume, 1, body_ref="legacy/body", captured_at=EARLIER,
                 capture_manifest_path="versions/remote", content_hash="earlier")
    insert(volume, 2, body_ref="legacy/next", captured_at=EARLIER, next_check_at=(NOW + timedelta(days=2)).isoformat())
    insert(volume, 3, body_ref="legacy/gone", captured_at=EARLIER, status="deleted",
           http_code=410, hard_deleted_at=PAST)
    async def fetch(url, client, capture_text=False, capture_artifacts=False):
        assert capture_text and capture_artifacts and url == old["url"]
        return observation(url, BODY)
    monkeypatch.setattr(collector, "fetch_observation", fetch)
    assert store.status(volume)["copies"] == 0
    assert asyncio.run(collector.recheck_captured_batch(6)) == 1
    row = post(volume, 1)
    for key in ("body_text", "body_ref", "captured_at", "content_hash", "capture_manifest_path"):
        assert row[key] == old[key]
    assert store.status(volume)["revisited"] == 1
    assert not store.revisit_ids(volume, [DOMAIN], (NOW + timedelta(days=1)).isoformat(), 5)
    assert not volume.table("stories").select("id").execute().data
    doc = json.loads(next(p.CAPTURE_ROOT.rglob("manifest.json")).read_bytes())
    assert doc["provenance"]["provider"] == "revisit"


def test_verified_historical_import_is_private_and_does_not_claim_hard_status(volume, tmp_path):
    root = tmp_path / "offline"
    for i in range(1, 4):
        stamp = "20250910140000" if i != 2 else "20300211000000"
        row = insert(volume, i, body_ref="remote", status="deleted", deleted_at=PAST)
        url = row["url"]
        payload = {**data(url), "provenance": {"provider": "wayback", "original_url": url,
            "snapshot_timestamp": stamp, "archive_url": f"https://web.archive.org/web/{stamp}id_/{url}"}}
        info = asyncio.run(p.preserve_capture(payload, None, root=root, fetch_media=False))
        if i == 3:
            ((root / info["manifest_path"]).parent / "index.html").write_bytes(b"corrupt")
    assert asyncio.run(import_recovered(volume, root)) == {"eligible": 1, "rejected": 2}
    assert store.status(volume)["copies"] == 0
    assert asyncio.run(import_recovered(volume, root, apply=True)) == {"imported": 1, "rejected": 2}
    assert asyncio.run(import_recovered(volume, root, apply=True)) == {"skipped": 1, "rejected": 2}
    stats = store.status(volume)
    assert stats["recovered"] == stats["deletion_notices"] == 1 and stats["deleted_copies"] == 0
    assert not post(volume, 1)["body_text"] and not post(volume, 1)["hard_deleted_at"]
    assert not volume.table("stories").select("*").execute().data


def test_legacy_rss_needs_exact_article_and_two_verified_hashes(volume, monkeypatch):
    assert import_rss(volume) == {"eligible": 0}
    volume._conn.executescript("""
        CREATE TABLE capture_bundles(id TEXT PRIMARY KEY, sha256 TEXT, verified_at TEXT);
        CREATE TABLE capture_bundle_entries(id TEXT PRIMARY KEY, member TEXT, sha256 TEXT, bundle_id TEXT);
    """)
    feed = "https://www.ppomppu.co.kr/rss.php?id=freeboard"
    url = "https://www.ppomppu.co.kr/zboard/view.php?id=freeboard&no="
    body = BODY + "<script>unsafe</script>"
    digest = hashlib.sha256(body.encode()).hexdigest()
    for n in range(7):
        ref = f"old/{n}"
        volume._conn.execute("INSERT INTO capture_bundles VALUES (?,?,?)",
                             (ref, "b" * 64, None if n == 6 else PAST))
        volume._conn.execute("INSERT INTO capture_bundle_entries VALUES (?,?,?,?)",
                             (ref, ref, "a" * 64 if n == 2 else digest, ref))
        volume._conn.commit()
        volume.table("captured_posts").insert({
            "source": "ppomppu.co.kr", "feed": feed,
            "url": (url.replace("freeboard", "ppomppu") if n == 3 else url) + str(n),
            "body_ref": ref, "rss_summary": body[:-1] if n == 1 else body,
            "content_hash": "c" * 64 if n == 5 else digest, "captured_at": PAST if n == 4 else EARLIER,
            "capture_manifest_path": ref + "/manifest.json", "status": "deleted",
            "http_code": 410, "hard_deleted_at": PAST,
        }).execute()
    assert import_rss(volume) == {"eligible": 1, "hard_deleted": 1}
    assert not p.CAPTURE_ROOT.exists()
    assert import_rss(volume, apply=True) == {"imported": 1, "hard_deleted": 1}
    assert import_rss(volume, apply=True) == {"imported": 0}
    stats = store.status(volume)
    assert stats["deleted_text_only"] == stats["text_only"] == stats["copies"] == stats["deleted_copies"] == 1
    assert stats["recovered"] == 0
    path = next(p.CAPTURE_ROOT.rglob("manifest.json"))
    doc = json.loads(path.read_bytes())
    assert doc["state"] == "partial" and "html" not in doc and doc["scope"] == p.TEXT_SCOPE
    assert doc["article_text_sha256"] == digest and doc["fetched_at"] == EARLIER
    assert (path.parent / doc["text"]["path"]).read_bytes() == body.encode()
    assert "<script>" not in (path.parent / "index.html").read_text()
    assert p.verify_capture(str(path.relative_to(p.CAPTURE_ROOT)))["valid"]
    before = volume.table("captured_posts").select("*").eq("url", url + "0").execute().data[0]
    assert before["body_text"] is None and before["rss_summary"] == body
    assert not volume.table("stories").select("*").execute().data
    volume._capture_usage = None
    assert store.status(volume)["text_only"] == 1
    monkeypatch.setattr(p, "MAX_STORE_BYTES", max(stats["used_bytes"], 2500) + 500)
    original(volume, 9)
    assert not path.parent.exists()
    after = volume.table("captured_posts").select("*").eq("url", url + "0").execute().data[0]
    assert after == {**before, "rss_summary": None}
    assert import_rss(volume) == {"eligible": 0} and store.status(volume)["text_only"] == 0
