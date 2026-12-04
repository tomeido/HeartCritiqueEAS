import base64
import hashlib
import io
import json
import stat
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest

from scripts import authorize_capture_drive as auth


@pytest.mark.parametrize("scopes,path,port", [
    (auth.SCOPE, "/callback", 8765),
    (auth.SCOPE, "/", 53682),
    (auth.SCOPE + " another-scope", "/callback", 8765),
])
def test_loopback_pkce_and_least_privilege(monkeypatch, tmp_path, scopes, path, port):
    state = {}

    def show(message, **kwargs):
        if message.startswith("https://"):
            state.update(parse_qs(urlsplit(message).query))

    class Server:
        def __init__(self, address, handler):
            assert address == ("127.0.0.1", port)
            self.server_port = address[1]
            self.handler = handler

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            pass

        def handle_request(self):
            handler = object.__new__(self.handler)
            handler.path = path + "?" + urlencode({"code": "sample", "state": state["state"][0]})
            handler.send_response = handler.send_header = handler.end_headers = lambda *args: None
            handler.wfile = io.BytesIO()
            handler.do_GET()

    def exchange(request, timeout):
        assert request.full_url == "https://oauth2.googleapis.com/token"
        fields = parse_qs(request.data.decode())
        verifier = fields["code_verifier"][0]
        expected = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=")
        assert state["code_challenge"] == [expected.decode()]
        assert state["scope"] == [auth.SCOPE]
        assert fields["redirect_uri"] == state["redirect_uri"]
        assert fields["code"] == ["sample"]
        return io.BytesIO(json.dumps({"refresh_token": "private-token", "scope": scopes}).encode())

    monkeypatch.setattr(auth, "HTTPServer", Server)
    monkeypatch.setattr(auth, "urlopen", exchange)
    monkeypatch.setattr(auth, "print", show, raising=False)
    client = {"client_id": "test-id", "client_secret": "test-secret"}
    if scopes != auth.SCOPE:
        with pytest.raises(ValueError):
            auth.authorize(client, port, callback_path=path)
        return
    creds = auth.authorize(client, port, callback_path=path)
    dest = tmp_path / "private" / "drive-oauth.json"
    auth.save_credentials(dest, creds)
    assert json.loads(dest.read_text())["refresh_token"] == "private-token"
    assert stat.S_IMODE(dest.stat().st_mode) == 0o600


def test_rclone_reconsent_uses_only_custom_drive_file_client(tmp_path):
    path = tmp_path / "rclone.conf"
    path.write_text("[archive]\ntype = drive\nscope = drive.file\n"
                    "client_id = id\nclient_secret = custom%value\ntoken = old-token\n"
                    "[other]\ntype = drive\nscope = drive\n")
    assert auth.rclone_client(path) == {"client_id": "id", "client_secret": "custom%value"}
    path.write_text("[other]\ntype = drive\nscope = drive\n")
    with pytest.raises(ValueError, match="drive.file"):
        auth.rclone_client(path)
