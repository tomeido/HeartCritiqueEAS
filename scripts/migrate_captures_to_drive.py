#!/usr/bin/env python3
"""Inventory or migrate private capture files and stored article text to Drive.

Dry run is the default. --apply copies and verifies; --apply --prune additionally
removes matching local originals after verifying the remote bundle. With local
Turso, run the write phase with the application stopped (single writer).
"""
import argparse
import asyncio
import fcntl
import stat
import logging
import json
import os
import sqlite3
import sys
import threading
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from services import capture_bundles as bundles, drive_store
from services.db import get_db, is_local_mode
from services.preservation import CAPTURE_ROOT, _clean_url

PACK_TARGET = 16 * 1024 ** 2
PACK_RECORDS = 256
PAGE_SIZE = 128
_BODY_COLUMNS = "id,url,source,title,captured_at,body_text,body_ref"
_logger = logging.getLogger(__name__)


def _body_members(ref, row):
    metadata = {k: row.get(k) for k in ("id", "source", "title", "captured_at")}
    metadata["url"] = _clean_url(row["url"])
    return {ref: row["body_text"].encode(),
            str(PurePosixPath(ref).with_name("record.json")):
                json.dumps(metadata, ensure_ascii=False, sort_keys=True).encode()}


@contextmanager
def _migration_lock(root, db):
    db_path = getattr(db, "path", None)
    parent = Path(db_path).resolve().parent if db_path and db_path != ":memory:" else root.parent
    parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(parent / ".capture-migration.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "rb") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("capture_migration_running") from None
        yield


def _versions(root):
    versions = root / "versions"
    if versions.is_symlink():
        raise ValueError("unsafe_version_directory")
    if not versions.exists():
        return
    for bucket in sorted(versions.iterdir()):
        if bucket.is_symlink() or not bucket.is_dir():
            raise ValueError("unexpected_capture_bucket")
        for path in sorted(bucket.iterdir()):
            if path.name.startswith(".pending-"):
                # Incomplete writes cannot be certified as original captures.
                continue
            if path.is_symlink() or not path.is_dir():
                raise ValueError("unexpected_version_path")
            marked = path.name.startswith(".prune-")
            original = path.name.removeprefix(".prune-")
            ref = f"versions/{bucket.name}/{original}/manifest.json"
            if not bundles._valid_name(ref) or original.startswith("."):
                raise ValueError("unexpected_version_path")
            yield ref, path, marked


def _read_original(file, limit):
    fd = os.open(file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("unexpected_version_contents")
        if info.st_size > limit:
            raise ValueError("capture_version_oversized")
        data = handle.read(info.st_size + 1)
        if len(data) != info.st_size:
            raise ValueError("local_version_changed")
        return data


def _version_members(ref, path):
    directory = str(PurePosixPath(ref).parent)
    members = {}
    size = 0
    for file in path.iterdir():
        data = _read_original(file, bundles.MAX_MEMBERS_BYTES - size)
        size += len(data)
        members[f"{directory}/{file.name}"] = data
    return members


def inventory(root):
    """Never initialize or migrate the application database during a dry run."""
    versions, marked, total = 0, 0, 0
    for _, path, pruning in _versions(root):
        versions += 1
        marked += int(pruning)
        total += sum(f.stat().st_size for f in path.iterdir() if not f.is_symlink() and f.is_file())
    if is_local_mode():
        path = Path(os.environ.get("LOCAL_DB_PATH", "data/heartcritique.db")).resolve()
        count = 0
        if path.is_file():
            # immutable=1 deliberately excludes new, uncheckpointed WAL rows.
            with sqlite3.connect("file:" + quote(str(path)) + "?mode=ro&immutable=1", uri=True) as conn:
                count = conn.execute("SELECT count(*) FROM captured_posts WHERE body_text IS NOT NULL").fetchone()[0]
        mode = "read_only_checkpoint"
    else:
        count = get_db().table("captured_posts").select("id", count="exact", head=True).not_.is_(
            "body_text", "null").execute().count
        mode = "read_only"
    pending = sum(1 for _ in root.glob("versions/*/.pending-*"))
    return {"mode": "inventory", "versions_present": versions, "prune_in_progress": marked,
            "unfinished_local_versions": pending,
            "version_bytes": total, "db_bodies_present": count, "db_view": mode}


class Migration:
    """Batch immutable inputs; each mapping survives a crash before local pruning."""
    def __init__(self, root, db, *, prune, stop=None):
        self.root = root
        self.db = db
        self.stop = stop
        self.prune = prune
        self.report = {"versions_processed": 0, "bodies_processed": 0, "verified_bundles": 0,
                       "versions_pruned": 0, "bodies_pruned": 0}
        self.members = {}
        self.pending = []
        self.size = 0
        # Bound readback to one bundle, so verifying a migrated batch once is
        # sufficient for all its local members on a later prune-only pass.
        self.last_bundle = None
        self.last_members = None

    def _check_running(self):
        if self.stop and self.stop.is_set():
            raise InterruptedError("capture_migration_stopped")

    def _resume_bundle(self, row):
        """Rebuild exactly the members reserved before an interrupted upload."""
        key = row["id"]
        entries = self.db.table("capture_bundle_entries").select("id,sha256").eq(
            "bundle_id", key).order("id").limit(PACK_RECORDS + 1).execute().data
        if not entries or len(entries) > PACK_RECORDS:
            raise ValueError("invalid_migration_reservation")
        refs = [e["id"] for e in entries]
        try:
            data = drive_store.get_bundle(row["file_id"], expected_sha256=key)
        except drive_store.DriveNotFound:
            members = {}
            for ref in refs:
                if not bundles._valid_name(ref):
                    raise ValueError("invalid_migration_reservation")
                if ref.startswith("versions/") and ref.endswith("/manifest.json"):
                    path = self.root / PurePosixPath(ref).parent
                    if not path.resolve().is_relative_to(self.root.resolve()) or path.is_symlink():
                        raise ValueError("unsafe_version_directory")
                    members.update(_version_members(ref, path))
                elif ref.startswith("legacy/") and ref.endswith("/body.txt"):
                    post = self.db.table("captured_posts").select(_BODY_COLUMNS).eq(
                        "id", PurePosixPath(ref).parent.name).limit(1).execute().data
                    if not post or post[0]["body_text"] is None:
                        raise ValueError("legacy_body_missing")
                    members.update(_body_members(ref, post[0]))
                else:
                    raise ValueError("invalid_migration_reservation")
            if bundles.digest(bundles.pack(members)) != key:
                raise ValueError("migration_inputs_changed_since_reservation")
            return bundles._publish(self.db, members, refs)
        decoded = bundles.unpack(data)
        for entry in entries:
            ref = entry["id"]
            if bundles.digest(decoded[ref]) != entry["sha256"]:
                raise ValueError("capture_reference_hash_mismatch")
            if ref.endswith("/manifest.json"):
                bundles.check_manifest(ref, decoded, self._version_hash(ref))
        bundles._index_verified(self.db, key, data, decoded, refs)
        return decoded

    def _files_for_entry(self, entry):
        if entry["bundle_id"] != self.last_bundle:
            row = bundles._row(self.db, "capture_bundles", entry["bundle_id"])
            self.last_members = (bundles.read_members(self.db, entry["id"]) if row["verified_at"]
                                 else self._resume_bundle(row))
            self.last_bundle = entry["bundle_id"]
        if bundles.digest(self.last_members[entry["member"]]) != entry["sha256"]:
            raise ValueError("capture_reference_hash_mismatch")
        return self.last_members

    def _version_hash(self, ref):
        records = self.db.table("captured_posts").select("capture_manifest_sha256").eq(
            "capture_manifest_path", ref).not_.is_("capture_manifest_path", "null").limit(2).execute().data
        hashes = {r["capture_manifest_sha256"] for r in records if r.get("capture_manifest_sha256")}
        if len(hashes) > 1:
            raise ValueError("conflicting_local_manifest_hashes")
        return next(iter(hashes), None)

    def add_version(self, ref, path, marked):
        self.report["versions_processed"] += 1
        entry = bundles._row(self.db, "capture_bundle_entries", ref)
        if entry:
            bundle = bundles._row(self.db, "capture_bundles", entry["bundle_id"])
            needed = self.prune or not bundle["verified_at"]
            if needed:
                self._finish_version(ref, path, marked, self._files_for_entry(entry))
            return needed
        if marked:
            raise ValueError("prune_in_progress_without_remote_receipt")
        files = _version_members(ref, path)
        bundles.check_manifest(ref, files, self._version_hash(ref))
        self._add(ref, files, ("version", path))
        return True

    def _finish_version(self, ref, path, marked, remote):
        bundles.check_manifest(ref, remote, self._version_hash(ref))
        if not self.prune:
            return
        self._check_running()
        parent = str(PurePosixPath(ref).parent)
        expected = {k: v for k, v in remote.items() if k.startswith(parent + "/")}
        actual = _version_members(ref, path)
        if (not marked and actual != expected) or any(expected.get(k) != v for k, v in actual.items()):
            raise ValueError("local_version_changed")
        if not marked:
            new = path.with_name(".prune-" + path.name)
            if new.exists():
                raise ValueError("prune_directory_already_exists")
            path.rename(new)
            path = new
            if _version_members(ref, path) != expected:
                raise ValueError("local_version_changed")
        # Only known verified files are removed. An unexpected file stops rmdir.
        for k in actual:
            local = path / PurePosixPath(k).name
            if _read_original(local, len(expected[k])) != expected[k]:
                raise ValueError("local_version_changed")
            local.unlink()
        path.rmdir()
        self.report["versions_pruned"] += 1
        try:
            path.parent.rmdir()
        except OSError:
            pass  # Other versions of the same URL still exist.

    def add_body(self, row):
        self.report["bodies_processed"] += 1
        ref = row.get("body_ref") or f"legacy/{row['id']}/body.txt"
        if not bundles._valid_name(ref):
            raise ValueError("invalid_body_ref")
        entry = bundles._row(self.db, "capture_bundle_entries", ref)
        if entry:
            if self.prune or not row.get("body_ref"):
                self._finish_body(ref, row, self._files_for_entry(entry))
                return True
            return False
        if row.get("body_ref"):
            raise ValueError("body_reference_unavailable")
        self._add(ref, _body_members(ref, row), ("body", row))
        return True

    def _finish_body(self, ref, row, remote):
        raw = row["body_text"].encode()
        if remote[ref] != raw:
            raise ValueError("legacy_text_hash_mismatch")
        if not row.get("body_ref"):
            self.db.table("captured_posts").update({"body_ref": ref}).eq("id", row["id"]).is_(
                "body_ref", "null").execute()
        if not self.prune:
            return
        self._check_running()
        if hasattr(self.db, "engine"):  # Existing LocalClient with bound SQL parameters.
            changed = self.db.table("captured_posts").update({"body_text": None}).eq(
                "id", row["id"]).eq("body_ref", ref).eq("body_text", row["body_text"]).execute().data
        else:
            changed = self.db.rpc("prune_verified_capture_body", {
                "p_id": row["id"], "p_ref": ref, "p_sha256": bundles.digest(raw)}).execute().data
        if not changed:
            raise ValueError("legacy_body_changed_during_prune")
        self.report["bodies_pruned"] += 1

    def _add(self, ref, files, context):
        size = sum(map(len, files.values()))
        if self.pending and (size + self.size > PACK_TARGET or len(self.pending) >= PACK_RECORDS
                             or len(self.members) + len(files) > bundles.MAX_MEMBERS):
            self.flush()
        self.members.update(files)
        self.size += size
        self.pending.append((ref, context))

    def flush(self):
        if not self.pending:
            return
        refs = [ref for ref, _ in self.pending]
        remote = bundles._publish(self.db, self.members, refs)
        self.report["verified_bundles"] += 1
        for ref, (kind, value) in self.pending:
            if kind == "version":
                self._finish_version(ref, value, False, remote)
            else:
                self._finish_body(ref, value, remote)
        self.members.clear()
        self.pending.clear()
        self.size = 0


def migrate(root, db, *, prune, limit=None, stop=None):
    drive_store.preflight()
    with _migration_lock(root, db):
        return _migrate(root, db, prune=prune, limit=limit, stop=stop)


def _migrate(root, db, *, prune, limit, stop):
    worker = Migration(root, db, prune=prune, stop=stop)
    remaining = limit
    for ref, path, marked in _versions(root):
        worker._check_running()
        if remaining == 0:
            break
        processed = worker.add_version(ref, path, marked)
        if processed and remaining is not None:
            remaining -= 1
    worker.flush()
    last_id = None
    while remaining is None or remaining > 0:
        worker._check_running()
        query = db.table("captured_posts").select(_BODY_COLUMNS).not_.is_(
            "body_text", "null")
        if not prune:
            query = query.is_("body_ref", "null")
        if last_id:
            query = query.gt("id", last_id)
        rows = query.order("id").limit(PAGE_SIZE).execute().data
        if not rows:
            break
        for row in rows:
            if remaining == 0:
                break
            processed = worker.add_body(row)
            if processed and remaining is not None:
                remaining -= 1
        last_id = rows[-1]["id"]
    worker.flush()
    return worker.report


def _background_batch(stop):
    # Credential/space checks come first even if an operator enabled the worker
    # before completing consent. Reading legacy capture trees can be expensive.
    drive_store.preflight()
    if stop and stop.is_set():
        raise InterruptedError("capture_migration_stopped")
    db = get_db()
    with _migration_lock(CAPTURE_ROOT, db):
        return _migrate(CAPTURE_ROOT, db, prune=True, limit=PACK_RECORDS, stop=stop)


async def background_loop():
    """Migrate bounded batches in the app process, sharing its Turso connection."""
    if (not drive_store.configured() or
            os.environ.get("CAPTURE_MIGRATE_ON_CONNECT", "").lower() not in ("1", "true", "yes")):
        return
    delay = 15
    stop = threading.Event()
    try:
        while True:
            try:
                report = await asyncio.to_thread(_background_batch, stop)
                count = report["versions_pruned"] + report["bodies_pruned"]
                if not count:
                    if await asyncio.to_thread(lambda: next(CAPTURE_ROOT.glob("versions/*/.pending-*"), None)):
                        raise ValueError("unfinished_local_versions_require_review")
                    _logger.info("Drive archive migration complete")
                    return
                _logger.info("Drive archive migration: %d versions and %d text bodies verified and pruned",
                             report["versions_pruned"], report["bodies_pruned"])
                delay = 15
                await asyncio.sleep(1)
            except drive_store.DriveError as exc:
                _logger.warning("Drive archive migration waiting (%s)", str(exc))
                await asyncio.sleep(delay)
                delay = min(900, delay * 2)
            except Exception as exc:
                _logger.warning("Drive archive migration waiting (%s)", type(exc).__name__)
                await asyncio.sleep(delay)
                delay = min(900, delay * 2)
    finally:
        stop.set()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=CAPTURE_ROOT)
    parser.add_argument("--apply", action="store_true", help="Upload private captures and verify each member")
    parser.add_argument("--prune", action="store_true", help="Remove matching local originals after remote verification")
    parser.add_argument("--limit", type=int, help="Process at most this many records for a pilot")
    args = parser.parse_args()
    if args.prune and not args.apply:
        parser.error("--prune requires --apply")
    if args.limit is not None and args.limit <= 0:
        parser.error("--limit must be positive")
    if args.apply and not drive_store.configured():
        parser.error("--apply requires CAPTURE_BACKEND=drive")
    try:
        report = (migrate(args.root, get_db(), prune=args.prune, limit=args.limit)
                  if args.apply else inventory(args.root))
    except Exception as exc:
        # Show stable local diagnostics without logging provider text or URLs.
        detail = str(exc)
        code = detail if detail.isascii() and detail.replace("_", "").isalnum() and len(detail) <= 64 else None
        print(json.dumps({"error": type(exc).__name__, "reason": code}), file=sys.stderr)
        return 1
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
