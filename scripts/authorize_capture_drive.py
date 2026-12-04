"""Authorize the unattended archive writer once using a desktop OAuth client."""

import argparse
import base64
import configparser
import hashlib
import hmac
import json
import os
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import secrets
import sys
import tempfile
import time
from urllib.error import URLError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import Request, urlopen


CONFIG = Path.home() / ".config/heartcritique"
SCOPE = "https://www.googleapis.com/auth/drive.file"


def rclone_client(path):
    config = configparser.ConfigParser(interpolation=None)
    try:
        with path.open() as source:
            config.read_file(source)
    except configparser.Error:
        raise ValueError("rclone 설정은 암호화하지 않은 INI 파일이어야 합니다.") from None
    remotes = [config[name] for name in config.sections()
               if config[name].get("type") == "drive" and config[name].get("scope") == "drive.file"]
    if len(remotes) != 1:
        raise ValueError("rclone 설정에 drive.file 범위의 Google Drive 연결이 하나 있어야 합니다.")
    remote = remotes[0]
    return {key: remote.get(key) for key in ("client_id", "client_secret")}


def authorize(client, port, *, callback_path="/callback"):
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(32)
    result = {}

    class Callback(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass  # The query string contains a single-use authorization code.

        def do_GET(self):
            url = urlsplit(self.path)
            query = parse_qs(url.query)
            if url.path != callback_path or not hmac.compare_digest(query.get("state", [""])[0].encode(), state.encode()):
                self.send_error(400, "Invalid callback")
                return
            code = query.get("code", [""])[0]
            if code:
                result["code"] = code
            else:
                result["error"] = True
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write("Return to the terminal to see the authorization result.".encode())

    with HTTPServer(("127.0.0.1", port), Callback) as server:
        redirect = f"http://127.0.0.1:{server.server_port}{callback_path}"
        query = urlencode({"client_id": client["client_id"], "redirect_uri": redirect,
                           "response_type": "code", "scope": SCOPE, "access_type": "offline",
                           "prompt": "consent", "state": state, "code_challenge": challenge,
                           "code_challenge_method": "S256"})
        print("보존에 사용할 Google 계정으로 아래 주소를 여세요.", flush=True)
        print("https://accounts.google.com/o/oauth2/v2/auth?" + query, flush=True)
        deadline = time.monotonic() + 300
        server.timeout = 1
        while not result and time.monotonic() < deadline:
            server.handle_request()
    if "code" not in result:
        raise ValueError("Google 동의가 취소되었거나 5분이 지났습니다.")
    payload = urlencode({"client_id": client["client_id"], "client_secret": client["client_secret"],
                         "redirect_uri": redirect, "code": result["code"],
                         "code_verifier": verifier, "grant_type": "authorization_code"}).encode()
    request = Request("https://oauth2.googleapis.com/token", data=payload, method="POST")
    with urlopen(request, timeout=30) as response:
        token = json.load(response)
    if not token.get("refresh_token") or set(token.get("scope", "").split()) != {SCOPE}:
        raise ValueError("Google Drive 파일 접근 및 오프라인 동의가 필요합니다.")
    return {"type": "authorized_user", "client_id": client["client_id"],
            "client_secret": client["client_secret"], "refresh_token": token["refresh_token"],
            "scopes": [SCOPE]}


def save_credentials(path, value):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as temp:
        name = temp.name
        try:
            json.dump(value, temp)
            temp.flush()
            os.fsync(temp.fileno())
            os.replace(name, path)
        finally:
            Path(name).unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--client", type=Path, help="Google desktop OAuth client JSON")
    source.add_argument("--rclone-config", type=Path, help="Reuse the custom Google OAuth client from rclone.conf")
    parser.add_argument("--output", type=Path, default=CONFIG / "drive-oauth.json")
    parser.add_argument("--port", type=int, help="Loopback port (8765, or 53682 for rclone)")
    args = parser.parse_args()
    client_path = args.rclone_config or args.client or CONFIG / "drive-client.json"
    if args.output.resolve() == client_path.resolve():
        parser.error("출력 파일은 OAuth 클라이언트 설정과 다른 경로를 지정하세요.")
    try:
        client = (rclone_client(client_path) if args.rclone_config
                  else json.loads(client_path.read_text())["installed"])
        if not client.get("client_id") or not client.get("client_secret"):
            raise ValueError("사용자 지정 OAuth 클라이언트 ID와 시크릿이 필요합니다.")
        port = args.port if args.port is not None else (53682 if args.rclone_config else 8765)
        path = "/" if args.rclone_config else "/callback"
        save_credentials(args.output, authorize(client, port, callback_path=path))
    except ValueError as exc:
        message = str(exc) if type(exc) is ValueError else "클라이언트 설정 형식을 확인하세요."
        print(f"Drive 인증 실패. {message}", file=sys.stderr)
        return 1
    except (OSError, URLError, KeyError) as exc:
        print(f"Drive 인증 실패 ({type(exc).__name__}). 클라이언트 파일, 계정 동의, 네트워크를 확인하세요.", file=sys.stderr)
        return 1
    print(f"서버 인증 파일을 저장했습니다. {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
