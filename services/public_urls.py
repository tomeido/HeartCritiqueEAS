"""공개 링크에 사용할 사이트 주소와 외부 인용 링크의 최소 형식 검사."""

import os
import re
from urllib.parse import urlsplit

from starlette.requests import Request

_HOST = re.compile(r"(?:[a-zA-Z0-9.-]+|\[[a-fA-F0-9:]+\])(?::[0-9]{1,5})?")


def http_url(value: object) -> str | None:
    """주소를 요청하지 않는다. 링크로 표기할 수 있는 HTTP(S) URL만 허용한다."""
    if not isinstance(value, str) or any(c.isspace() or ord(c) < 32 for c in value):
        return None
    try:
        parts = urlsplit(value)
        if (parts.scheme in ("https", "http") and parts.hostname and parts.username is None
                and "\\" not in parts.netloc and parts.port != 0):
            return value
    except ValueError:
        pass
    return None


def configured_origin() -> str:
    value = os.environ.get("PUBLIC_BASE_URL", "").strip().rstrip("/")
    if not value:
        return ""
    if http_url(value):
        parts = urlsplit(value)
        if _HOST.fullmatch(parts.netloc) and not (parts.path or parts.query or parts.fragment):
            return f"{parts.scheme}://{parts.netloc.lower()}"
    raise ValueError("PUBLIC_BASE_URL에 경로가 없는 http 또는 https 사이트 주소를 설정하세요.")


def public_origin(request: Request) -> str:
    """프록시 배포는 고정 주소를 우선한다. 임의의 X-Forwarded-Host를 인용에 넣지 않는다."""
    site = configured_origin()
    if site:
        return site
    host = request.headers.get("host", "")
    scheme = request.scope["scheme"]
    origin = f"{scheme}://{host}"
    if _HOST.fullmatch(host) and http_url(origin):
        return origin
    return "http://localhost:8000"


def mcp_url(request: Request) -> str | None:
    """실제로 접속을 허용하는 주소만 화면과 에이전트 안내 문서에 게시한다."""
    root = public_origin(request)
    if configured_origin() or urlsplit(root).hostname in {"localhost", "127.0.0.1", "::1"}:
        return root + "/mcp"
    return None
