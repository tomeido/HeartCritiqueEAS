#!/usr/bin/env python3
"""검증한 과거 사본을 로컬 수집 장부에 추가한다. 앱을 멈춘 상태에서 실행한다."""

import argparse
import asyncio
from collections import Counter
from datetime import datetime
import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services import article_content, local_archive, preservation, recovery, tracker
from services.community_sources import COMMUNITY_SOURCES, is_board_article
from services.db import get_db, is_local_mode


def _read(root, path, db):
    """Re-parse a local recover_post result, without trusting its file names or URLs."""
    ref = str(path.relative_to(root))
    directory = local_archive._directory(root, ref)
    files = local_archive._check_files(directory)
    if files["manifest.json"] > 2_000_000 or sum(files.values()) > 10_000_000:
        raise ValueError("oversized input")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    doc, _ = local_archive._inspect(root, ref, digest)
    if not preservation.verify_capture(ref, digest, root)["valid"]:
        raise ValueError("integrity")
    prov = doc["provenance"]
    provider, original = prov["provider"], prov["original_url"]
    ts = prov["snapshot_timestamp"]
    if (original != doc["source_url"] or doc["final_url"] != original
            or doc["http_code"] != 200 or doc["html"]["truncated"]):
        raise ValueError("source identity")
    if provider == "commoncrawl":
        prefix = "https://data.commoncrawl.org/"
        if not (prov["archive_url"].startswith(prefix)
                and recovery._CC_PATH.fullmatch(prov["archive_url"][len(prefix):])):
            raise ValueError("archive identity")
    elif provider != "wayback" or prov["archive_url"] != f"https://web.archive.org/web/{ts}id_/{original}":
        raise ValueError("archive identity")
    rows = (db.table("captured_posts").select("id,url,source,status,deleted_at,hard_deleted_at")
            .eq("url", original).eq("status", "deleted").limit(1).execute().data)
    if not rows or not is_board_article(rows[0]["source"], original):
        raise ValueError("not an eligible board post")
    row = rows[0]
    cutoffs = [recovery._before(d) for d in (row["hard_deleted_at"], row["deleted_at"]) if d]
    if (not cutoffs or not recovery._valid_record(original, ts, row["url"], min(cutoffs))
            or ts >= min(cutoffs)):
        raise ValueError("snapshot must predate deletion")
    raw = (directory / doc["html"]["path"]).read_bytes()
    text = tracker._decode_body(raw, None, doc["response_headers"].get("content-type", ""))
    article = article_content.extract_article(original, text)
    body = article.get("body_text")
    if (not article["supported"] or article["status"] != "live" or not body
            or hashlib.sha256(body.encode()).hexdigest() != doc["article_text_sha256"]):
        raise ValueError("body not verified")
    return row["id"], {
        "raw_body": raw, "source_url": original, "final_url": original,
        "response_headers": doc["response_headers"], "fetched_at": doc["fetched_at"],
        "http_code": 200, "body_text": body, "media_urls": article["media_urls"],
        "parser_version": article["parser_version"], "provenance": prov,
    }


async def import_recovered(db, directory: Path, *, apply=False):
    if not isinstance(db, local_archive.LocalClient):
        raise ValueError("local DB required")
    root = directory.resolve(strict=True)
    live = preservation.CAPTURE_ROOT.resolve()
    if root.is_relative_to(live) or live.is_relative_to(root):
        raise ValueError("separate staging directory required")
    if apply:
        local_archive.status(db)
    result = Counter()
    seen = set()
    for path in sorted(root.glob("versions/*/*/manifest.json")):
        try:
            post_id, capture = _read(root, path, db)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            result["rejected"] += 1
            continue
        with db._lock:
            exists = db._conn.execute("""
                SELECT 1 FROM local_capture_files WHERE post_id=? AND state!='missing'
                AND kind!='incomplete' AND text_only=0 LIMIT 1
            """, (post_id,)).fetchone()
        if exists or post_id in seen:
            result["skipped"] += 1
            continue
        seen.add(post_id)
        if apply:
            await preservation.preserve_capture(capture, None, fetch_media=False, db=db, post_id=post_id)
        result["imported" if apply else "eligible"] += 1
    return dict(result)


def import_rss(db, *, apply=False):
    """Use only retained RSS bytes verified by both the post and the old bundle index."""
    if not isinstance(db, local_archive.LocalClient):
        raise ValueError("local DB required")
    feeds = {s["url"].replace("https://", scheme): s["domain"] for s in COMMUNITY_SOURCES
             if s["enabled"] and s["kind"] == "rss" for scheme in ("https://", "http://")}
    with db._lock:
        tables = {r[0] for r in db._conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if not {"capture_bundles", "capture_bundle_entries"} <= tables:
            return {"eligible": 0}
        rows = db._conn.execute(f"""
            SELECT p.id, p.source, p.feed, p.url, p.captured_at, p.rss_summary, p.content_hash,
                   p.deleted_at, p.hard_deleted_at
            FROM captured_posts p
            JOIN capture_bundle_entries e ON e.id=p.body_ref AND e.member=e.id
            JOIN capture_bundles b ON b.id=e.bundle_id
            WHERE p.feed IN ({','.join('?' for _ in feeds)}) AND p.body_ref IS NOT NULL
              AND p.captured_at IS NOT NULL AND p.rss_summary IS NOT NULL
              AND p.body_text IS NULL AND p.selection_reason IS NULL
              AND e.sha256=p.content_hash AND b.verified_at IS NOT NULL AND length(b.sha256)=64
              AND NOT EXISTS (SELECT 1 FROM local_capture_files f WHERE f.post_id=p.id
                  AND f.text_only=1 AND f.state!='missing')
            ORDER BY p.captured_at, p.id
        """, tuple(feeds)).fetchall()
    result = Counter()
    key = "imported" if apply else "eligible"
    result[key] = 0
    for row in rows:
        post_id, source, feed, url, captured_at, text, digest, deleted, hard = tuple(row)
        if (feeds.get(feed) != source or not is_board_article(source, url) or not text.strip()
                or hashlib.sha256(text.encode()).hexdigest() != digest):
            continue
        when = datetime.fromisoformat(captured_at)
        if when.tzinfo is None or any(when >= datetime.fromisoformat(ts) for ts in (deleted, hard) if ts):
            continue
        if apply:
            preservation.store_verified_text(db, post_id, url, captured_at, text, digest)
        result[key] += 1
        if hard:
            result["hard_deleted"] += 1
    return dict(result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--directory", type=Path, default=Path("data/recovered"))
    group.add_argument("--from-rss", action="store_true", help="두 지문 모두 일치하는 기존 RSS 본문만 복구")
    parser.add_argument("--apply", action="store_true", help="기본값은 검사만 수행. 실제 가져오기에만 지정")
    args = parser.parse_args()
    if not is_local_mode():
        parser.error("로컬 DB에서만 실행할 수 있습니다")
    report = (import_rss(get_db(), apply=args.apply) if args.from_rss else
              asyncio.run(import_recovered(get_db(), args.directory, apply=args.apply)))
    print(json.dumps(report))
    return 1 if not report or report.get("rejected") else 0


if __name__ == "__main__":
    raise SystemExit(main())
