"""필수 CI 옵션은 의존성 결손·폴백·skip 을 실제 pytest 종료 코드로 드러낸다."""

import subprocess
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parent.parent
LAUNCHER = """
import importlib.abc
import os
import sys

# Each child injects exactly one failure, regardless of the parent's fallback settings.
os.environ["NATIVE_TEXT_ENABLED"] = "true"
os.environ["LOCAL_DB_ENGINE"] = "turso"
scenario, module_name, *extra_tests = sys.argv[1:]
if scenario in ("missing", "broken"):
    class BlockImport(importlib.abc.MetaPathFinder):
        def find_spec(self, fullname, path=None, target=None):
            if fullname == module_name:
                if scenario == "missing":
                    raise ModuleNotFoundError(fullname)
                raise OSError("fixture: native library cannot be loaded")
    sys.meta_path.insert(0, BlockImport())
elif scenario == "disabled":
    os.environ["NATIVE_TEXT_ENABLED"] = "false"
elif scenario == "sqlite":
    from services import localdb
    localdb.resolve_engine = lambda pref=None: "sqlite"

import pytest

class SkipTest:
    def pytest_collection_modifyitems(self, items):
        for item in items:
            item.add_marker(pytest.mark.skip(reason="fixture: required test skipped"))

plugins = [SkipTest()] if scenario == "skip" else []
sys.exit(pytest.main([
    "-q", "--require-native-backends",
    "tests/test_nativetext.py::test_tracker_wired_to_pipeline",
    *extra_tests,
], plugins=plugins))
"""


@pytest.mark.parametrize(
    ("scenario", "module_name", "message", "exit_code"),
    [
        ("missing", "hc_native", "hc_native import failed (ModuleNotFoundError)", 4),
        ("broken", "hc_native", "hc_native import failed (OSError)", 4),
        ("missing", "turso", "turso import failed (ModuleNotFoundError)", 4),
        ("broken", "turso", "turso import failed (OSError)", 4),
        ("disabled", "", "tracker is using the Python text fallback", 4),
        ("sqlite", "", "Turso resolved to the SQLite fallback", 4),
        ("skip", "", "skipped tests are not allowed", 1),
        ("collect-skip", "", "skipped tests are not allowed", 1),
    ],
)
def test_required_backends_reject_incomplete_validation(
    scenario, module_name, message, exit_code, tmp_path
):
    # 정상 설치된 환경에서 하나의 결손만 주입해 다른 결손 때문에 실패하지 않게 한다.
    pytest.importorskip("hc_native", reason="hc_native 필요 — CI guard 회귀 미검증")
    pytest.importorskip("turso", reason="pyturso 필요 — CI guard 회귀 미검증")
    extra_tests = []
    if scenario == "collect-skip":
        skipped_module = tmp_path / "test_skipped_module.py"
        skipped_module.write_text(
            'import pytest\n'
            'pytest.skip("fixture: required module skipped", allow_module_level=True)\n',
            encoding="utf-8",
        )
        extra_tests.append(str(skipped_module))
    result = subprocess.run(
        [sys.executable, "-c", LAUNCHER, scenario, module_name, *extra_tests],
        cwd=ROOT,
        text=True,
        capture_output=True,
        timeout=30,
    )
    output = result.stdout + result.stderr
    assert result.returncode == exit_code, output
    assert f"--require-native-backends: {message}" in output, output
    if scenario == "collect-skip":
        # 정상 테스트도 실행해야 '수집된 테스트 없음'(5)과 구분할 수 있다.
        assert "1 passed, 1 skipped" in output, output
