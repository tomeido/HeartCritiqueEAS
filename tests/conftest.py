"""테스트 공통 설정.

services/* 의 일부 순수 로직은 의존성(supabase, httpx)이 없을 때 가벼운 stub 으로
테스트할 수 있다. 전체 CI 는 실제 패키지를 설치하고 native/Turso 를 필수 검증한다.
DB 를 실제로 건드리는 함수는 각 테스트에서 monkeypatch 로 격리한다.
"""

import importlib
import os
import socket
import sys
import tempfile
import types
from pathlib import Path

# 수집 중 main.py도 import되므로 fixture 실행보다 먼저 격리한다.
# setdefault는 개발자의 DB/인증 설정을 남기므로 테스트용 값으로 덮어쓴다.
# NATIVE_TEXT_ENABLED와 LOCAL_DB_ENGINE은 명시적 백엔드 검증을 위해 보존한다.
_capture_directory = tempfile.TemporaryDirectory(prefix="hc-pytest-")
os.environ.update({
    "PYTHON_DOTENV_DISABLED": "1",
    "DB_BACKEND": "local",
    "LOCAL_DB_PATH": ":memory:",
    "WITNESS_DB_PATH": ":memory:",
    "CAPTURE_ROOT": _capture_directory.name,
    "CAPTURE_ROTATE_OLDEST": "false",
    "COLLECTOR_WIDE_CAPTURE": "false",
    "COLLECTOR_REVISIT_BATCH": "0",
    "PUBLIC_BASE_URL": "",
    "GUEST_TOKEN_SECRET": "unit-test-guest-secret",
    "SUPABASE_URL": "http://test",
    "SUPABASE_SERVICE_ROLE_KEY": "test",
    "SUPABASE_ANON_KEY": "test",
    "AGENT_PRIVATE_KEY": "",
    "IA_ACCESS_KEY": "",
    "IA_SECRET_KEY": "",
    "PROXY_FETCH_API_KEY": "",
    "TRACKER_ENABLED": "false",
    "STORY_CLEANUP_ENABLED": "false",
    "COLLECTOR_ENABLED": "false",
    "PUBLISHER_ENABLED": "false",
    "COLLECTOR_ORIGINALS_ONLY": "false",
    "WAYBACK_ENABLED": "false",
    "PROXY_FETCH_ENABLED": "false",
})

import pytest

# 레포 루트를 import 경로에 추가
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# ── 외부 의존성 stub (실제 패키지가 없을 때만) ────────────────────────────────
if "httpx" not in sys.modules:
    try:
        import httpx  # noqa: F401
    except Exception:
        httpx = types.ModuleType("httpx")

        class _AsyncClient:
            def __init__(self, *a, **k):
                pass

        httpx.AsyncClient = _AsyncClient
        httpx.Client = _AsyncClient
        httpx.TimeoutException = type("TimeoutException", (Exception,), {})
        # services/db.py 가 모듈 레벨에서 참조하는 심볼들(리트라이 전송 계층).
        httpx.RemoteProtocolError = type("RemoteProtocolError", (Exception,), {})
        httpx.ReadError = type("ReadError", (Exception,), {})
        httpx.WriteError = type("WriteError", (Exception,), {})
        httpx.BaseTransport = type("BaseTransport", (), {})
        httpx.HTTPTransport = type("HTTPTransport", (), {"__init__": lambda self, *a, **k: None})
        httpx.Limits = type("Limits", (), {"__init__": lambda self, *a, **k: None})
        httpx.Request = type("Request", (), {})
        httpx.Response = type("Response", (), {})
        httpx.URL = str
        sys.modules["httpx"] = httpx

if "supabase" not in sys.modules:
    try:
        import supabase  # noqa: F401
    except Exception:
        supabase = types.ModuleType("supabase")
        supabase.create_client = lambda *a, **k: None
        supabase.Client = object
        sys.modules["supabase"] = supabase


def pytest_addoption(parser):
    parser.addoption(
        "--require-native-backends",
        action="store_true",
        help="hc_native/Turso 실사용을 필수로 검사하고 건너뛴 테스트가 있으면 실패",
    )


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_collection(session):
    """Apply the default network guard while test modules are imported too."""
    config = session.config
    if not config.getoption("--disable-socket") or config.getoption("--force-enable-socket"):
        return (yield)

    from pytest_socket import disable_socket

    # pytest-socket normally guards only each test's setup/run/teardown.
    # Keep collection scoped so --collect-only, collection errors and embedded
    # pytest.main() calls restore the caller's original socket functions.
    originals = socket.socket, socket.getaddrinfo, socket.gethostbyname
    try:
        disable_socket(allow_unix_socket=config.getoption("--allow-unix-socket"))
        return (yield)
    finally:
        socket.socket, socket.getaddrinfo, socket.gethostbyname = originals


def pytest_sessionstart(session):
    if not session.config.getoption("--require-native-backends"):
        return
    # 패키지 설치 여부뿐 아니라 로드 오류와 앱의 조용한 폴백도 CI 실패로 만든다.
    for name in ("hc_native", "turso"):
        try:
            importlib.import_module(name)
        except Exception as exc:
            raise pytest.UsageError(
                f"--require-native-backends: {name} import failed ({type(exc).__name__})"
            ) from exc

    from services import localdb, tracker

    if not tracker._TEXT_PIPELINE.native:
        raise pytest.UsageError(
            "--require-native-backends: tracker is using the Python text fallback"
        )
    if localdb.resolve_engine("turso") != "turso":
        raise pytest.UsageError(
            "--require-native-backends: Turso resolved to the SQLite fallback"
        )
    session.config.pluginmanager.register(_RejectSkippedTests(), "required-backend-skips")


class _RejectSkippedTests:
    """필수 lane 에서는 테스트/모듈 건너뛰기로 성공을 보고할 수 없다."""

    def __init__(self):
        self.skipped = 0

    def pytest_runtest_logreport(self, report):
        if report.skipped:
            self.skipped += 1

    pytest_collectreport = pytest_runtest_logreport

    def pytest_sessionfinish(self, session, exitstatus):
        if self.skipped and exitstatus == pytest.ExitCode.OK:
            session.exitstatus = pytest.ExitCode.TESTS_FAILED

    def pytest_terminal_summary(self, terminalreporter):
        if self.skipped:
            terminalreporter.write_line(
                "--require-native-backends: skipped tests are not allowed", red=True
            )
