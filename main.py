"""
Heart & Critique - FastAPI 메인 앱 (Docker 홈서버용)

엔드포인트:
  GET  /                              → 프론트엔드 HTML
  GET  /.well-known/agent-card.json   → A2A 에이전트 카드
  POST /                              → JSON-RPC 2.0 (A2A 호환: message/send)
  GET  /api/config                    → 공개 설정 (Supabase URL/anon key)
  POST /api/story                     → 스토리 생성 + Supabase 저장
  POST /api/vote/{story_id}           → 공론화 찬성 투표 (JWT 필요)
  GET  /api/vote/{story_id}/status    → 투표 현황
  GET  /api/my/votes                  → 내가 투표한 스토리 목록 (JWT 필요)
  GET  /api/stories                   → 최근 스토리 목록
  GET  /api/stories/{story_id}        → 스토리 상세
  GET  /api/transparency              → 정책·가중치·게이트 실시간 스냅샷
  GET  /api/verify/{story_id}         → 박제 번들 서명 검증 + DB 본문 대조
  GET  /s/{story_id}                  → 글 공유 영속링크 (OG 메타 + SPA 리다이렉트)
"""

import asyncio
import html
import os
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
)

load_dotenv()

from routers import auth, feed, stats, stories, transparency, votes  # noqa: E402
from app.a2a.server import router as witness_router  # noqa: E402
from services.db import is_local_mode  # noqa: E402
from services.llm import LLM_PROVIDER, GEMINI_MODEL, GROQ_MODEL, generate  # noqa: E402
from services.threshold import DEFAULT_THRESHOLD  # noqa: E402
from services.tracker import TRACKER_ENABLED, background_loop as tracker_loop  # noqa: E402
from services.hunter import HUNTER_ENABLED, background_loop as hunter_loop  # noqa: E402
from services.cleanup import CLEANUP_ENABLED, background_loop as cleanup_loop  # noqa: E402
from services.collector import COLLECTOR_ENABLED, background_loop as collector_loop  # noqa: E402
from services.promoter import PROMOTER_ENABLED, background_promotion_loop as promoter_loop  # noqa: E402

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
    if HUNTER_ENABLED:
        tasks.append(asyncio.create_task(hunter_loop(), name="hunter"))
    if CLEANUP_ENABLED:
        tasks.append(asyncio.create_task(cleanup_loop(), name="cleanup"))
    if COLLECTOR_ENABLED:
        tasks.append(asyncio.create_task(collector_loop(), name="collector"))
    from services import capture_storage_status, drive_store
    if drive_store.configured():
        tasks.append(asyncio.create_task(capture_storage_status.measure_legacy_storage(),
                                         name="capture_storage"))
        if os.environ.get("CAPTURE_MIGRATE_ON_CONNECT", "").lower() == "true":
            from scripts.migrate_captures_to_drive import background_loop as migrate_captures
            tasks.append(asyncio.create_task(migrate_captures(), name="capture_migration"))
    if PROMOTER_ENABLED:
        tasks.append(asyncio.create_task(promoter_loop(), name="promoter"))
    for t in tasks:
        t.add_done_callback(_on_task_done)
    app.state.bg_tasks = tasks
    try:
        yield
    finally:
        for t in tasks:
            t.cancel()
        for t in tasks:
            try:
                await t
            except asyncio.CancelledError:
                pass


app = FastAPI(title="Heart & Critique", version="6.0.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-PAYMENT-RESPONSE"],
)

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
            if t.get_name() == "capture_migration" and not t.cancelled() and t.exception() is None:
                bg[t.get_name()] = "complete"
                continue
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
async def get_config():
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
        "supabase_url": "" if local else os.environ.get("SUPABASE_URL", ""),
        "supabase_anon_key": "" if local else os.environ.get("SUPABASE_ANON_KEY", ""),
        # guest = Supabase 미설정: 프론트가 /api/auth/guest 로 신원을 만들어 투표
        "auth_mode": "guest" if local else "supabase",
        "db_backend": db_backend,
        "vote_threshold": DEFAULT_THRESHOLD,
        "llm_provider": LLM_PROVIDER,
        "agent_public_key": pubkey,
        # 고정 서명키 없음 = 재시작마다 키가 바뀜 → 박제물 검증 신뢰 불가
        "ephemeral_signing_key": not has_configured_key(),
        "irys_network": os.environ.get("IRYS_NETWORK", "devnet"),
    }


@app.get("/api/wallet")
async def get_wallet():
    """박제 비용·지갑 잔액·후원 주소(실시간, network-aware). uploader(Irys)에서 캐시 프록시.
    devnet 이면 Sepolia 기준, IRYS_NETWORK=mainnet 전환 시 자동으로 mainnet 값이 노출된다."""
    from services.wallet import get_wallet_info
    return await get_wallet_info()


# ── A2A 호환 JSON-RPC 엔드포인트 ───────────────────────────────────────────
def _now_iso():
    return datetime.now(timezone.utc).isoformat()


def _public_url(request: Request) -> str:
    forwarded_host = request.headers.get("x-forwarded-host") or request.headers.get("host")
    forwarded_proto = request.headers.get("x-forwarded-proto")
    host = forwarded_host or str(request.base_url.netloc)
    proto = forwarded_proto or request.base_url.scheme
    return f"{proto}://{host}/"


def _build_agent_card(public_url: str) -> dict:
    provider_desc = (
        f"Tavily 뉴스 검색 + {GROQ_MODEL}" if LLM_PROVIDER == "groq"
        else f"{GEMINI_MODEL} + Google Search grounding"
    )
    return {
        "name": "Heart & Critique",
        "description": (
            f"50% 확률로 따뜻한 선행 또는 대기업 비위 사건을 전달하는 A2A 에이전트. "
            f"{provider_desc}. 이야기 본문 무료, 인간 투표({DEFAULT_THRESHOLD}표)로 Arweave 박제."
        ),
        "version": "6.0.0",
        "protocolVersion": "0.2.5",
        "url": public_url,
        "preferredTransport": "JSONRPC",
        "capabilities": {"streaming": False, "pushNotifications": False},
        "defaultInputModes": ["text"],
        "defaultOutputModes": ["text"],
        "skills": [
            {
                "id": "story",
                "name": "Kindness or Critique Story",
                "description": "무료 이야기 생성 (message/send)",
                "tags": ["kindness", "critique", "news", "korean", LLM_PROVIDER, "free"],
                "examples": ["오늘의 이야기", "하나 들려줘"],
            }
        ],
    }


@app.get("/.well-known/agent-card.json")
async def agent_card(request: Request):
    return _build_agent_card(_public_url(request))


@app.post("/")
async def jsonrpc_handler(request: Request):
    try:
        body = await request.json()
    except Exception:
        return JSONResponse(
            {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}},
            status_code=400,
        )

    # 유효 JSON 이지만 객체가 아닌 경우([], "x", 5, true)에 body.get(...) 가 500 나지 않게.
    if not isinstance(body, dict):
        return JSONResponse(
            {"jsonrpc": "2.0", "id": None,
             "error": {"code": -32600, "message": "Invalid Request"}},
            status_code=400,
        )

    rpc_id = body.get("id")
    method = body.get("method", "")

    if method == "agent/getCard":
        return {"jsonrpc": "2.0", "id": rpc_id, "result": _build_agent_card(_public_url(request))}

    if method in ("message/send", "tasks/send"):
        # 레이트리밋: A2A 경로도 동일하게 보호 (무인증 LLM 호출 비용 폭탄 방어)
        from services.ratelimit import check_story_ratelimit
        allowed, retry_after, reason = check_story_ratelimit(request)
        if not allowed:
            return JSONResponse(
                {"jsonrpc": "2.0", "id": rpc_id,
                 "error": {"code": -32029,
                           "message": f"Rate limited: {reason}. retry after {retry_after}s"}},
                status_code=429,
                headers={"Retry-After": str(retry_after)},
            )
        try:
            result = await asyncio.to_thread(generate)
        except Exception as e:
            # 원시 예외 텍스트(내부 URL·provider 응답)를 클라이언트에 노출하지 않음.
            logger.warning(f"[jsonrpc] generate 실패: {e!r}")
            task_id = str(uuid.uuid4())
            return {
                "jsonrpc": "2.0", "id": rpc_id,
                "result": {
                    "kind": "task", "id": task_id,
                    "status": {"state": "failed", "timestamp": _now_iso(),
                               "message": {"kind": "message", "role": "agent",
                                           "parts": [{"kind": "text",
                                                      "text": "이야기 생성에 일시적으로 실패했습니다. 잠시 후 다시 시도해 주세요."}]}},
                    "history": [], "artifacts": [],
                },
            }

        # 적합성 게이트: 적합 글 미발견(no_fit)이면 빈 text 를 'completed'로 위장하지 않고
        # 사람이 읽을 메시지로 알린다(HTTP /api/story 의 503·hunter 스킵과 정합).
        if result.get("no_fit") or not (result.get("text") or "").strip():
            task_id = str(uuid.uuid4())
            return {
                "jsonrpc": "2.0", "id": rpc_id,
                "result": {
                    "kind": "task", "id": task_id,
                    "status": {"state": "completed", "timestamp": _now_iso(),
                               "message": {"kind": "message", "role": "agent",
                                           "parts": [{"kind": "text",
                                                      "text": "지금은 들려드릴 적합한 이야기를 찾지 못했어요. 잠시 후 다시 시도해 주세요."}]}},
                    "history": [], "artifacts": [],
                },
            }

        task_id = str(uuid.uuid4())
        ctx_id = str(uuid.uuid4())
        return {
            "jsonrpc": "2.0", "id": rpc_id,
            "result": {
                "kind": "task", "id": task_id, "contextId": ctx_id,
                "status": {"state": "completed", "timestamp": _now_iso()},
                "history": [
                    {"kind": "message", "role": "agent", "messageId": str(uuid.uuid4()),
                     "parts": [{"kind": "text", "text": result["text"]}],
                     "taskId": task_id, "contextId": ctx_id},
                ],
                "artifacts": [
                    {"artifactId": str(uuid.uuid4()), "name": "reply",
                     "parts": [{"kind": "text", "text": result["text"]},
                                {"kind": "data", "data": {
                                    "category": result["category"],
                                    "citations": result["citations"],
                                    "provider": result["provider"],
                                    "model": result["model"],
                                }}],
                     "metadata": {"category": result["category"]}},
                ],
            },
        }

    return JSONResponse(
        {"jsonrpc": "2.0", "id": rpc_id,
         "error": {"code": -32601, "message": f"Method not found: {method}"}},
    )


# ── 특정 글 공유 (글별 OG 미리보기) ────────────────────────────────────────
@app.get("/s/{story_id}")
async def share_story(story_id: str, request: Request):
    """특정 글 공유용 영속 링크. 크롤러(카카오톡·트위터·디스코드)에는 *그 글* 의
    OG 메타(제목·발췌)를 주고, 사람 브라우저는 SPA 해시 라우트(/#story=<id>)로
    즉시 보낸다. 잘못된 id·없는 글·DB 오류는 홈으로 폴백해 공유 링크가 죽지 않게 한다.

    SPA 는 해시(#story=)로만 글을 열어 크롤러가 해시 조각을 못 받는다 → 미리보기가
    항상 홈 기본값이 되던 문제를, 이 서버 렌더 경로로 해결한다."""
    # uuid.UUID 은 검증만 한다 — 비표준 표기(urn:uuid:…·{…}·대시 없는 32자)도 통과시키므로
    # 정규화한 문자열(sid)을 DB 조회·링크·HTML 에 일관되게 쓴다(원본 story_id 를 그대로 쓰면
    # 비표준 표기가 그대로 HTML 에 박힌다). sid 는 36자 정규형이라 본질적으로 HTML/JS 안전.
    try:
        sid = str(uuid.UUID(story_id))
    except (ValueError, AttributeError, TypeError):
        return RedirectResponse("/")
    try:
        from services.db import get_db
        resp = (
            get_db().table("stories")
            .select("id,category,body,arweave_tx_id")
            .eq("id", sid).limit(1).execute()
        )
    except Exception as e:
        logger.warning(f"[share] story 조회 실패 {sid}: {e!r}")
        return RedirectResponse("/")
    if not resp.data:
        return RedirectResponse("/")

    s = resp.data[0]
    from services.archive import PENDING_MARKER
    sealed = bool(s.get("arweave_tx_id")) and s.get("arweave_tx_id") != PENDING_MARKER
    label = "따뜻한 선행" if s.get("category") == "kindness" else "인류애가 흔들리는 사건"
    title = f"{'🗄 박제됨 · ' if sealed else ''}{label} — Heart & Critique"
    raw = " ".join((s.get("body") or "").split())
    desc = (raw[:140] + "…") if len(raw) > 140 else raw
    if not desc:
        desc = "AI 사냥개가 건진 사실 · 인간 투표로 Arweave에 영구 박제"

    base = _public_url(request).rstrip("/")
    # 사람 브라우저가 실제로 가는 곳은 항상 상대 해시 라우트(UUID 만 들어가 안전).
    # Host 헤더(비신뢰)를 능동적 컨텍스트(JS/refresh)에 넣지 않는다 — og:url 만 절대경로.
    target = f"/#story={sid}"
    t = html.escape(title, quote=True)
    d = html.escape(desc, quote=True)
    og_url = html.escape(f"{base}/s/{sid}", quote=True)
    page = (
        '<!doctype html><html lang="ko"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>{t}</title><meta name=\"description\" content=\"{d}\">"
        '<meta property="og:type" content="article">'
        '<meta property="og:site_name" content="Heart &amp; Critique">'
        f'<meta property="og:title" content="{t}">'
        f'<meta property="og:description" content="{d}">'
        f'<meta property="og:url" content="{og_url}">'
        '<meta name="twitter:card" content="summary">'
        f'<meta name="twitter:title" content="{t}">'
        f'<meta name="twitter:description" content="{d}">'
        f'<link rel="canonical" href="{target}">'
        f'<meta http-equiv="refresh" content="0; url={target}">'
        f"<script>location.replace('{target}');</script></head>"
        '<body style="font-family:sans-serif;padding:2rem;color:#555">'
        f'이 글로 이동 중… <a href="{target}">바로가기</a></body></html>'
    )
    # 크롤러(카톡·트위터·디스코드)가 링크 미리보기마다 때리는 경로 — 짧은 공용 캐시로
    # DB 조회를 흡수한다(본문 발췌·박제 상태가 5분 지연 반영되는 정도는 무해).
    return HTMLResponse(page, headers={"Cache-Control": "public, max-age=300"})


# ── 프론트엔드 서빙 ────────────────────────────────────────────────────────
@app.get("/")
async def frontend():
    return FileResponse("static/index.html")
