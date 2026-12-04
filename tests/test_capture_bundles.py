"""Private archive transport, restart reconciliation, verified pruning and restore."""
import asyncio
from pathlib import Path

import httpx
import pytest

from scripts.migrate_captures_to_drive import migrate
from services import capture_bundles as bundles, drive_store, preservation
from services.localdb import LocalClient

URL = "https://example.org/stories/123"


@pytest.fixture
def cloud(monkeypatch, tmp_path):
    db = LocalClient(":memory:", engine="sqlite")
    blobs = {}
    serial = iter(range(1, 1000))

    def put(key, data, *, file_id):
        if blobs.setdefault(file_id, data) != data:
            raise drive_store.DriveError("file_id_conflict")
        return {"file_id": file_id, "size": len(data), "sha256": bundles.digest(data)}

    def get(file_id, *, expected_sha256=None):
        if file_id not in blobs:
            raise drive_store.DriveNotFound("missing")
        data = blobs[file_id]
        if expected_sha256 and bundles.digest(data) != expected_sha256:
            raise drive_store.DriveError("checksum_mismatch")
        return data

    monkeypatch.setattr(drive_store, "configured", lambda: True)
    monkeypatch.setattr(drive_store, "preflight", lambda: {})
    monkeypatch.setattr(drive_store, "new_file_id", lambda: f"file-{next(serial)}")
    monkeypatch.setattr(drive_store, "put_bundle", put)
    monkeypatch.setattr(drive_store, "get_bundle", get)
    monkeypatch.setattr(bundles, "get_db", lambda: db)
    monkeypatch.setattr(preservation, "CAPTURE_ROOT", tmp_path / "spool")
    return db, blobs


def observe(*, text="direct experience", root=None, media=False, url=URL):
    payload = {"raw_body": ("<article>" + text + "</article>").encode(), "body_text": text,
               "source_url": url, "final_url": url, "fetched_at": "2026-10-01T00:00:00+00:00",
               "http_code": 200, "media_urls": ["https://example.org/image.png"] if media else []}

    async def commit():
        async with httpx.AsyncClient(transport=httpx.MockTransport(
            lambda _: pytest.fail("no network for in-memory archive"))) as client:
            return await preservation.preserve_capture(payload, client, root=root, fetch_media=False)
    return asyncio.run(commit())


def test_remote_commit_restores_original_without_disk_and_retries_first_observation(cloud, tmp_path):
    db, blobs = cloud
    a = observe()
    b = observe(text="completely different content")
    assert a == b
    assert len(blobs) == 1
    assert not (tmp_path / "spool").exists()
    assert bundles.load_body({"body_ref": a["body_ref"]}, db) == "direct experience"
    export = tmp_path / "restore"
    assert bundles.remote_report(a["manifest_path"], a["manifest_sha256"], output=export)["valid"]
    assert "direct experience" in (export / "index.html").read_text()
    with pytest.raises(FileExistsError):
        bundles.remote_report(a["manifest_path"], output=export)


def test_remote_failure_before_index_can_finish_without_revisiting_source(cloud, monkeypatch):
    db, blobs = cloud
    index = bundles._index_verified
    monkeypatch.setattr(bundles, "_index_verified", lambda *args: (_ for _ in ()).throw(OSError("db down")))
    with pytest.raises(OSError, match="db down"):
        observe()
    assert len(blobs) == 1
    monkeypatch.setattr(bundles, "_index_verified", index)
    recovered = bundles.find_snapshot(URL, db)
    assert recovered and recovered["body_ref"]
    assert len(blobs) == 1
    assert not bundles.find_snapshot(URL + "/new", db)


def test_image_only_missing_image_keeps_no_bundle(cloud):
    db, blobs = cloud
    assert not observe(text="", media=True)["manifest_path"]
    assert not blobs
    assert not db.table("capture_bundle_entries").select("id").execute().data


def test_batch_copy_verify_prune_old_versions_and_legacy_text(cloud, tmp_path):
    db, blobs = cloud
    first = observe(root=tmp_path)
    second = observe(root=tmp_path, url=URL + "other")
    row = db.table("captured_posts").insert({"url": URL, "source": "example.org",
        "body_text": "old exact text", "capture_manifest_path": first["manifest_path"],
        "capture_manifest_sha256": first["manifest_sha256"]}).execute().data[0]

    copied = migrate(tmp_path, db, prune=False)
    assert copied["versions_processed"] == 2
    assert copied["verified_bundles"] == 2  # one file pack and one legacy text pack
    assert (tmp_path / first["manifest_path"]).is_file()
    assert db.table("captured_posts").select("body_text").execute().data[0]["body_text"] == "old exact text"

    result = migrate(tmp_path, db, prune=True)
    assert result["versions_pruned"] == 2 and result["bodies_pruned"] == 1
    assert not (tmp_path / first["manifest_path"]).exists()
    assert len(blobs) == 2
    assert preservation.verify_capture(second["manifest_path"], second["manifest_sha256"])["valid"]
    new_row = db.table("captured_posts").select("body_text,body_ref").eq("id", row["id"]).execute().data[0]
    assert new_row["body_text"] is None
    assert bundles.load_body(new_row, db) == "old exact text"


def test_remote_corruption_leaves_local_originals_and_missing_local_files_fail_closed(cloud, tmp_path):
    db, blobs = cloud
    first = observe(root=tmp_path)
    migrate(tmp_path, db, prune=False)
    fid = next(iter(blobs))
    original = blobs[fid]
    blobs[fid] += b"corruption"
    with pytest.raises(drive_store.DriveError):
        migrate(tmp_path, db, prune=True)
    assert (tmp_path / first["manifest_path"]).is_file()
    blobs[fid] = original
    (tmp_path / first["manifest_path"]).with_name("index.html").unlink()
    with pytest.raises(ValueError, match="local_version_changed"):
        migrate(tmp_path, db, prune=True)
    assert (tmp_path / first["manifest_path"]).is_file()


def test_db_hash_checked_before_migrating_or_pruning(cloud, tmp_path):
    db, blobs = cloud
    first = observe(root=tmp_path)
    db.table("captured_posts").insert({"url": URL, "source": "example.org",
        "capture_manifest_path": first["manifest_path"], "capture_manifest_sha256": "a" * 64}).execute()
    with pytest.raises(ValueError, match="manifest_hash_mismatch"):
        migrate(tmp_path, db, prune=True)
    assert (tmp_path / first["manifest_path"]).is_file()
    assert not blobs


def test_pruning_interruption_resumes_after_remote_hash_readback(cloud, tmp_path):
    db, blobs = cloud
    first = observe(root=tmp_path)
    migrate(tmp_path, db, prune=False)
    directory = (tmp_path / first["manifest_path"]).parent
    marked = directory.rename(directory.with_name(".prune-" + directory.name))
    (marked / "manifest.json").unlink()
    assert migrate(tmp_path, db, prune=True)["versions_pruned"] == 1
    assert not marked.exists()
    assert len(blobs) == 1


def test_archive_paths_cannot_escape(cloud):
    with pytest.raises(ValueError, match="path"):
        bundles.pack({"../../escape": b""})


@pytest.mark.parametrize("interruption", ["before_http", "after_http"])
def test_changed_pilot_batch_resumes_exact_reserved_group(cloud, tmp_path, monkeypatch, interruption):
    db, blobs = cloud
    first = observe(root=tmp_path)
    second = observe(root=tmp_path, url=URL + "/2")
    if interruption == "before_http":
        name, target = "put_bundle", drive_store
    else:
        name, target = "_index_verified", bundles
    original = getattr(target, name)

    def interrupt(*args, **kwargs):
        raise OSError("test interruption")

    monkeypatch.setattr(target, name, interrupt)
    with pytest.raises(OSError, match="test interruption"):
        migrate(tmp_path, db, prune=True)
    assert len(db.table("capture_bundle_entries").select("id").execute().data) == 2
    monkeypatch.setattr(target, name, original)
    assert migrate(tmp_path, db, prune=True, limit=1)["versions_pruned"] == 1
    assert migrate(tmp_path, db, prune=True)["versions_pruned"] == 1
    assert len(blobs) == 1
    for receipt in (first, second):
        assert preservation.verify_capture(receipt["manifest_path"], receipt["manifest_sha256"])["valid"]


def test_unmigrated_local_version_is_readable_during_rollout(cloud, tmp_path, monkeypatch):
    db, blobs = cloud
    receipt = observe(root=tmp_path)
    monkeypatch.setattr(preservation, "CAPTURE_ROOT", tmp_path)
    assert preservation.verify_capture(receipt["manifest_path"], receipt["manifest_sha256"])["valid"]
    assert not blobs


def test_directory_mutation_between_check_and_rename_is_not_pruned(cloud, tmp_path, monkeypatch):
    db, blobs = cloud
    first = observe(root=tmp_path)
    path = (tmp_path / first["manifest_path"]).parent
    original = Path.rename

    def changed(self, target):
        if self == path:
            (self / "index.html").write_bytes(b"new contents")
        return original(self, target)

    monkeypatch.setattr(Path, "rename", changed)
    with pytest.raises(ValueError, match="local_version_changed"):
        migrate(tmp_path, db, prune=True)
    assert (path.with_name(".prune-" + path.name) / "index.html").read_bytes() == b"new contents"


def test_concurrent_migration_yields_to_current_owner(cloud, tmp_path):
    from scripts.migrate_captures_to_drive import _migration_lock
    db, blobs = cloud
    observe(root=tmp_path)
    with _migration_lock(tmp_path, db):
        with pytest.raises(RuntimeError, match="capture_migration_running"):
            migrate(tmp_path, db, prune=True)
    assert not blobs


def test_background_worker_runs_migration_on_shared_db_and_stops(cloud, tmp_path, monkeypatch):
    from scripts import migrate_captures_to_drive as migration
    db, blobs = cloud
    observe(root=tmp_path)
    monkeypatch.setattr(migration, "CAPTURE_ROOT", tmp_path)
    monkeypatch.setattr(migration, "get_db", lambda: db)
    monkeypatch.setenv("CAPTURE_MIGRATE_ON_CONNECT", "1")
    asyncio.run(migration.background_loop())
    assert len(blobs) == 1
    assert not list(tmp_path.glob("versions/*/*/manifest.json"))


def test_background_batch_never_opens_database_or_scans_before_auth(cloud, monkeypatch):
    from scripts import migrate_captures_to_drive as migration
    def unavailable():
        raise drive_store.DriveError("drive_oauth_credentials_required")
    monkeypatch.setattr(drive_store, "preflight", unavailable)
    monkeypatch.setattr(migration, "get_db", lambda: pytest.fail("db before auth"))
    with pytest.raises(drive_store.DriveError):
        migration._background_batch(None)
