"""python -m scripts.demo — 운영 DB, 키, 크롤러 없이 공개 기록 탐색을 체험한다."""

import argparse
import os
import secrets
from datetime import datetime, timedelta, timezone
from uuid import UUID

# 실재하는 사건이나 실측 자료와 혼동하지 않도록 각 본문과 출처에 예시 표시를 넣는다.
EXAMPLES = [
    ("kindness", "문을 닫는 동네 서점의 책들이 작은 도서관으로 이사했다.\n\n"
     "단골들이 책 수레를 끌고 골목을 오갔다. 낡은 책 사이에 꽂혀 있던 손편지는 새 책갈피가 됐다.", "live"),
    ("critique", "자전거 수리를 맡겼는데 견적서에 없던 비용이 청구됐습니다. "
     "비용을 미리 알려 달라는 글을 남긴 뒤 정비소가 안내문을 고쳤습니다.", "deleted"),
    ("kindness", "비 오는 퇴근길에 버스 기사님이 빌려준 우산을 일주일 만에 돌려드렸어요. "
     "손잡이에는 ‘다음 사람에게도 빌려주세요’라고 적혀 있었습니다.", "live"),
    ("critique", "학교 앞 보행 신호가 짧아 길을 다 건너지 못하는 이웃들이 있습니다. "
     "주민들은 함께 시간을 재고 신호 조정을 요청했습니다.", "blocked"),
    ("kindness", "도서관에서 큰 글씨 책을 읽는 어르신을 위해 학생들이 확대경 대여대를 만들었습니다.", "deleted"),
    ("critique", "동네 장터에서 산 물건이 소개 사진과 달랐습니다. 판매자에게 환불 기준을 물었습니다.", "unchecked"),
]


def create_demo():
    """새 프로세스에서만 시작한다. 이미 열린 파일 DB에는 예제를 추가하지 않는다."""
    os.environ.update({
        "PYTHON_DOTENV_DISABLED": "1",
        "DB_BACKEND": "local", "LOCAL_DB_ENGINE": "sqlite", "LOCAL_DB_PATH": ":memory:",
        "WITNESS_DB_PATH": ":memory:", "GUEST_TOKEN_SECRET": secrets.token_hex(32),
        "PUBLIC_BASE_URL": "", "AGENT_PRIVATE_KEY": "", "IRYS_NETWORK": "devnet",
        "SUPABASE_URL": "", "SUPABASE_ANON_KEY": "", "SUPABASE_SERVICE_ROLE_KEY": "",
        "PUBLISHER_ENABLED": "false",
        "TRACKER_ENABLED": "false", "COLLECTOR_ENABLED": "false", "STORY_CLEANUP_ENABLED": "false",
        "WAYBACK_ENABLED": "false", "PROXY_FETCH_ENABLED": "false",
        "IA_ACCESS_KEY": "", "IA_SECRET_KEY": "", "PROXY_FETCH_API_KEY": "",
        "VOTE_THRESHOLD": "3", "DYNAMIC_THRESHOLD": "false",
    })
    import main
    from services.db import get_db

    db = get_db()
    if getattr(db, "path", None) != ":memory:" or any((
        main.TRACKER_ENABLED, main.COLLECTOR_ENABLED, main.CLEANUP_ENABLED, main.publisher.ENABLED,
    )):
        raise RuntimeError("새 터미널에서 python -m scripts.demo 로 실행하세요.")

    main.app.state.demo = True
    now = datetime.now(timezone.utc)
    for index, (category, text, status) in enumerate(EXAMPLES, 1):
        sid = str(UUID(int=index))
        uri = f"https://example.org/illustration/{index}"
        created = (now - timedelta(hours=index**2 * 4)).isoformat()
        db.table("stories").insert({
            "id": sid, "category": category, "body": f"[예시] {text}", "created_at": created,
            "citations": [{"title": "예시 게시판 · 가상의 출처", "uri": uri}],
        }).execute()
        db.table("citation_checks").insert({
            "story_id": sid, "url": uri, "status": status,
            "http_code": {"live": 200, "deleted": 410, "blocked": 403}.get(status),
            "first_seen": created, "baseline_at": created if status in ("live", "deleted") else None,
            "last_checked": now.isoformat() if status != "unchecked" else None,
            "check_count": 0 if status == "unchecked" else 2,
        }).execute()
    return main.app


def run():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8080)
    args = parser.parse_args()
    import uvicorn

    demo = create_demo()
    print(f"체험용 예시 {len(EXAMPLES)}건 · http://127.0.0.1:{args.port}/ · 종료 시 서버 기록이 사라집니다.", flush=True)
    uvicorn.run(demo, host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    run()
