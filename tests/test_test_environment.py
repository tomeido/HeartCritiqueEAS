"""일반 pytest도 수집 전에 개발자의 DB·키·dotenv와 분리된다."""

import subprocess
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parent.parent
LAUNCHER = """
import sys
import dotenv.main
import pytest


def forbidden_file_lookup(*args, **kwargs):
    raise AssertionError("test collection must not look for credential files")


# 실제 .env를 만들거나 열지 않고 탐색 자체가 생략되는지 확인한다.
dotenv.main.find_dotenv = forbidden_file_lookup


class CollectionProbe:
    def pytest_collection_modifyitems(self, items):
        # 선택한 테스트는 main을 모듈 수준에서 import한다. 이 시점이면 이미
        # 설정 상수가 결정됐으므로 뒤늦은 fixture 격리로는 통과할 수 없다.
        import main
        from app.db.repository import get_repository
        from routers import stories
        from services import crypto, db, llm, localauth, nativetext, proxyfetch, wayback

        assert db.is_local_mode()
        assert not crypto.has_configured_key()
        assert not any((llm.GROQ_API_KEY, llm.TAVILY_API_KEY, llm.GEMINI_API_KEY,
                        wayback.IA_ACCESS_KEY, wayback.IA_SECRET_KEY,
                        proxyfetch.PROXY_FETCH_API_KEY, stories.ADMIN_TOKEN))
        assert not any((main.TRACKER_ENABLED, main.HUNTER_ENABLED,
                        main.CLEANUP_ENABLED, main.COLLECTOR_ENABLED,
                        main.PROMOTER_ENABLED, wayback.WAYBACK_ENABLED,
                        proxyfetch.PROXY_FETCH_ENABLED))
        # 명시적으로 끈 native 경로를 환경 격리가 다시 켜면 안 된다.
        assert not nativetext.NATIVE_TEXT_ENABLED

        import os
        assert os.environ["LOCAL_DB_PATH"] == ":memory:"
        assert os.environ["WITNESS_DB_PATH"] == ":memory:"
        assert os.environ["GUEST_TOKEN_SECRET"] == "unit-test-guest-secret"
        localauth._secret_path = forbidden_file_lookup
        token, user_id = localauth.issue_guest_token()
        assert localauth.verify_guest_token(token) == user_id
        client = db.get_db()
        assert client.path == ":memory:"
        assert db.get_anon_db().auth.get_user(token).user.id == user_id
        repository = get_repository()
        assert repository.path == ":memory:"
        repository.close()
        get_repository.cache_clear()


sys.exit(pytest.main([
    "-q", "-p", "no:cacheprovider",
    "tests/test_share_route.py::test_share_invalid_uuid_redirects_home",
], plugins=[CollectionProbe()]))
"""


@pytest.mark.parametrize("inherited_config", [False, True], ids=["empty-env", "configured-env"])
def test_collection_uses_only_test_environment(inherited_config):
    # 부모 환경을 복사하지 않는다. 덮어쓰기 회귀에도 실제 키·경로는 전달되지 않는다.
    env = {"NATIVE_TEXT_ENABLED": "false"}
    if inherited_config:
        env.update({
            "PYTHON_DOTENV_DISABLED": "false",
            "DB_BACKEND": "supabase",
            "LOCAL_DB_PATH": "/fixture-must-not-open/app.db",
            "WITNESS_DB_PATH": "/fixture-must-not-open/witness.db",
            "GUEST_TOKEN_SECRET": "fixture-inherited-guest-secret",
            "SUPABASE_URL": "https://fixture.invalid",
            "SUPABASE_SERVICE_ROLE_KEY": "fixture-inherited-key",
            "SUPABASE_ANON_KEY": "fixture-inherited-key",
            "AGENT_PRIVATE_KEY": "fixture-not-a-signing-key",
            "GROQ_API_KEY": "fixture-inherited-key",
            "TAVILY_API_KEY": "fixture-inherited-key",
            "GEMINI_API_KEY": "fixture-inherited-key",
            "IA_ACCESS_KEY": "fixture-inherited-key",
            "IA_SECRET_KEY": "fixture-inherited-key",
            "PROXY_FETCH_API_KEY": "fixture-inherited-key",
            "ADMIN_TOKEN": "fixture-inherited-key",
            "TRACKER_ENABLED": "true",
            "AUTO_HUNT_ENABLED": "true",
            "STORY_CLEANUP_ENABLED": "true",
            "COLLECTOR_ENABLED": "true",
            "PROMOTER_ENABLED": "true",
            "WAYBACK_ENABLED": "true",
            "PROXY_FETCH_ENABLED": "true",
        })
    result = subprocess.run(
        [sys.executable, "-c", LAUNCHER],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        timeout=30,
    )
    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert "1 passed" in output, output
