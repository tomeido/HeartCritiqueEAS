"""
Heart & Critique - FastAPI 메인 앱 (Docker 홈서버용)

엔드포인트:
  GET  /                              → 프론트엔드 HTML
  GET  /.well-known/agent-card.json   → TheWitness 에이전트 카드
  GET  /llms.txt                      → 공개 기록 검색과 인용 안내
  POST /mcp                           → 공개 기록 읽기 전용 search, fetch
  GET  /api/config                    → 공개 설정 (Supabase URL/anon key)
  POST /api/vote/{story_id}           → 공론화 찬성 투표 (JWT 필요)
  GET  /api/vote/{story_id}/status    → 투표 현황
  GET  /api/my/votes                  → 내가 투표한 스토리 목록 (JWT 필요)
  GET  /api/stories                   → 공개 글 검색 및 분류별 페이지
  GET  /api/stories/{story_id}        → 스토리 상세
  GET  /api/transparency              → 정책·가중치 실시간 스냅샷
  GET  /api/verify/{story_id}         → 박제 번들 서명 검증 + DB 본문 대조
  GET  /s/{story_id}                  → 글 공유 영속링크 (OG 메타 + SPA 리다이렉트)
"""

import asyncio
import os
from contextlib import asynccontextmanager

from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from starlette.routing import Route
from fastapi.responses import JSONResponse

load_dotenv()

from routers import agents, auth, discovery, feed, stats, stories, transparency, votes  # noqa: E402
from app.a2a.server import router as witness_router  # noqa: E402
from app.archive_mcp import ArchiveMCP, mcp_lifespan  # noqa: E402
from services.db import is_local_mode  # noqa: E402
from services.public_urls import mcp_url  # noqa: E402
from services.threshold import DEFAULT_THRESHOLD  # noqa: E402
from services.tracker import TRACKER_ENABLED, background_loop as tracker_loop  # noqa: E402
from services.cleanup import CLEANUP_ENABLED, background_loop as cleanup_loop  # noqa: E402
from services.collector import COLLECTOR_ENABLED, background_loop as collector_loop  # noqa: E402
from services import publisher  # noqa: E402

import logging  # noqa: E402

logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger(__name__)


def _on_task_done(task: asyncio.Task) -> None:
    """백그라운드 루프가 예외로 죽으면 (조용히 좀비가 되지 않도록) 로깅."""
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        logger.warning(f"[lifespan] ⚠️ 백그라운드 태스크 '{task.get_name()}' 비정상 종료: {exc!r}")


@asynccontextmanager
async def lifespan(app: FastAPI):
    tasks: list[asyncio.Task] = []
    # DB 는 Supabase(env 설정 시) 또는 SQLite 로컬 폴백으로 항상 존재한다.
    # 로컬 모드에서도 백그라운드 루프는 동일하게 동작하므로 게이트는 기능 플래그만 남긴다.
    if is_local_mode():
        from services.localdb import get_local_db
        reason = ("DB_BACKEND=local"
                  if os.environ.get("DB_BACKEND", "").strip().lower() == "local"
                  else "SUPABASE_* 미설정")
        logger.info(f"[lifespan] {reason} → 로컬 백엔드"
                    f"(engine={get_local_db().engine}) + 게스트 인증 모드")
    # 텍스트 파이프라인 엔진 상태 — nativetext 의 자체 로그는 logging.basicConfig 이전
    # (모듈 임포트 시점)에 찍혀 유실되므로 여기서 한 번 명시한다.
    from services.tracker import _TEXT_PIPELINE
    logger.info("[lifespan] tracker 텍스트 파이프라인: "
                + ("Rust(hc_native) 가속 — GIL 해제 실행" if _TEXT_PIPELINE.native
                   else "순수 파이썬 (hc_native 미설치/비활성)"))
    if TRACKER_ENABLED:
        tasks.append(asyncio.create_task(tracker_loop(), name="tracker"))
    if CLEANUP_ENABLED:
        tasks.append(asyncio.create_task(cleanup_loop(), name="cleanup"))
    ready = asyncio.Event() if publisher.ENABLED else None
    if COLLECTOR_ENABLED:
        tasks.append(asyncio.create_task(collector_loop(ready), name="collector"))
    if publisher.ENABLED:
        tasks.append(asyncio.create_task(publisher.background_loop(ready), name="publisher"))
    for t in tasks:
        t.add_done_callback(_on_task_done)
    app.state.bg_tasks = tasks
    try:
        async with mcp_lifespan(app):
            yield
    finally:
        for t in tasks:
            t.cancel()
        for t in tasks:
            try:
                await t
            except asyncio.CancelledError:
                pass


app = FastAPI(
    title="Heart & Critique", version="6.1.0", lifespan=lifespan,
    description="한국 커뮤니티의 공개 기록과 출처를 검색합니다. "
                "[에이전트 연동 안내](/llms.txt) · [A2A 카드](/.well-known/agent-card.json)",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-PAYMENT-RESPONSE", "X-Total-Count", "ETag", "Retry-After"],
)

app.router.routes.append(Route("/mcp", endpoint=ArchiveMCP()))
app.include_router(agents.router)
app.include_router(discovery.router)
app.include_router(stories.router)
app.include_router(votes.router)
app.include_router(stats.router)
app.include_router(feed.router)
app.include_router(transparency.router)
app.include_router(auth.router)
app.include_router(witness_router)


@app.get("/health")
async def health(request: Request):
    """헬스체크 + 백그라운드 루프 생존 상태. compose healthcheck 가 사용."""
    tasks = getattr(request.app.state, "bg_tasks", [])
    bg: dict[str, str] = {}
    all_alive = True
    for t in tasks:
        if t.done():
            all_alive = False
            if t.cancelled():
                bg[t.get_name()] = "cancelled"
            else:
                exc = t.exception()
                bg[t.get_name()] = f"dead:{type(exc).__name__}" if exc else "finished"
        else:
            bg[t.get_name()] = "running"
    body = {"ok": all_alive, "background_alive": all_alive, "background": bg}
    # 백그라운드 루프가 죽었으면 503 → compose 가 컨테이너를 unhealthy 로 표시
    return JSONResponse(body, status_code=200 if all_alive else 503)


@app.get("/api/config")
def get_config(request: Request):
    from services.crypto import get_public_key_hex, has_configured_key
    try:
        pubkey = get_public_key_hex()
    except Exception:
        pubkey = ""
    local = is_local_mode()
    if local:
        from services.localdb import get_local_db
        db_backend = f"local-{get_local_db().engine}"  # local-turso(Rust) | local-sqlite
    else:
        db_backend = "supabase"
    return {
        "archive_search": True,
        "demo": getattr(request.app.state, "demo", False),
        "mcp_url": mcp_url(request),
        "supabase_url": "" if local else os.environ.get("SUPABASE_URL", ""),
        "supabase_anon_key": "" if local else os.environ.get("SUPABASE_ANON_KEY", ""),
        # guest = Supabase 미설정: 프론트가 /api/auth/guest 로 신원을 만들어 투표
        "auth_mode": "guest" if local else "supabase",
        "db_backend": db_backend,
        "vote_threshold": DEFAULT_THRESHOLD,
        "agent_public_key": pubkey,
        # 고정 서명키 없음 = 재시작마다 키가 바뀜 → 박제물 검증 신뢰 불가
        "ephemeral_signing_key": not has_configured_key(),
        "irys_network": os.environ.get("IRYS_NETWORK", "devnet"),
    }


@app.get("/api/wallet")
async def get_wallet(request: Request):
    """박제 비용·지갑 잔액·후원 주소(실시간, network-aware). uploader(Irys)에서 캐시 프록시.
    devnet 이면 Sepolia 기준, IRYS_NETWORK=mainnet 전환 시 자동으로 mainnet 값이 노출된다."""
    if getattr(request.app.state, "demo", False):
        return {"network": "devnet", "error": "체험 모드에서는 업로더에 연결하지 않습니다."}
    from services.wallet import get_wallet_info
    return await get_wallet_info()


# ── 프론트엔드 서빙 ────────────────────────────────────────────────────────
_frontend = StaticFiles(directory="static", check_dir=False)


@app.get("/")
async def frontend(request: Request):
    # 고정 파일 하나만 공개하고, 변경되지 않은 HTML은 조건부 GET으로 재사용한다.
    response = await _frontend.get_response("index.html", request.scope)
    # 압축 방식에 관계없이 200과 304의 검증자를 일치시킨다.
    if "etag" in response.headers:
        response.headers["etag"] = "W/" + response.headers["etag"].removeprefix("W/")
    response.headers["Cache-Control"] = "no-cache"
    return response
