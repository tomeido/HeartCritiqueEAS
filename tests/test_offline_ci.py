"""pytest 기본 설정은 외부 네트워크를 차단하고 로컬 비동기 실행을 허용한다."""

import asyncio
import socket
import subprocess
import sys
from pathlib import Path

import pytest
from pytest_socket import SocketBlockedError


@pytest.mark.parametrize("family", [socket.AF_INET, socket.AF_INET6], ids=["ipv4", "ipv6"])
@pytest.mark.parametrize("kind", [socket.SOCK_STREAM, socket.SOCK_DGRAM], ids=["tcp", "udp"])
def test_network_sockets_are_blocked_by_default(family, kind):
    # fixture/marker로 차단을 강제하지 않아 기본 설정 누락도 회귀로 잡는다.
    # connect/send 없이 생성만 검사하고, 차단이 풀려도 소켓을 닫는다.
    with pytest.warns(UserWarning, match=r"A test tried to use socket\.socket"):
        with pytest.raises(SocketBlockedError):
            with socket.socket(family, kind):
                pass


def test_address_resolution_is_blocked_by_default():
    # 숫자 주소와 AI_NUMERICHOST를 사용해 차단 설정이 없어도 DNS 조회하지 않는다.
    with pytest.warns(UserWarning, match=r"A test tried to use socket\.getaddrinfo"):
        with pytest.raises(SocketBlockedError):
            socket.getaddrinfo("127.0.0.1", 443, flags=socket.AI_NUMERICHOST)


def test_asyncio_still_runs_with_network_blocked():
    async def run_local_work():
        loop = asyncio.get_running_loop()
        completed = loop.create_future()
        loop.call_soon(completed.set_result, "ready")
        return await completed

    # asyncio의 내부 Unix socketpair는 허용되어야 한다.
    assert asyncio.run(run_local_work()) == "ready"


COLLECTION_PROBE = """
import asyncio
import socket

import pytest
from pytest_socket import SocketBlockedError


def check_call(call, operation):
    if BLOCKED:
        with pytest.warns(UserWarning, match="A test tried to use socket." + operation):
            with pytest.raises(SocketBlockedError):
                call()
    else:
        call()


def create_socket(family, kind):
    # 허용 상태에서도 생성 후 닫기만 하며 연결/전송하지 않는다.
    with socket.socket(family, kind):
        pass


for family in (socket.AF_INET, socket.AF_INET6):
    for kind in (socket.SOCK_STREAM, socket.SOCK_DGRAM):
        check_call(lambda: create_socket(family, kind), "socket")
check_call(lambda: socket.getaddrinfo(
    "127.0.0.1", 443, flags=socket.AI_NUMERICHOST,
), "getaddrinfo")
check_call(lambda: socket.gethostbyname("127.0.0.1"), "gethostbyname")

# 이 코드는 테스트 함수가 아닌 모듈 수집 중에 실행된다.
with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM):
    pass


async def local_work():
    await asyncio.sleep(0)
    return "ready"


assert asyncio.run(local_work()) == "ready"
if COLLECTION_ERROR:
    raise RuntimeError("fixture: collection failed after network probes")


def test_collection_probe():
    pass
"""


COLLECTION_LAUNCHER = """
import socket
import sys

import pytest
import pytest_socket

scenario, module_path, *options = sys.argv[1:]
if scenario != "run":
    # plugin의 원본과 구분되는 객체도 정확히 복구하는지 검사한다.
    class PriorSocket(socket.socket):
        pass

    original_getaddrinfo = socket.getaddrinfo
    original_gethostbyname = socket.gethostbyname
    socket.socket = PriorSocket
    socket.getaddrinfo = lambda *a, **kw: original_getaddrinfo(*a, **kw)
    socket.gethostbyname = lambda *a, **kw: original_gethostbyname(*a, **kw)

before = (socket.socket, socket.getaddrinfo, socket.gethostbyname)
exit_code = pytest.main([
    "-q", "-p", "no:cacheprovider",
    "tests/test_offline_ci.py::test_asyncio_still_runs_with_network_blocked",
    module_path, *options,
])
assert (socket.socket, socket.getaddrinfo, socket.gethostbyname) == before
print("collection socket state restored")
sys.exit(exit_code)
"""


@pytest.mark.parametrize(
    ("scenario", "options", "blocked", "exit_code", "summary"),
    [
        ("run", [], True, 0, "2 passed"),
        ("collect", ["--collect-only"], True, 0, "2 tests collected"),
        ("error", [], True, 2, "fixture: collection failed after network probes"),
        ("force-enabled", ["--collect-only", "--force-enable-socket"], False, 0,
         "2 tests collected"),
        ("no-defaults", ["--collect-only", "-o", "addopts="], False, 0,
         "2 tests collected"),
    ],
)
def test_collection_network_isolation(
    tmp_path, scenario, options, blocked, exit_code, summary,
):
    module_path = tmp_path / "test_collection_network_probe.py"
    module_path.write_text(
        f"BLOCKED = {blocked!r}\nCOLLECTION_ERROR = {scenario == 'error'!r}\n"
        + COLLECTION_PROBE,
        encoding="utf-8",
    )
    result = subprocess.run(
        [sys.executable, "-c", COLLECTION_LAUNCHER, scenario, str(module_path), *options],
        cwd=Path(__file__).resolve().parent.parent,
        env={},  # 개발자의 키·DB·pytest 옵션을 상속하지 않는다.
        capture_output=True,
        text=True,
        timeout=30,
    )
    output = result.stdout + result.stderr
    assert result.returncode == exit_code, output
    assert summary in output, output
    assert "collection socket state restored" in output, output
