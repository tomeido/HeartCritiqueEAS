"""Private Google Drive binary storage used by the collector and migration worker.

All writers share CAPTURE_DRIVE_STATE_DIR on the data volume. Its SQLite ledger
contains only IDs and byte counts. A reservation survives a killed upload and
counts toward the project cap until Drive confirms it or its session expires.
"""
from __future__ import annotations

import fcntl
import hashlib
import io
import json
import logging
import os
import re
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

import httpx

_API = "https://www.googleapis.com/drive/v3"
_UPLOAD = "https://www.googleapis.com/upload/drive/v3/files"
_SCOPE = "https://www.googleapis.com/auth/drive.file"
_FOLDER = "application/vnd.google-apps.folder"
_BUNDLE_MIME_TYPES = frozenset(("application/octet-stream", "application/zip",
                               "application/x-zip", "application/x-zip-compressed"))
_FOLDER_NAME = "HeartCritiqueEAS Archive"
_ID = re.compile(r"[A-Za-z0-9_-]{1,256}\Z")
_FIELDS = "id,parents,ownedByMe,shared,permissions(type,role),mimeType,trashed,appProperties,size,sha256Checksum,createdTime"
MAX_BUNDLE_BYTES = 32 * 1024 * 1024
_PROJECT_MAX = 1_000_000_000_000
_CHUNK = 4 * 1024 * 1024
_lock = threading.Lock()
_token_lock = threading.Lock()
_token = ("", "", 0.0)  # credential fingerprint, token, expiry (monotonic)
_status: dict = {}


class _HideUploadSession(logging.Filter):
    def filter(self, record):
        # httpx includes the sensitive resumable session URI in its INFO log.
        return not any(getattr(arg, "path", "").startswith("/upload/drive/")
                       for arg in (record.args if isinstance(record.args, tuple) else ()))


logging.getLogger("httpx").addFilter(_HideUploadSession())


class DriveError(OSError):
    """A retryable or configuration failure with a safe-to-display error code."""


class DriveNotFound(DriveError):
    """Drive returned 404 for a requested archive object."""


def configured() -> bool:
    backend = os.environ.get("CAPTURE_BACKEND", "local").strip().lower()
    if backend not in ("drive", "local"):
        raise DriveError("invalid_capture_backend")
    return backend == "drive"


def _limit() -> int:
    try:
        value = int(os.environ.get("CAPTURE_DRIVE_LIMIT_BYTES", str(_PROJECT_MAX)))
    except ValueError:
        raise DriveError("invalid_drive_limit") from None
    if not 0 < value <= _PROJECT_MAX:
        raise DriveError("invalid_drive_limit")
    return value


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def get_status() -> dict:
    """Snapshot for the public status API; never reads files or calls Drive."""
    try:
        limit = _limit()
    except DriveError:
        limit = None
    try:
        backend = "drive" if configured() else "local"
    except DriveError:
        backend = "invalid"
    with _lock:
        result = {"backend": backend, "ready": False,
                  "used_bytes": None, "reserved_bytes": None, "limit_bytes": limit,
                  "available_bytes": None, "quota_warning": False,
                  "uploaded_bytes_today": None, "checked_at": None, "last_error": "invalid_capture_backend" if backend == "invalid" else None,
                  **(_status if backend == "drive" else {})}
    if result.get("checked_at") and result["checked_at"][:10] != _now()[:10]:
        result["uploaded_bytes_today"] = None
    return result


def _id(value: str) -> str:
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise DriveError("invalid_drive_id")
    return value


def _credentials() -> dict:
    source = os.environ.get("CAPTURE_DRIVE_OAUTH_FILE")
    try:
        raw = os.environ.get("CAPTURE_DRIVE_OAUTH_JSON", "")
        if source and (not raw or Path(source).exists()):
            raw = Path(source).read_text()
        creds = json.loads(raw) if raw else {}
        if not isinstance(creds, dict) or not all(isinstance(creds.get(k), str) and creds[k]
                                                   for k in ("client_id", "client_secret", "refresh_token")):
            raise ValueError()
        scopes = creds.get("scopes")
        if scopes and set(scopes.split() if isinstance(scopes, str) else scopes) != {_SCOPE}:
            raise DriveError("drive_file_scope_required")
        return creds
    except DriveError:
        raise
    except (ValueError, OSError, TypeError):
        raise DriveError("drive_oauth_credentials_required") from None


def _check(response: httpx.Response) -> httpx.Response:
    code = response.status_code
    if 200 <= code < 300:
        return response
    if code == 401:
        global _token
        with _token_lock:
            _token = ("", "", 0)
    if code == 404:
        raise DriveNotFound("drive_file_not_found")
    if code == 403 and response.is_stream_consumed:
        try:
            reasons = [item.get("reason") for item in response.json()["error"]["errors"]]
            if "storageQuotaExceeded" in reasons:
                raise DriveError("drive_account_full")
        except (TypeError, AttributeError, KeyError, ValueError):
            pass
    raise DriveError(f"drive_http_{code}")


def _authorize(client: httpx.Client, creds: dict) -> None:
    global _token
    fingerprint = hashlib.sha256((creds["client_id"] + "\0" + creds["refresh_token"]).encode()).hexdigest()
    with _token_lock:
        previous, token, expiry = _token
        if fingerprint != previous or time.monotonic() >= expiry:
            response = client.post("https://oauth2.googleapis.com/token",
                                   data={k: creds[k] for k in ("client_id", "client_secret", "refresh_token")}
                                   | {"grant_type": "refresh_token"})
            if response.status_code != 200:
                raise DriveError("drive_oauth_refresh_failed")
            value = response.json()
            token = value.get("access_token")
            if not isinstance(token, str) or not token:
                raise DriveError("drive_oauth_refresh_failed")
            if not value.get("scope") and not creds.get("scopes"):
                raise DriveError("drive_file_scope_required")
            if value.get("scope") and set(value["scope"].split()) != {_SCOPE}:
                raise DriveError("drive_file_scope_required")
            _token = (fingerprint, token, time.monotonic() + max(0, int(value.get("expires_in", 3600)) - 60))
    client.headers["Authorization"] = "Bearer " + token


_SCHEMA = """
CREATE TABLE IF NOT EXISTS settings(k TEXT PRIMARY KEY, v TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS receipts(
    id TEXT PRIMARY KEY, root TEXT NOT NULL, size INTEGER NOT NULL,
    day TEXT, reserved_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS receipt_day ON receipts(root,day);
CREATE TABLE IF NOT EXISTS totals(root TEXT PRIMARY KEY, charged INTEGER NOT NULL, stored INTEGER NOT NULL);
CREATE TRIGGER IF NOT EXISTS receipt_insert AFTER INSERT ON receipts BEGIN
    INSERT INTO totals VALUES(NEW.root,NEW.size,CASE WHEN NEW.day IS NULL THEN 0 ELSE NEW.size END)
    ON CONFLICT(root) DO UPDATE SET charged=charged+excluded.charged,stored=stored+excluded.stored;
END;
CREATE TRIGGER IF NOT EXISTS receipt_update AFTER UPDATE OF size,day ON receipts BEGIN
    UPDATE totals SET charged=charged+NEW.size-OLD.size,
        stored=stored+(CASE WHEN NEW.day IS NULL THEN 0 ELSE NEW.size END)
                     -(CASE WHEN OLD.day IS NULL THEN 0 ELSE OLD.size END) WHERE root=NEW.root;
END;
CREATE TRIGGER IF NOT EXISTS receipt_delete AFTER DELETE ON receipts BEGIN
    UPDATE totals SET charged=charged-OLD.size,
        stored=stored-CASE WHEN OLD.day IS NULL THEN 0 ELSE OLD.size END WHERE root=OLD.root;
END;
"""


def _get(db, k: str) -> str | None:
    row = db.execute("SELECT v FROM settings WHERE k=?", (k,)).fetchone()
    return row[0] if row else None


def _set(db, k: str, v: str) -> None:
    db.execute("INSERT INTO settings(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, v))


def _client() -> httpx.Client:
    return httpx.Client(timeout=httpx.Timeout(60.0, connect=10.0), follow_redirects=False)


@contextmanager
def _session():
    try:
        if not configured():
            raise DriveError("drive_backend_not_selected")
        creds = _credentials()
        path = Path(os.environ.get("CAPTURE_DRIVE_STATE_DIR", "data/.capture-drive"))
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
        # One host data volume is mounted by both the app and the migration CLI.
        with (path / "writer.lock").open("ab") as lock, _client() as client:
            fcntl.flock(lock, fcntl.LOCK_EX)
            _authorize(client, creds)
            db = sqlite3.connect(path / "accounting.db", isolation_level=None)
            try:
                db.executescript(_SCHEMA)
                about = _check(client.get(f"{_API}/about", params={
                    "fields": "user(permissionId),storageQuota(limit,usage)"
                })).json()
                owner = (about.get("user") or {}).get("permissionId")
                if not owner:
                    raise DriveError("drive_account_unavailable")
                pinned_owner = _get(db, "owner")
                if pinned_owner and pinned_owner != owner:
                    raise DriveError("drive_account_changed")
                if not pinned_owner:
                    _set(db, "owner", owner)
                quota = about.get("storageQuota")
                if not isinstance(quota, dict) or "usage" not in quota:
                    raise DriveError("drive_quota_unavailable")
                account_free = (max(0, int(quota["limit"]) - int(quota["usage"]))
                                if "limit" in quota else None)
                yield db, client, account_free
            finally:
                db.close()
    except DriveNotFound:
        raise
    except (httpx.HTTPError, sqlite3.Error, OSError, ValueError, KeyError, TypeError) as exc:
        if isinstance(exc, DriveError):
            error = exc
        elif isinstance(exc, httpx.HTTPError):
            error = DriveError("drive_network_error")
        else:
            error = DriveError("drive_state_or_response_error")
        now = _now()
        with _lock:
            if (_status.get("checked_at") or "")[:10] != now[:10]:
                _status["uploaded_bytes_today"] = None
            _status.update(ready=False, last_error=str(error), checked_at=now)
        raise error from None


def _new_id(client) -> str:
    result = _check(client.get(f"{_API}/files/generateIds", params={"count": 1, "space": "drive"})).json()
    ids = result.get("ids") or []
    if len(ids) != 1:
        raise DriveError("drive_file_id_unavailable")
    return _id(ids[0])


def new_file_id() -> str:
    """Caller persists this before uploading to make retries idempotent."""
    with _session() as (_, client, _):
        return _new_id(client)


def _list_files(client, query: str, fields: str):
    params = {"q": query, "spaces": "drive", "fields": f"nextPageToken,incompleteSearch,files({fields})",
              "pageSize": 1000}
    while True:
        result = _check(client.get(f"{_API}/files", params=params)).json()
        if result.get("incompleteSearch"):
            raise DriveError("drive_listing_incomplete")
        yield from result.get("files", [])
        token = result.get("nextPageToken")
        if not token:
            return
        params["pageToken"] = token


def _meta(client, file_id: str) -> dict:
    return _check(client.get(f"{_API}/files/{_id(file_id)}", params={"fields": _FIELDS})).json()


def _private(item: dict) -> None:
    permissions = item.get("permissions") or []
    owner_only = bool(permissions) and all(
        p.get("role") == "owner" and p.get("type") == "user" for p in permissions)
    if (item.get("trashed") or item.get("ownedByMe") is not True or item.get("shared") is True
            or (permissions and not owner_only) or (item.get("shared") is not False and not owner_only)):
        raise DriveError("drive_item_not_private")


def _folder(db, client, *, root: str | None = None, shard: str = "", create=True) -> str:
    # Pin identity by setting or app-private properties, never a display name.
    role = "archiveRoot" if root is None else "archiveShard-" + shard
    parent = root or "root"
    key = f"folder:{parent}:{role}"
    pinned = os.environ.get("CAPTURE_DRIVE_FOLDER_ID") if root is None else None
    folder_id = pinned or _get(db, key)
    if not folder_id:
        q = (f"trashed=false and '{parent}' in parents and mimeType='{_FOLDER}' and "
             f"appProperties has {{ key='hceasRole' and value='{role}' }}")
        found = list(_list_files(client, q, "id"))
        if len(found) > 1:
            raise DriveError("drive_folder_ambiguous")
        if not found and not create:
            raise DriveNotFound("drive_folder_not_found")
        folder_id = _id(found[0]["id"]) if found else _new_id(client)
        _set(db, key, folder_id)
    try:
        item = _meta(client, folder_id)
    except DriveNotFound:
        if not create:
            raise
        if pinned:
            raise DriveError("drive_configured_folder_missing") from None
        response = client.post(f"{_API}/files", params={"fields": _FIELDS}, json={
            "id": folder_id, "name": _FOLDER_NAME if root is None else shard, "parents": [parent],
            "mimeType": _FOLDER, "appProperties": {"hceasRole": role}})
        item = _meta(client, folder_id) if response.status_code == 409 else _check(response).json()
    _private(item)
    if (item.get("mimeType") != _FOLDER or item.get("appProperties", {}).get("hceasRole") != role
            or (root and item.get("parents") != [root])):
        raise DriveError("drive_folder_mismatch")
    return _id(item["id"])


def _record(db, root: str, file_id: str, size: int, day: str | None) -> None:
    row = db.execute("SELECT root,size,day FROM receipts WHERE id=?", (file_id,)).fetchone()
    if row and (row[0] != root or (row[2] is not None and row[1] != size)):
        raise DriveError("drive_receipt_mismatch")
    if row and not day:
        size = max(size, row[1])  # an earlier session for this ID could still finalize
    db.execute("INSERT INTO receipts VALUES(?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET size=excluded.size,"
               "day=coalesce(receipts.day,excluded.day),reserved_at=excluded.reserved_at",
               (file_id, root, size, day, int(time.time())))


def _reconcile(db, client, root: str) -> None:
    # Use file IDs for deduplication, including items already counted locally.
    # This census initializes a replacement host/DB and picks up out-of-band uploads.
    key = "last-census:" + root
    now = int(time.time())
    if now - int(_get(db, key) or 0) < 86400:
        return
    q = f"appProperties has {{key='hceasRoot' and value='{root}'}}"
    # Batch SQLite commits so rebuilding a large index does not fsync each row.
    db.execute("BEGIN")
    try:
        for count, item in enumerate(_list_files(client, q, "id,size,createdTime"), start=1):
            _record(db, root, _id(item["id"]), int(item["size"]), item["createdTime"][:10])
            if count % 1000 == 0:
                db.commit()
                db.execute("BEGIN")
        db.commit()
    except BaseException:
        db.rollback()
        raise
    # Confirm missing IDs individually before releasing billed bytes. Trashed
    # files still consume Google storage and are included in the initial query.
    after = ""
    while True:
        stale = db.execute(
            "SELECT id FROM receipts WHERE root=? AND id>? AND "
            "((day IS NOT NULL AND reserved_at<?) OR (day IS NULL AND reserved_at<?)) "
            "ORDER BY id LIMIT 250", (root, after, now-3600, now-8*86400)).fetchall()
        if not stale:
            break
        for (file_id,) in stale:
            try:
                item = _meta(client, file_id)
            except DriveNotFound:
                db.execute("DELETE FROM receipts WHERE id=?", (file_id,))
            else:
                _record(db, root, file_id, int(item["size"]), item["createdTime"][:10])
        after = stale[-1][0]
    _set(db, key, str(now))


def _measure(db, root: str, account_free: int | None) -> dict:
    charged, stored = db.execute("SELECT charged,stored FROM totals WHERE root=?", (root,)).fetchone() or (0, 0)
    limit = _limit()
    avail = max(0, limit - charged)
    if account_free is not None:  # Drive omits limit for unlimited accounts.
        avail = min(avail, account_free)
    now = _now()
    today = db.execute("SELECT coalesce(sum(size),0) FROM receipts WHERE root=? AND day=?",
                       (root, now[:10])).fetchone()[0]
    result = {"used_bytes": stored, "reserved_bytes": charged-stored, "limit_bytes": limit,
              "available_bytes": avail, "quota_warning": charged >= limit * .9,
              "uploaded_bytes_today": today, "checked_at": now, "ready": avail > 0, "last_error": None}
    with _lock:
        # Public status only discloses the project's remaining budget. The
        # account-wide headroom is for the private scheduler/preflight caller.
        _status.update(result, available_bytes=max(0, limit - charged))
    return result


def preflight() -> dict:
    """Authenticate, initialize the private archive and check capacity."""
    with _session() as (db, client, account_free):
        root = _folder(db, client)
        _reconcile(db, client, root)
        result = _measure(db, root, account_free)
        if result["available_bytes"] == 0 and (not result["reserved_bytes"] or account_free == 0):
            raise DriveError("drive_archive_full")
        return {**result, "folder_id": root, "account_free_bytes": account_free}


def _download(client, file_id: str, size: int, expected: str | None) -> bytes:
    if not 0 < size <= MAX_BUNDLE_BYTES:
        raise DriveError("drive_bundle_size_invalid")
    out = io.BytesIO()
    with client.stream("GET", f"{_API}/files/{_id(file_id)}", params={"alt": "media"}) as response:
        _check(response)
        for chunk in response.iter_bytes(65536):
            if out.tell() + len(chunk) > size:
                raise DriveError("drive_bundle_size_mismatch")
            out.write(chunk)
    data = out.getvalue()
    if len(data) != size or (expected and hashlib.sha256(data).hexdigest() != expected):
        raise DriveError("drive_bundle_integrity_error")
    return data


def _verify_item(db, client, root, item, key_hash=None):
    _private(item)
    props = item.get("appProperties", {})
    hashed = props.get("hceasKey", "")
    if (props.get("hceasRoot") != root or not re.fullmatch(r"[a-f0-9]{64}", hashed)
            or (key_hash and hashed != key_hash) or item.get("mimeType") not in _BUNDLE_MIME_TYPES):
        raise DriveError("drive_bundle_identity_mismatch")
    if item.get("parents") != [_folder(db, client, root=root, shard=hashed[:2], create=False)]:
        raise DriveError("drive_bundle_parent_mismatch")


def get_bundle(file_id: str, *, expected_sha256: str | None = None) -> bytes:
    with _session() as (db, client, account_free):
        item = _meta(client, file_id)
        root = _folder(db, client, create=False)
        _verify_item(db, client, root, item)
        reported = item.get("sha256Checksum")
        recorded = item["appProperties"].get("hceasSha256")
        references = {h for h in (expected_sha256, reported, recorded) if h}
        if len(references) != 1:
            raise DriveError("drive_bundle_integrity_error")
        data = _download(client, file_id, int(item["size"]), references.pop())
        # An earlier last-chunk response may have been lost even though Drive
        # kept the object. A verified read resolves that outstanding reservation.
        _reconcile(db, client, root)
        _record(db, root, file_id, len(data), item["createdTime"][:10])
        _measure(db, root, account_free)
        return data


def _session_upload(client, session_url: str, data: bytes) -> None:
    parts = urlsplit(session_url)
    if (parts.scheme != "https" or parts.hostname not in ("www.googleapis.com", "content.googleapis.com")
            or not parts.path.startswith("/upload/drive/")
            or parts.username or parts.password or parts.port not in (None, 443)):
        raise DriveError("drive_invalid_upload_location")
    start = 0
    probes = 0
    probe = False
    while start < len(data):
        end = min(start + _CHUNK, len(data))
        content = b"" if probe else data[start:end]
        byte_range = f"bytes */{len(data)}" if probe else f"bytes {start}-{end-1}/{len(data)}"
        try:
            response = client.put(session_url, headers={"Content-Range": byte_range,
                                                        "Content-Type": "application/octet-stream"},
                                  content=content)
            code = response.status_code
        except httpx.TransportError:
            code = 503
        if code in (429, 500, 502, 503, 504):
            if probes >= 3:
                raise DriveError("drive_upload_interrupted")
            probes += 1
            probe = True
            time.sleep(min(probes, 2))
            continue
        if code in (200, 201, 409):
            return  # metadata readback is authoritative, including conflicts
        if code != 308:
            _check(response)
            raise DriveError("drive_unexpected_upload_status")
        received = response.headers.get("Range")
        match = re.fullmatch(r"bytes=0-(\d+)", received or "")
        if received and not match:
            raise DriveError("drive_invalid_upload_range")
        next_start = int(match[1])+1 if match else 0
        if next_start < start or next_start > end or next_start >= len(data):
            raise DriveError("drive_invalid_upload_range")
        if next_start == start and not probe:
            probes += 1
            if probes >= 3:
                raise DriveError("drive_upload_stalled")
        start, probe = next_start, False


def put_bundle(key: str, data: bytes, *, file_id: str | None = None) -> dict:
    """Upload immutable bytes and verify the remote binary before returning its receipt."""
    if not isinstance(data, bytes) or not 0 < len(data) <= MAX_BUNDLE_BYTES or not key:
        raise DriveError("drive_bundle_size_or_key_invalid")
    digest = hashlib.sha256(data).hexdigest()
    key_hash = hashlib.sha256(key.encode()).hexdigest()
    with _session() as (db, client, account_free):
        root = _folder(db, client)
        _reconcile(db, client, root)
        if file_id is None:
            # Stable across retries even if this low-level convenience path is used.
            k = f"key:{root}:{key_hash}"
            file_id = _get(db, k)
            if not file_id:
                matches = list(_list_files(client,
                               f"appProperties has {{key='hceasRoot' and value='{root}'}} and "
                               f"appProperties has {{key='hceasKey' and value='{key_hash}'}}", "id"))
                if len(matches) > 1:
                    raise DriveError("drive_bundle_ambiguous")
                file_id = matches[0]["id"] if matches else _new_id(client)
                _set(db, k, _id(file_id))
        try:
            item = _meta(client, file_id)
        except DriveNotFound:
            info = _measure(db, root, account_free)
            reserved = db.execute("SELECT size FROM receipts WHERE root=? AND id=? AND day IS NULL",
                                  (root, file_id)).fetchone()
            reserved_size = reserved[0] if reserved else 0
            charged = info["used_bytes"] + info["reserved_bytes"]
            if (charged + max(0, len(data) - reserved_size) > info["limit_bytes"] or
                    (account_free is not None and len(data) > account_free)):
                raise DriveError("drive_archive_full")
            parent = _folder(db, client, root=root, shard=key_hash[:2])
            response = client.post(_UPLOAD, params={"uploadType": "resumable", "fields": _FIELDS},
                                   json={"id": file_id, "name": key_hash + ".bundle", "parents": [parent],
                                         "mimeType": "application/octet-stream",
                                         "appProperties": {"hceasRoot": root, "hceasKey": key_hash, "hceasSha256": digest}},
                                   headers={"X-Upload-Content-Type": "application/octet-stream",
                                            "X-Upload-Content-Length": str(len(data))})
            if response.status_code != 409:
                _check(response)
                _record(db, root, file_id, len(data), None)
                _measure(db, root, account_free)
                _session_upload(client, response.headers["Location"], data)
                if account_free is not None:
                    account_free = max(0, account_free - len(data))
            item = _meta(client, file_id)
        _verify_item(db, client, root, item, key_hash)
        if int(item["size"]) != len(data) or item["appProperties"].get("hceasSha256", digest) != digest:
            raise DriveError("drive_bundle_integrity_error")
        if item.get("sha256Checksum"):
            if item["sha256Checksum"] != digest:
                raise DriveError("drive_bundle_integrity_error")
        else:
            _download(client, file_id, len(data), digest)
        _record(db, root, file_id, len(data), item["createdTime"][:10])
        _measure(db, root, account_free)
        return {"file_id": file_id, "sha256": digest, "size": len(data)}
