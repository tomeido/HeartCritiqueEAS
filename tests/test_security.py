"""SSRF URL 검증 + 레이트리미터 회귀 테스트.

literal IP의 resolver 결과를 fixture로 고정해 실제 DNS 없이 SSRF 판단을 검증한다.
"""

import ipaddress
import socket

import pytest

import services.ratelimit as rl
import services.tracker as tracker


@pytest.fixture
def literal_ip_dns(monkeypatch):
    def resolve(host, port):
        address = ipaddress.ip_address(host)
        family = socket.AF_INET if address.version == 4 else socket.AF_INET6
        sockaddr = (str(address), 0) if address.version == 4 else (str(address), 0, 0, 0)
        return [(family, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", sockaddr)]

    monkeypatch.setattr(tracker.socket, "getaddrinfo", resolve)


def test_ssrf_allows_public_ip(literal_ip_dns):
    # 반환은 (safe, reason, pinned_ip) — DNS rebinding 방어용으로 '연결할 IP'를 핀한다.
    ok, why, ip = tracker._is_safe_url("http://8.8.8.8/path")
    assert ok is True
    assert why == ""
    # 검증한 그 IP 를 그대로 핀해 돌려줘야 호출부가 재resolve 없이 직접 연결한다.
    assert ip == "8.8.8.8"


def test_ssrf_blocks_internal_and_bad_schemes(literal_ip_dns):
    blocked = [
        ("http://127.0.0.1/", "blocked_ip:127.0.0.1"),
        ("http://localhost/", "internal_host"),
        ("http://uploader:3000/up", "internal_host"),
        ("http://10.0.0.1/", "blocked_ip:10.0.0.1"),
        ("http://169.254.169.254/", "blocked_ip:169.254.169.254"),
        ("http://[::1]/", "blocked_ip:::1"),
        ("file:///etc/passwd", "scheme:file"),
        ("ftp://x/", "scheme:ftp"),
        ("javascript:alert(1)", "scheme:javascript"),
    ]
    for url, expected_reason in blocked:
        ok, why, ip = tracker._is_safe_url(url)
        assert ok is False, f"{url} should be blocked"
        # DNS 차단 때문에 dns_fail이 나도 이 테스트가 통과하는 것을 막는다.
        assert why == expected_reason, url
        assert ip == "", f"{url} blocked → no pinned IP"


def test_sliding_window_limiter():
    lim = rl.SlidingWindowLimiter(2, 600)
    assert lim.hit("k")[0] is True
    assert lim.hit("k")[0] is True
    ok, retry = lim.hit("k")
    assert ok is False and retry > 0
    # 다른 키는 독립
    assert lim.hit("other")[0] is True


def test_limiter_max_zero_does_not_crash():
    # max<=0(엔드포인트 차단 설정)에 빈 deque 인덱싱으로 500 나던 회귀 방지.
    lim = rl.SlidingWindowLimiter(0, 600)
    ok, retry = lim.hit("k")
    assert ok is False and retry == 600
    assert lim.peek("k") == (False, 600)


def test_limiter_peek_does_not_consume_slot():
    # peek 은 슬롯을 소비하지 않아야(전역 거절 시 per-IP 헛소비 방지) 한다.
    lim = rl.SlidingWindowLimiter(1, 600)
    assert lim.peek("k")[0] is True
    assert lim.peek("k")[0] is True   # peek 반복해도 여전히 허용
    assert lim.hit("k")[0] is True    # 첫 hit 만 슬롯 소비
    assert lim.hit("k")[0] is False   # 이제 한도 초과
