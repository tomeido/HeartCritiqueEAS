"""Private, immutable Drive bundles. The local database contains verified addresses.

A transfer is reserved before its first HTTP write. A power failure may leave
a reservation or an unindexed Drive file; retry uses the same generated ID.
All compression, verification and reads take place in memory.
"""
import hashlib
import io
import json
import re
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo

from services import drive_store
from services.db import get_db

# Leave headroom for ZIP headers and incompressible input under Drive's 32 MiB limit.
MAX_MEMBERS_BYTES = 30 * 1024 ** 2
MAX_BUNDLE_BYTES = 32 * 1024 ** 2
MAX_MEMBERS = 4096


def digest(data):
    return hashlib.sha256(data).hexdigest()


def _valid_name(name):
    if not isinstance(name, str) or not name or len(name) > 512 or "\\" in name:
        return False
    parts = name.split("/")
    return all(part not in ("", ".", "..") and re.fullmatch(r"[\w.-]+", part, re.ASCII)
               for part in parts)


def pack(members):
    if not members or len(members) > MAX_MEMBERS or sum(map(len, members.values())) > MAX_MEMBERS_BYTES:
        raise ValueError("capture_bundle_size")
    output = io.BytesIO()
    with ZipFile(output, "w") as archive:
        for name, data in sorted(members.items()):
            if not _valid_name(name):
                raise ValueError("capture_bundle_path")
            info = ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            info.external_attr = 0o100600 << 16
            compress = ZIP_STORED if PurePosixPath(name).name.startswith("image-") else ZIP_DEFLATED
            archive.writestr(info, data, compress_type=compress, compresslevel=3)
    if output.tell() > MAX_BUNDLE_BYTES:
        raise ValueError("capture_bundle_size")
    return output.getvalue()


def unpack(data):
    if len(data) > MAX_BUNDLE_BYTES:
        raise ValueError("capture_bundle_size")
    try:
        with ZipFile(io.BytesIO(data)) as archive:
            infos = archive.infolist()
            if (not infos or len(infos) > MAX_MEMBERS or
                    sum(i.file_size for i in infos) > MAX_MEMBERS_BYTES):
                raise ValueError("capture_bundle_size")
            result = {}
            for info in infos:
                if (not _valid_name(info.filename) or info.filename in result or
                        info.compress_type not in (ZIP_STORED, ZIP_DEFLATED)):
                    raise ValueError("capture_bundle_path_or_encoding")
                result[info.filename] = archive.read(info)
            return result
    except BadZipFile as error:
        raise ValueError("capture_bundle_invalid_zip") from error


def _row(db, table, key):
    rows = db.table(table).select("*").eq("id", key).limit(1).execute().data
    return rows[0] if rows else None


def _reserve(db, key):
    row = _row(db, "capture_bundles", key)
    if row:
        return row, False
    proposed = {"id": key, "file_id": drive_store.new_file_id(), "size_bytes": 0}
    inserted = db.table("capture_bundles").upsert(proposed, on_conflict="id",
                                                  ignore_duplicates=True).execute().data
    return (inserted[0], True) if inserted else (_row(db, "capture_bundles", key), False)


def check_manifest(ref, members, expected=None):
    """Check names, lengths and hashes of every promised object before use."""
    content = members[ref]
    if expected and digest(content) != expected:
        raise ValueError("manifest_hash_mismatch")
    manifest = json.loads(content)
    if manifest.get("schema_version") != 1 or manifest.get("state") not in ("partial", "complete"):
        raise ValueError("invalid_manifest_schema")
    records = [manifest["html"], manifest["offline"]]
    records.extend(item for item in manifest["media"] if item["state"] == "saved")
    parent = str(PurePosixPath(ref).parent)
    allowed = {ref}
    for record in records:
        name = record["path"]
        if not _valid_name(name) or "/" in name or name == "manifest.json":
            raise ValueError("capture_bundle_path")
        key = f"{parent}/{name}"
        value = members[key]
        if len(value) != record["bytes"] or digest(value) != record["sha256"]:
            raise ValueError("object_hash_mismatch")
        allowed.add(key)
    body_key = f"{parent}/body.txt"
    if body_key in members:
        if digest(members[body_key]) != manifest["article_text_sha256"]:
            raise ValueError("article_hash_mismatch")
        allowed.add(body_key)
    if manifest["state"] == "complete" and (
        manifest["html"]["truncated"] or any(item["state"] != "saved" for item in manifest["media"])
    ):
        raise ValueError("false_complete")
    if {name for name in members if name.startswith(parent + "/")} != allowed:
        raise ValueError("unlisted_capture_object")
    return manifest, len(records)


def _publish(db, members, refs, *, first_snapshot=False):
    data = pack(members)
    key = digest(refs[0].encode()) if first_snapshot else digest(data)
    row, new = _reserve(db, key)
    file_id = row["file_id"]
    if not first_snapshot:
        # Reserve the complete, immutable migration group before its HTTP write.
        # A retry with a different batch size can reconstruct this exact group.
        _index_entries(db, key, members, refs)
    # After an ambiguous HTTP result, an earlier observation may already be on
    # Drive. Its verified bytes win, even if the original page has since changed.
    remote = None
    if not new:
        try:
            remote = drive_store.get_bundle(file_id, expected_sha256=row.get("sha256"))
        except drive_store.DriveNotFound:
            if row.get("verified_at"):
                raise ValueError("verified_drive_file_missing")
    if remote is None:
        try:
            drive_store.put_bundle(key, data, file_id=file_id)
        except drive_store.DriveError as transfer_error:
            # A concurrent writer may have completed the first snapshot.
            if not first_snapshot:
                raise
            try:
                remote = drive_store.get_bundle(file_id)
            except drive_store.DriveNotFound:
                raise transfer_error
        if remote is None:
            remote = drive_store.get_bundle(file_id, expected_sha256=digest(data))
    remote_hash = digest(remote)
    if not first_snapshot and remote_hash != key:
        raise ValueError("migration_remote_hash_mismatch")
    decoded = unpack(remote)
    if first_snapshot:
        manifest_ref = refs[0]
        check_manifest(manifest_ref, decoded)
        body_ref = str(PurePosixPath(manifest_ref).with_name("body.txt"))
        refs = [manifest_ref, body_ref] if body_ref in decoded else [manifest_ref]
    else:
        if decoded != members:
            raise ValueError("migration_remote_object_mismatch")
        for ref in refs:
            if ref.endswith("/manifest.json"):
                check_manifest(ref, decoded)
    _index_verified(db, key, remote, decoded, refs)
    return decoded


def _index_verified(db, key, remote, decoded, refs):
    _index_entries(db, key, decoded, refs)
    db.table("capture_bundles").update({
        "sha256": digest(remote), "size_bytes": len(remote),
        "verified_at": datetime.now(timezone.utc).isoformat(),
    }).eq("id", key).is_("verified_at", "null").execute()


def _index_entries(db, key, decoded, refs):
    now = datetime.now(timezone.utc).isoformat()
    entries = [{"id": ref, "bundle_id": key, "member": ref, "sha256": digest(decoded[ref]),
                "created_at": now} for ref in refs]
    db.table("capture_bundle_entries").upsert(entries, on_conflict="id",
                                               ignore_duplicates=True).execute()
    # Conflicting logical paths must never direct a prune to another record.
    saved = []
    # Keep PostgREST readback URLs bounded for paths with long version IDs.
    for index in range(0, len(refs), 20):
        saved.extend(db.table("capture_bundle_entries").select("id,sha256,bundle_id").in_(
            "id", refs[index:index + 20]).execute().data)
    if {r["id"]: (r["sha256"], r["bundle_id"]) for r in saved} != {
        e["id"]: (e["sha256"], key) for e in entries
    }:
        raise ValueError("archive_reference_conflict")


def store_snapshot(capture, manifest, objects):
    """Publish first live observation or a distinct, time-specific historical one."""
    from services.preservation import _offline_html
    url_id = digest(capture["source_url"].encode())
    version = "first"
    if manifest.get("provenance"):
        identity = [manifest["provenance"].get(k, "") for k in ("provider", "snapshot_timestamp", "archive_url")]
        version = "recovered-" + digest(json.dumps(identity).encode())
    directory = f"versions/{url_id}/{version}"
    ref = directory + "/manifest.json"
    text = capture.get("body_text") or ""
    offline = _offline_html(manifest, text)
    manifest["offline"] = {"path": "index.html", "sha256": digest(offline), "bytes": len(offline)}
    members = {f"{directory}/{name}": data for name, data in objects.items()}
    members.update({ref: json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2).encode(),
                    directory + "/index.html": offline})
    if text:
        members[directory + "/body.txt"] = text.encode()
    remote = _publish(get_db(), members, [ref], first_snapshot=True)
    return _receipt(ref, remote)


def _receipt(ref, remote):
    original, _ = check_manifest(ref, remote)
    body_ref = str(PurePosixPath(ref).with_name("body.txt"))
    return {"manifest_path": ref, "manifest_sha256": digest(remote[ref]),
            "state": original["state"], "captured_at": original["fetched_at"], "html_sha256": original["html"]["sha256"],
            "media_saved": sum(m["state"] == "saved" for m in original["media"]),
            "media_failed": sum(m["state"] != "saved" for m in original["media"]),
            "truncated": original["html"]["truncated"],
            "body_ref": body_ref if body_ref in remote else None,
            "article_text_sha256": original["article_text_sha256"]}


def find_snapshot(url, db=None):
    """Recover the reserved first Drive capture if a DB update was interrupted."""
    db = db if db is not None else get_db()
    directory = "versions/" + digest(url.encode()) + "/first"
    ref = directory + "/manifest.json"
    key = digest(ref.encode())
    row = _row(db, "capture_bundles", key)
    if not row:
        return None
    try:
        remote = drive_store.get_bundle(row["file_id"], expected_sha256=row.get("sha256"))
    except drive_store.DriveNotFound:
        if row.get("verified_at"):
            raise ValueError("verified_drive_file_missing")
        return None
    decoded = unpack(remote)
    receipt = _receipt(ref, decoded)
    refs = [ref] + ([receipt["body_ref"]] if receipt["body_ref"] else [])
    _index_verified(db, key, remote, decoded, refs)
    return receipt


class ReferenceMissing(ValueError):
    """The legacy local version has not yet been indexed in Drive."""


def read_members(db, ref):
    entry = _row(db, "capture_bundle_entries", ref)
    if not entry:
        raise ReferenceMissing("remote_capture_reference_missing")
    bundle = _row(db, "capture_bundles", entry["bundle_id"])
    if not bundle or not bundle.get("verified_at") or not bundle.get("sha256"):
        raise ReferenceMissing("unverified_capture_bundle")
    data = drive_store.get_bundle(bundle["file_id"], expected_sha256=bundle["sha256"])
    members = unpack(data)
    if digest(members[entry["member"]]) != entry["sha256"]:
        raise ValueError("capture_reference_hash_mismatch")
    return members


def load_body(row, db=None):
    if row.get("body_text") is not None:
        return row["body_text"]
    ref = row.get("body_ref")
    if not ref:
        return ""
    return read_members(db if db is not None else get_db(), ref)[ref].decode("utf-8")


def remote_report(ref, expected=None, *, db=None, output=None):
    """Verify in memory; user-requested exports go only to a new directory."""
    members = read_members(db if db is not None else get_db(), ref)
    if expected and digest(members[ref]) != expected:
        raise ValueError("capture_reference_hash_mismatch")
    if ref.endswith("/manifest.json"):
        manifest, checked = check_manifest(ref, members, expected)
        state = manifest["state"]
    elif ref.endswith("/body.txt"):
        members[ref].decode("utf-8")
        adjacent = str(PurePosixPath(ref).with_name("manifest.json"))
        if adjacent in members:
            check_manifest(adjacent, members)
        state, checked = "text", 1
    else:
        raise ValueError("unknown_capture_reference")
    if output is not None:
        # archive member names are checked before any file creation
        parent = PurePosixPath(ref).parent
        selected = {PurePosixPath(n).name: b for n, b in members.items()
                    if PurePosixPath(n).parent == parent}
        from services.preservation import _write_file
        from services.preservation import CAPTURE_ROOT
        destination = Path(output)
        if destination.resolve().is_relative_to(CAPTURE_ROOT.resolve()):
            raise ValueError("export_destination_inside_capture_store")
        destination.mkdir(mode=0o700, parents=False, exist_ok=False)
        for name, value in selected.items():
            _write_file(destination / name, value)
    return {"valid": True, "storage": "drive", "state": state, "objects_verified": checked, "errors": [],
            "manifest_sha256": digest(members[ref])}
