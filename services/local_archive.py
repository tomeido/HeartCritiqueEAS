"""Physical inventory and FIFO retention for the single local DB / capture volume.

Only the collector passes a LocalClient and owns this inventory. Arbitrary CLI
directories and legacy remote paths can never become deletion candidates. Lock
order is always the volume's .write.lock, then the DB lock. No network I/O here.
"""

from contextlib import contextmanager
from datetime import UTC, datetime
import hashlib
import json
import logging
import os
import re
import shutil
import stat
import time

from services.localdb import LocalClient

logger = logging.getLogger(__name__)
ROTATE = os.environ.get("CAPTURE_ROTATE_OLDEST", "false").lower() == "true"
_RESCAN_SEC = 1800
_VERSION = re.compile(r"versions/([a-f0-9]{64})/(\d{8}T\d{12}Z-[a-f0-9]{12})/manifest\.json")
_OBJECT = re.compile(r"manifest\.json|index\.html|html-[a-f0-9]{64}\.bin|article-[a-f0-9]{64}\.txt"
                     r"|image-[a-f0-9]{64}\.(?:jpg|png|gif|webp)")
_EXPIRED = "저장 한도에 따라 오래된 로컬 사본 정리"
_EXTRA = ("revisit", "wayback", "commoncrawl")


@contextmanager
def _transaction(db):
    with db._lock:
        conn = db._conn
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise


def _directory(root, path):
    match = _VERSION.fullmatch(path)
    if not match:
        raise ValueError("invalid local version path")
    parent = root / "versions" / match[1]
    version = parent / match[2]
    if any(p.is_symlink() for p in (root, root / "versions", parent, version)):
        raise ValueError("unsafe local version directory")
    return version


def _check_files(directory, *, partial=False):
    files = {}
    for entry in directory.iterdir():
        info = entry.lstat()
        if not _OBJECT.fullmatch(entry.name) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("unmanaged object in local version")
        files[entry.name] = info.st_size
    if not partial and "manifest.json" not in files:
        raise ValueError("missing local manifest")
    return files


def _inspect(root, path, digest):
    """Recognize only our exact layout. Unknown files count against the budget."""
    from services.preservation import object_records

    directory = _directory(root, path)
    files = _check_files(directory)
    encoded = (directory / "manifest.json").read_bytes()
    if hashlib.sha256(encoded).hexdigest() != digest:
        raise ValueError("local manifest checksum mismatch")
    doc = json.loads(encoded)
    url_hash = hashlib.sha256(doc["source_url"].encode()).hexdigest()
    if (doc["schema_version"] != 1 or directory.parent.name != url_hash
            or doc["state"] not in ("complete", "partial")):
        raise ValueError("invalid local manifest")
    records = object_records(doc)
    if ({r["path"]: r["bytes"] for r in records}
            != {key: value for key, value in files.items() if key != "manifest.json"}):
        raise ValueError("local object list mismatch")
    return doc, sum(files.values())


def _kind(doc):
    if (doc["article_text_sha256"] == hashlib.sha256(b"").hexdigest()
            and not any(m["state"] == "saved" for m in doc["media"])):
        return "incomplete"
    source = doc.get("provenance", {}).get("provider")
    return source if source in _EXTRA else "original"


def _register(conn, path, post_id, digest, size, doc):
    from services.preservation import TEXT_SCOPE

    stamp = datetime.fromisoformat(doc["preserved_at"])
    if stamp.tzinfo is None:
        raise ValueError("missing local preservation time zone")
    conn.execute("""
        INSERT INTO local_capture_files(path, post_id, sha256, size_bytes, stored_at, kind, text_only)
        VALUES (?,?,?,?,?,?,?)
    """, (path, post_id, digest, size, stamp.astimezone(UTC).isoformat(timespec="microseconds"),
          _kind(doc), int(doc.get("scope") == TEXT_SCOPE)))


def _remove(root, path, digest):
    """After a durable DB retirement, detach the whole version before unlinking."""
    from services.preservation import _fsync_directory

    version = _directory(root, path)
    detached = version.with_name(".retiring-" + version.name)
    if detached.is_symlink():
        raise ValueError("unsafe retirement directory")
    if version.exists():
        if detached.exists():
            raise ValueError("ambiguous retirement")
        _inspect(root, path, digest)
        os.rename(version, detached)
        _fsync_directory(detached.parent)
    if detached.exists():
        # A crash may leave just a subset of these files.
        for name in _check_files(detached, partial=True):
            (detached / name).unlink()
        detached.rmdir()
        _fsync_directory(detached.parent)
    try:
        version.parent.rmdir()
    except OSError:
        return  # Other versions of the same URL are still present.
    _fsync_directory(version.parent.parent)


def _finish_retirements(db, root):
    with db._lock:
        pending = db._conn.execute("""
            SELECT path, sha256 FROM local_capture_files WHERE state='retiring'
        """).fetchall()
    for row in pending:
        _remove(root, row[0], row[1])
        with _transaction(db) as conn:
            conn.execute("UPDATE local_capture_files SET state='retired' WHERE path=? AND state='retiring'",
                         (row[0],))


def _reconcile(db, root, paths):
    """Import pre-upgrade files by matching the DB checksum, never by body_ref alone."""
    with db._lock:
        expected = {r[0]: (r[1], r[2]) for r in db._conn.execute(
            "SELECT path, sha256, state FROM local_capture_files WHERE state IN ('active','missing')"
        ).fetchall()}
    present = set()
    to_add = []
    for path in paths:
        if not _VERSION.fullmatch(path):
            continue
        info = expected.get(path)
        if info is None:
            with db._lock:
                row = db._conn.execute("""
                    SELECT id, capture_manifest_sha256 FROM captured_posts
                    WHERE capture_manifest_path=? AND capture_manifest_path IS NOT NULL LIMIT 1
                """, (path,)).fetchone()
            if not row or not row[1]:
                continue
            digest = row[1]
        else:
            digest = info[0]
        try:
            doc, size = _inspect(root, path, digest)
        except (ValueError, OSError, KeyError, TypeError, AttributeError):
            continue
        present.add(path)
        if info is None:
            to_add.append((path, row[0], digest, size, doc))
    changes = []
    for path, (_, state) in expected.items():
        actual = "active" if path in present else "missing"
        if state != actual:
            changes.append((actual, path))
    # Bound lock hold time, especially on the first boot with existing captures.
    for start in range(0, len(to_add), 100):
        with _transaction(db) as conn:
            for entry in to_add[start:start + 100]:
                _register(conn, *entry)
    if changes:
        with _transaction(db) as conn:
            for state, path in changes:
                conn.execute("UPDATE local_capture_files SET state=? WHERE path=?", (state, path))


def _usage(db, root, lock):
    """Read the volume once per process/half hour and after an interrupted write.

    Other writers invalidate the cache via the shared lock file's mtime. File
    contents, partial staging and unrecognized files all count toward quota.
    """
    from services.preservation import _store_bytes

    stamp = os.fstat(lock.fileno()).st_mtime_ns
    cache = getattr(db, "_capture_usage", None)
    if cache and cache[:2] == (root, stamp) and time.monotonic() - cache[2] < _RESCAN_SEC:
        return cache[3]
    db._capture_usage = None
    _finish_retirements(db, root)
    paths = []
    used = _store_bytes(root, manifests=paths)
    _reconcile(db, root, paths)
    db._capture_usage = (root, stamp, time.monotonic(), used)
    return used


def _oldest(db, root, need):
    from services.preservation import CaptureStorageFull

    if need <= 0:
        return []
    if not ROTATE:
        raise CaptureStorageFull("capture_store_full")
    # Plan first. If even removing every managed version would not be enough,
    # don't sacrifice any of them. Unrelated files are never reclaimable.
    targets = []
    while need > 0:
        with db._lock:
            rows = db._conn.execute("""
                SELECT path, sha256, size_bytes, post_id FROM local_capture_files
                WHERE state='active' ORDER BY stored_at, path LIMIT 128 OFFSET ?
            """, (len(targets),)).fetchall()
        if not rows:
            raise CaptureStorageFull("capture_reclaim_insufficient")
        for row in rows:
            path, digest, size, post = row[0], row[1], row[2], row[3]
            _, actual = _inspect(root, path, digest)
            if size != actual:
                raise CaptureStorageFull("capture_size_changed")
            targets.append((path, digest, size, post))
            need -= size
            if need <= 0:
                break
    return targets


def _retire(conn, targets):
    if not targets:
        return
    now = datetime.now(UTC).isoformat()
    for path, digest, _, post in targets:
        removed = conn.execute("""
            UPDATE local_capture_files SET state='retiring', retired_at=?
            WHERE path=? AND sha256=? AND state='active'
            RETURNING text_only
        """, (now, path, digest)).fetchall()
        if len(removed) != 1:
            raise ValueError("capture retirement changed")
        if removed[0][0]:
            # Restored RSS text was never linked as the original HTML version.
            # Keep the external reference and any independent later observation.
            changed = conn.execute("UPDATE captured_posts SET rss_summary=NULL WHERE id=? RETURNING url",
                                   (post,)).fetchall()
            if changed:
                conn.execute("UPDATE discovery_queue SET summary=NULL WHERE url=?", (changed[0][0],))
            continue
        # Preserve URL, observation dates, fingerprint, legacy refs, story,
        # votes and deletion evidence. Don't retire a newer replacement.
        changed = conn.execute("""
            UPDATE captured_posts SET body_text=NULL, rss_summary=NULL, capture_manifest_path=NULL,
                capture_manifest_sha256=NULL, capture_state=NULL,
                selection_reason=CASE WHEN captured_at IS NOT NULL THEN ? ELSE selection_reason END
            WHERE id=? AND capture_manifest_path=? AND capture_manifest_sha256=?
            RETURNING url
        """, (_EXPIRED, post, path, digest)).fetchall()
        if changed:
            conn.execute("UPDATE discovery_queue SET summary=NULL WHERE url=?", (changed[0][0],))


def plan(db, root, lock, required, doc):
    """Hold the volume lock through plan, durable write and finish."""
    from services.preservation import CaptureStorageFull, MediaUnavailable, MAX_STORE_BYTES, MIN_FREE_BYTES

    if required > MAX_STORE_BYTES or MAX_STORE_BYTES <= 0:
        raise CaptureStorageFull("capture_store_full")
    used = _usage(db, root, lock)
    free = shutil.disk_usage(root).free
    # Never destroy the existing copy to stage an oversized or impossible write.
    # A major loss of free space elsewhere on the host must not erase this archive.
    if free <= required or free < MIN_FREE_BYTES - max(required, 64 * 1024**2):
        raise CaptureStorageFull("capture_disk_reserve")
    need = max(used + required - MAX_STORE_BYTES, MIN_FREE_BYTES + required - free)
    if need > 0 and _kind(doc) == "incomplete":
        # Never evict a readable post just to keep an empty image placeholder.
        raise MediaUnavailable
    if need > 0 and not ROTATE:
        raise CaptureStorageFull("capture_store_full" if used + required > MAX_STORE_BYTES
                                 else "capture_disk_reserve")
    targets = _oldest(db, root, need)
    # A crash after this point forces the next writer to reconcile.
    scanned = db._capture_usage[2]
    db._capture_usage = None
    os.utime(lock.fileno())
    return targets, used + required - sum(item[2] for item in targets), scanned


def finish(db, root, lock, prepared, path, post_id, digest, size, doc):
    """The new directory has already been fsynced. Commit before unlinking."""
    targets, used, scanned = prepared
    with _transaction(db) as conn:
        _register(conn, path, post_id, digest, size, doc)
        _retire(conn, targets)
    if targets:
        try:
            _finish_retirements(db, root)
        except Exception as exc:
            # The new copy is durable and must still be linked by the caller.
            # Cache stays invalid. The next status/write resumes retirement
            # before it can accept any more files.
            logger.warning("[collector] 파일 정리 재개 대기 %s", type(exc).__name__)
            return
        logger.info("[collector] 오래된 로컬 사본 %d건 정리", len(targets))
    db._capture_usage = (root, os.fstat(lock.fileno()).st_mtime_ns, scanned, used)


def status(db):
    """Only aggregate counts and the configured file budget go to the public UI."""
    from services.preservation import CAPTURE_ROOT, MAX_STORE_BYTES, MIN_FREE_BYTES, volume_lock

    if not isinstance(db, LocalClient):
        return None
    with volume_lock(CAPTURE_ROOT) as lock:
        used = _usage(db, CAPTURE_ROOT, lock)
        free = shutil.disk_usage(CAPTURE_ROOT).free
        with db._lock:
            row = db._conn.execute("""
                SELECT COUNT(*), SUM(CASE WHEN c.hard_deleted_at IS NOT NULL THEN 1 ELSE 0 END),
                  SUM(CASE WHEN f.kind='revisit' THEN 1 ELSE 0 END),
                  SUM(CASE WHEN f.kind IN ('commoncrawl','wayback') THEN 1 ELSE 0 END),
                  SUM(CASE WHEN c.status='deleted' AND c.hard_deleted_at IS NULL THEN 1 ELSE 0 END),
                  SUM(f.text_only), SUM(CASE WHEN c.hard_deleted_at IS NOT NULL THEN f.text_only ELSE 0 END)
                FROM local_capture_files f JOIN captured_posts c ON c.id=f.post_id
                WHERE f.state='active' AND f.kind!='incomplete'
            """).fetchone()
            retired = db._conn.execute(
                "SELECT COUNT(*) FROM local_capture_files WHERE state='retired'").fetchone()[0]
            missing = db._conn.execute(
                "SELECT COUNT(*) FROM local_capture_files WHERE state='missing'").fetchone()[0]
            active = db._conn.execute(
                "SELECT 1 FROM local_capture_files WHERE state='active' LIMIT 1").fetchone()
    reclaimable = (ROTATE and bool(active) and free > 0
                   and free >= MIN_FREE_BYTES - 64 * 1024**2)
    return {"backend": "local", "policy": "oldest_first" if ROTATE else "pause",
            "used_bytes": used, "limit_bytes": MAX_STORE_BYTES,
            "available": MAX_STORE_BYTES > 0 and (reclaimable or (used < MAX_STORE_BYTES and free > MIN_FREE_BYTES)),
            "copies": row[0], "deleted_copies": row[1] or 0, "revisited": row[2] or 0,
            "text_only": row[5] or 0, "deleted_text_only": row[6] or 0,
            "recovered": row[3] or 0, "deletion_notices": row[4] or 0, "retired": retired, "missing": missing,
            "checked_at": datetime.now(UTC).isoformat()}


def revisit_ids(db, sources, now_iso, limit):
    """Reserve turns for still-visible posts whose old snapshots are unavailable.

    An earlier download may describe a different revision. These additional
    observations never replace its content hash, time or original body_ref.
    """
    from services.community_sources import is_board_article

    if limit <= 0 or not isinstance(db, LocalClient):
        return []
    groups = {}
    for source in dict.fromkeys(sources):
        with db._lock:
            rows = db._conn.execute("""
                SELECT c.id, c.url FROM captured_posts c
                 WHERE c.source=? AND c.status='live' AND c.http_code=200
                   AND c.hard_deleted_at IS NULL AND c.captured_at IS NOT NULL
                   AND c.body_text IS NULL AND c.selection_reason IS NULL
                   AND (c.body_ref IS NOT NULL OR c.capture_manifest_path IS NOT NULL)
                   AND (c.next_check_at IS NULL OR c.next_check_at <= ?)
                   AND NOT EXISTS (SELECT 1 FROM local_capture_files f
                                   WHERE f.post_id=c.id AND f.state!='missing' AND f.kind!='incomplete'
                                     AND f.text_only=0)
                 ORDER BY c.captured_at DESC, c.id LIMIT ?
            """, (source, now_iso, max(16, limit * 3))).fetchall()
        ids = [row[0] for row in rows if is_board_article(source, row[1])]
        if ids:
            groups[source] = ids
    if not groups:
        return []
    # Cycle the first domain to keep small budgets fair.
    lists = list(groups.values())
    start = int(datetime.fromisoformat(now_iso).timestamp() // 60) % len(lists)
    lists = lists[start:] + lists[:start]
    return [items[i] for i in range(limit) for items in lists if i < len(items)][:limit]
