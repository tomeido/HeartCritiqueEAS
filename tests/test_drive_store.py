"""Exercise OAuth and Drive's HTTP contracts with an entirely in-memory provider."""
import hashlib
import json
import re
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest

from services import drive_store as drive


class Google:
    def __init__(self):
        self.items = {}
        self.media = {}
        self.sessions = {}
        self.calls = []
        self.next_id = 0
        self.account_free = 500_000_000
        self.owner = "user123"
        self.omit_sha = False
        self.break_transfer = False
        self.before_upload = None

    def __call__(self, request):
        method, path, params = request.method, request.url.path, request.url.params
        self.calls.append((method, path))
        if "oauth2" in request.url.host:
            assert method == "POST" and b"refresh_token=" in request.content
            return httpx.Response(200, json={"access_token": "test-token", "scope": drive._SCOPE})
        assert request.headers["authorization"] == "Bearer test-token"
        if path.endswith("/about"):
            return httpx.Response(200, json={"user": {"permissionId": self.owner},
                "storageQuota": {"limit": str(self.account_free), "usage": "0"}})
        if path.endswith("/generateIds"):
            self.next_id += 1
            return httpx.Response(200, json={"ids": [f"id{self.next_id}"]})
        if path == "/drive/v3/files" and method == "GET":
            q = params["q"]
            items = [item for item in self.items.values()]
            for k, v in re.findall(r"key='([^']+)' and value='([^']+)'", q):
                items = [item for item in items if item["appProperties"].get(k) == v]
            parent = re.search(r"'([^']+)' in parents", q)
            if parent:
                items = [item for item in items if parent[1] in item["parents"]]
            return httpx.Response(200, json={"files": items})
        if path == "/drive/v3/files" and method == "POST":
            item = self._item(json.loads(request.content))
            self.items[item["id"]] = item
            return httpx.Response(200, json=item)
        if path.startswith("/drive/v3/files/") and method == "GET":
            file_id = path.rsplit("/", 1)[-1]
            if file_id not in self.items:
                return httpx.Response(404)
            if params.get("alt") == "media":
                return httpx.Response(200, content=self.media[file_id])
            return httpx.Response(200, json=self.items[file_id])
        if path == "/upload/drive/v3/files" and method == "POST":
            item = self._item(json.loads(request.content))
            if self.before_upload:
                return self.before_upload(item)
            file_id = item["id"]
            self.sessions[file_id] = (item, bytearray())
            return httpx.Response(200, headers={"Location": f"https://www.googleapis.com/upload/drive/{file_id}"})
        if method == "PUT":
            file_id = path.rsplit("/", 1)[-1]
            item, contents = self.sessions[file_id]
            byte_range = request.headers["Content-Range"]
            total = int(byte_range.split("/")[1])
            if not byte_range.startswith("bytes */"):
                start, end = map(int, byte_range.split("/")[0].split(" ")[1].split("-"))
                assert len(contents) == start and end-start+1 == len(request.content)
                if self.break_transfer:
                    self.break_transfer = False
                    contents.extend(request.content[:10])
                    raise httpx.ReadError("lost response", request=request)
                contents.extend(request.content)
            if len(contents) < total:
                headers = {"Range": f"bytes=0-{len(contents)-1}"} if contents else {}
                return httpx.Response(308, headers=headers)
            self.save(item, bytes(contents))
            return httpx.Response(200, json=item)
        raise AssertionError((method, path))

    def save(self, item, data):
        item["size"] = str(len(data))
        if not self.omit_sha:
            item["sha256Checksum"] = hashlib.sha256(data).hexdigest()
        self.media[item["id"]] = data
        self.items[item["id"]] = item

    def _item(self, meta):
        return {**meta, "shared": False, "ownedByMe": True, "trashed": False,
                "permissions": [{"role": "owner", "type": "user"}], "createdTime": drive._now()}


@pytest.fixture
def google(tmp_path, monkeypatch):
    g = Google()
    monkeypatch.setenv("CAPTURE_BACKEND", "drive")
    monkeypatch.setenv("CAPTURE_DRIVE_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("CAPTURE_DRIVE_OAUTH_JSON", json.dumps({
        "client_id": "test-client", "client_secret": "test-secret", "refresh_token": "test-refresh",
        "scopes": [drive._SCOPE]}))
    monkeypatch.delenv("CAPTURE_DRIVE_FOLDER_ID", raising=False)
    monkeypatch.delenv("CAPTURE_DRIVE_OAUTH_FILE", raising=False)
    monkeypatch.delenv("CAPTURE_DRIVE_LIMIT_BYTES", raising=False)
    monkeypatch.setattr(drive, "_status", {})
    monkeypatch.setattr(drive, "_token", ("", "", 0))
    monkeypatch.setattr(drive, "_client", lambda: httpx.Client(transport=httpx.MockTransport(g)))
    monkeypatch.setattr(drive.time, "sleep", lambda seconds: None)
    return g


def test_private_resumable_upload_and_fixed_id_retry(google, monkeypatch):
    assert drive.get_status()["used_bytes"] is None and not google.calls
    file_id = drive.new_file_id()
    google.break_transfer = True
    monkeypatch.setattr(drive, "_CHUNK", 32)
    data = bytes(range(96))
    r = drive.put_bundle("capture/1", data, file_id=file_id)
    assert r == {"file_id": file_id, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    assert drive.put_bundle("capture/1", data, file_id=file_id) == r
    assert drive.get_bundle(file_id, expected_sha256=r["sha256"]) == data
    assert len(google.media) == 1
    assert ("PUT", "/upload/drive/" + file_id) in google.calls
    assert google.calls.count(("POST", "/upload/drive/v3/files")) == 1
    assert drive.get_status()["uploaded_bytes_today"] == len(data)
    assert drive.get_status()["used_bytes"] == len(data)
    # Separate process/restart: on-disk counters survive and status stays read-only.
    monkeypatch.setattr(drive, "_status", {})
    assert drive.preflight()["uploaded_bytes_today"] == len(data)
    assert "test-token" not in json.dumps(drive.get_status())


def test_private_root_required_and_wrong_account_stopped_before_writes(google):
    root = drive.preflight()["folder_id"]
    google.items[root]["permissions"].append({"type": "anyone", "role": "reader"})
    with pytest.raises(drive.DriveError, match="not_private"):
        drive.put_bundle("x", b"secret")
    assert not google.sessions
    google.owner = "changed"
    with pytest.raises(drive.DriveError, match="account_changed"):
        drive.preflight()


def test_drive_zip_mime_detection_reuses_verified_file(google):
    file_id = drive.new_file_id()
    payload = b"private archive bytes"

    def completed_upload(item):
        # Drive may recognize the ZIP signature and report application/x-zip
        # even when the resumable upload requested application/octet-stream.
        item["mimeType"] = "application/x-zip"
        google.save(item, payload)
        return httpx.Response(409)

    google.before_upload = completed_upload
    receipt = drive.put_bundle("migrate", payload, file_id=file_id)
    assert drive.get_bundle(file_id, expected_sha256=receipt["sha256"]) == payload
    assert drive.put_bundle("migrate", payload, file_id=file_id) == receipt
    assert len(google.media) == 1


def test_parallel_quota_check_and_missing_drive_checksum_readback(google, monkeypatch):
    monkeypatch.setenv("CAPTURE_DRIVE_LIMIT_BYTES", "15")
    google.omit_sha = True
    def store(key):
        try:
            return drive.put_bundle(key, b"0123456789")
        except drive.DriveError as exc:
            return str(exc)
    with ThreadPoolExecutor(2) as ex:
        results = list(ex.map(store, ["a", "b"]))
    assert sum(isinstance(r, dict) for r in results) == 1
    assert "drive_archive_full" in results
    assert len(google.media) == 1
    assert drive.preflight()["available_bytes"] == 5
    google.account_free = 3
    with pytest.raises(drive.DriveError, match="full"):
        drive.put_bundle("c", b"1234")
    file_id = next(iter(google.media))
    google.media[file_id] = b"X"*10
    with pytest.raises(drive.DriveError, match="integrity"):
        drive.get_bundle(file_id, expected_sha256=hashlib.sha256(b"0123456789").hexdigest())


def test_remote_named_file_conflict_must_match_key_and_bytes(google):
    file_id = drive.new_file_id()
    def conflict(item):
        google.save(item, b"wrong")
        return httpx.Response(409)
    google.before_upload = conflict
    with pytest.raises(drive.DriveError, match="integrity"):
        drive.put_bundle("a", b"right", file_id=file_id)
    with pytest.raises(drive.DriveError, match="identity"):
        drive.put_bundle("b", b"wrong", file_id=file_id)


def test_new_ledger_rebuilds_existing_remote_usage(google, monkeypatch, tmp_path):
    drive.put_bundle("old", b"a"*15)
    monkeypatch.setenv("CAPTURE_DRIVE_STATE_DIR", str(tmp_path/"newstate"))
    monkeypatch.setenv("CAPTURE_DRIVE_LIMIT_BYTES", "16")
    assert drive.preflight()["used_bytes"] == 15
    assert drive.get_status()["quota_warning"]
    with pytest.raises(drive.DriveError, match="full"):
        drive.put_bundle("new", b"bb")
    assert drive.put_bundle("old", b"a"*15)["size"] == 15


def test_no_remote_io_or_local_fallback_without_credentials(google, monkeypatch):
    monkeypatch.delenv("CAPTURE_DRIVE_OAUTH_JSON")
    with pytest.raises(drive.DriveError, match="credentials_required"):
        drive.preflight()
    assert not google.calls
    assert drive.get_status()["last_error"] == "drive_oauth_credentials_required"


def test_get_missing_id_is_distinct_for_reconciliation(google):
    drive.preflight()
    with pytest.raises(drive.DriveNotFound):
        drive.get_bundle("missing")
    assert drive.get_status()["ready"]


def test_session_target_is_validated_before_sending_bytes(google):
    google.before_upload = lambda item: httpx.Response(200, headers={"Location": "https://invalid.test/anything"})
    with pytest.raises(drive.DriveError, match="invalid_upload_location"):
        drive.put_bundle("a", b"private")
    assert not any(m == "PUT" for m, _ in google.calls)


def test_bounded_download_and_remote_privacy(google):
    r = drive.put_bundle("x", b"small")
    item = google.items[r["file_id"]]
    item["size"] = str(2*drive.MAX_BUNDLE_BYTES)
    with pytest.raises(drive.DriveError, match="size_invalid"):
        drive.get_bundle(r["file_id"])
    item["shared"] = True
    with pytest.raises(drive.DriveError, match="not_private"):
        drive.get_bundle(r["file_id"])


def test_quota_reconciles_permanent_deletion_and_still_counts_trash(google, monkeypatch):
    a = drive.put_bundle("a", b"a"*3)
    b = drive.put_bundle("b", b"b"*4)
    root = drive.preflight()["folder_id"]
    google.items[b["file_id"]]["trashed"] = True
    del google.items[a["file_id"]]
    monkeypatch.setattr(drive.time, "time", lambda: 99_000_000_000)
    assert drive.preflight()["folder_id"] == root
    assert drive.get_status()["used_bytes"] == 4


def test_unknown_backend_fails_closed(google, monkeypatch):
    monkeypatch.setenv("CAPTURE_BACKEND", "drvie")
    with pytest.raises(drive.DriveError, match="invalid_capture_backend"):
        drive.configured()
    assert drive.get_status()["backend"] == "invalid"
    assert not google.calls


def test_retry_has_remaining_account_capacity_and_can_change_uncommitted_size(google):
    google.before_upload = lambda item: httpx.Response(200, headers={"Location": "https://invalid.test/anything"})
    file_id = drive.new_file_id()
    with pytest.raises(drive.DriveError, match="invalid_upload_location"):
        drive.put_bundle("retry", b"older", file_id=file_id)
    google.before_upload = None
    google.account_free = 2
    with pytest.raises(drive.DriveError, match="full"):
        drive.put_bundle("retry", b"new", file_id=file_id)
    google.account_free = 100
    assert drive.put_bundle("retry", b"new", file_id=file_id)["size"] == 3
    assert drive.get_status()["used_bytes"] == 3 and drive.get_status()["reserved_bytes"] == 0


def test_public_status_does_not_disclose_account_headroom(google):
    google.account_free = 123
    assert drive.preflight()["available_bytes"] == 123
    assert drive.get_status()["available_bytes"] == drive._PROJECT_MAX
    assert "account_free_bytes" not in drive.get_status()


def test_lost_commit_response_recovered_by_durable_file_id(google):
    file_id = drive.new_file_id()
    google.omit_sha = True
    # Simulate Drive having committed but lost client response (separate process
    # will resume from a durable file ID, without its original payload).
    def ambiguous(item):
        google.save(item, b"body")
        return httpx.Response(503)
    google.before_upload = ambiguous
    with pytest.raises(drive.DriveError, match="http_503"):
        drive.put_bundle("a", b"body", file_id=file_id)
    assert drive.get_bundle(file_id) == b"body"
    assert drive.get_status()["used_bytes"] == 4
