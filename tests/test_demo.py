"""첫 실행과 같은 별도 프로세스에서 운영 설정이 체험 데이터에 섞이지 않는지 확인한다."""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_demo_is_isolated_even_with_live_environment(tmp_path):
    script = """
from fastapi.testclient import TestClient
from scripts.demo import create_demo, EXAMPLES
from pytest_socket import disable_socket
disable_socket(allow_unix_socket=True)
app = create_demo()
with TestClient(app) as client:
    config = client.get("/api/config").json()
    assert config["demo"] and config["auth_mode"] == "guest" and config["ephemeral_signing_key"]
    assert not config["supabase_url"] and config["irys_network"] == "devnet"
    assert client.get("/health").json()["background"] == {}
    rows = client.get("/api/stories").json()
    assert len(rows) == len(EXAMPLES) and all(r["body"].startswith("[예시]") for r in rows)
    assert client.get("/api/search?query=도서관").json()["total"] == 2
    sid = client.get("/api/stories?view=deleted").json()[0]["id"]
    assert client.get("/api/wallet").json()["error"]
    assert client.post("/api/recheck/" + sid).status_code == 409
    guest = client.post("/api/auth/guest").json()
    headers = {"Authorization": "Bearer " + guest["token"]}
    assert client.post("/api/vote/" + sid, headers=headers).json()["voted"]
    assert client.get("/api/stories?view=mine", headers=headers).json()[0]["id"] == sid
    assert client.get("/api/stories/" + sid).json()["arweave_tx_id"] is None
"""
    proc = subprocess.run(
        [sys.executable, "-c", script], cwd=ROOT, text=True, capture_output=True, timeout=30,
        env={"DB_BACKEND": "supabase", "LOCAL_DB_PATH": str(tmp_path / "live.db"),
             "WITNESS_DB_PATH": str(tmp_path / "live-witness.db"), "TRACKER_ENABLED": "true",
             "COLLECTOR_ENABLED": "true", "AGENT_PRIVATE_KEY": "example", "IRYS_NETWORK": "mainnet",
             "SUPABASE_URL": "https://example.invalid", "SUPABASE_SERVICE_ROLE_KEY": "test"},
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert not list(tmp_path.iterdir())
