# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

**Heart & Critique**는 공개 글을 조회하고 출처를 추적하며, 투표로 보존할 기록을 선택하는 아카이브다. 새로 수집한 원문은 비공개로 보관한다.
- **DB/Auth**: Supabase (OAuth: Google) — Discord 로그인은 제거됨. **SUPABASE_* 미설정(또는
  `DB_BACKEND=local`) 시 로컬 백엔드(`services/localdb.py`) + 게스트 인증(`services/localauth.py`)으로
  자동 폴백**. 로컬 저장 엔진은 기본이 **pyturso(Turso Database — SQLite 의 Rust 재작성,
  파일 포맷·핫 WAL 양방향 호환)**, 미설치 시 stdlib sqlite3 폴백(`LOCAL_DB_ENGINE`으로 강제).
  기존 Supabase 데이터 이전: `scripts/migrate_supabase_to_local.py`
- **박제**: Irys(Node.js) → Arweave
- **배포**: Docker 홈서버 (FastAPI + uvicorn)

## Development Commands

```bash
# 환경변수 설정
cp .env.example .env
# .env 에서 API 키 입력

# Docker로 실행
docker compose up -d
docker compose logs -f app

# 로컬 개발 (Docker 없이)
pip install -r requirements.txt
uvicorn main:app --reload --port 8000

# Irys 업로더만 로컬 실행
cd uploader && npm install && node index.js

# API 테스트
curl http://localhost:8000/api/stories
curl http://localhost:8000/api/sources
```

## Architecture

```
Docker
├── app (Python/FastAPI :8000)
│   ├── main.py               FastAPI 진입점 + JSON-RPC A2A 엔드포인트
│   ├── routers/
│   │   ├── stories.py        GET /api/stories[/{id}]
│   │   ├── votes.py          POST /api/vote/{id}, GET /api/vote/{id}/status
│   │   └── transparency.py   GET /api/transparency(정책 스냅샷), GET /api/verify/{id}(서명 검증)
│   └── services/
│       ├── originality.py    원글 선별 기준
│       ├── collector.py      선제 수집기 — RSS로 화제글 미리 캡처(본문+해시) → 삭제 감시
│       ├── preservation.py   로컬 HTML·이미지 보관 및 무결성 검증
│       ├── volatility.py     삭제확률 예측기(결정적) — 캡처 우선순위·UI 배지 랭킹 전용
│       ├── value.py          아카이브 가치 스코어러(결정적) — 캡처 우선순위·스팸 제외(docs/ARCHIVAL_CRITERIA.md)
│       ├── pii.py            개인정보 패턴 검사 유틸리티
│       ├── wayback.py        Wayback 위임 박제 — IA Save Page Now 큐(원본 삭제 대비 외부 스냅샷)
│       ├── proxyfetch.py     추적 불가(봇차단) 출처의 프록시 2차 관측 — soft 신호 전용(옵트인)
│       ├── tracker.py        출처/수집글 삭제 추적 + 적응형 재검사 스케줄(compute_next_check)
│       ├── nativetext.py     tracker 텍스트 파이프라인의 Rust 가속 래퍼(hc_native) — 미설치 시 동일 동작 파이썬 폴백
│       ├── transparency.py   정책·가중치 실시간 스냅샷 + 박제물 서명 검증(docs/TRANSPARENCY.md)
│       ├── db.py             Supabase 클라이언트 싱글톤
│       ├── crypto.py         EC 키 서명·검증 (secp256k1 ECDSA-SHA256)
│       └── archive.py        스토리+투표 번들 → uploader 서비스 호출
├── uploader (Node.js/Irys :3000)
│   └── index.js              POST /upload → Irys → Arweave Tx ID 반환
├── native/ (Rust, PyO3)      hc_native — tracker 가시텍스트 추출+삭제/차단/봇 패턴 스캔 가속
│   └── src/lib.rs            Dockerfile 멀티스테이지에서 abi3 휠로 빌드·설치. 실측 8배(80KB 페이지
│                             14.8ms→1.9ms) + GIL 해제(이벤트 루프 스톨 제거). 탐지 패턴의 단일 출처는
│                             tracker.py re.compile — .pattern 문자열을 그대로 전달(드리프트 없음).
│                             ⚠️ 큰 알터네이션+case_insensitive 는 rust regex 프리필터가 포기됨 →
│                             최상위 대안 분리 컴파일 + (시작위치,대안순서) 타이브레이크로 leftmost-first
│                             재현(패리티는 tests/test_nativetext.py 픽스처+퍼즈 200케이스가 고정)
└── static/index.html         프론트엔드 (Supabase JS + 바닐라 JS)
```

### 주요 흐름

1. `GET /api/stories`는 기존 글을 검색하고 `GET /api/stories/{id}`는 본문과 출처 상태를 제공한다.
2. **투표**: `POST /api/vote/{id}` (Bearer JWT 필요) → Supabase `votes` 테이블 insert → vote_count 갱신 → 임계값 도달 시 `services/archive.archive_story()` 백그라운드 실행
3. **박제**: `archive_story()` → EC 서명 → `http://uploader:3000/upload` → Irys → Arweave Tx ID → Supabase 저장
4. 수집할 URL은 `discovery_queue`에 저장한다. 본문은 비공개 `captured_posts`에, HTML과 이미지는 `data/captures`에 보관한다.
5. `COLLECTOR_ORIGINALS_ONLY=true`이면 `services/originality.py`의 기준을 적용하고 동일 본문을 중복 저장하지 않는다.
6. **Wayback 위임(선택)**: citation 등록(tracker)·화제글 캡처(collector) 시 url 을 `wayback_snapshots` 큐에 'queued' 적재 → tracker 루프가 `wayback.process_batch()`로 capacity(IA 동시/일일 한도) 안에서 Save Page Now 제출 → pending → success. 직접 스크래핑 대신 IA 에 위임해 탐지 회피 + 법정 인정 타임스탬프 확보. `/stories/{id}` 응답의 citation 에 `archive_url`(영속 스냅샷) 머지. `WAYBACK_ENABLED=false` 기본(`migrations/007`+IA 키 필요)
7. `services/value.py`는 글의 가치를 점수로 표시하며 투표 임계값에는 반영하지 않는다.
8. 선택적으로 `services/proxyfetch.py`를 사용해 접근이 어려운 출처를 재관측한다. 이 결과만으로 삭제를 확정하지 않는다.
9. **투명성·검증**: `GET /api/transparency` — 지금 적용 중인 정책·가중치 실시간 스냅샷(문서의 '약속' vs 서버의 '현재 상태' 대조용). `GET /api/verify/{story_id}` — Arweave 번들을 게이트웨이(허용 호스트만)에서 받아 ECDSA 서명 검증 + 현재 DB 본문 대조(`crypto.verify_bundle`). citation 응답에 `content_fingerprint`(기준선 sha256) 노출. 신뢰 모델 전체: `docs/TRANSPARENCY.md`.

TheWitness는 `GET /.well-known/agent.json`과 `POST /a2a`를 사용한다. [규격과 예시](docs/THEWITNESS.md)를 참고한다.

## Supabase 설정 (선택)

1. `supabase_schema.sql` 을 Supabase SQL Editor에서 실행
2. Authentication > Providers 에서 Google OAuth 활성화
3. Authentication > URL Configuration 에서 `http://your-server:8000` 추가

**Supabase 없이(로컬 모드)**: `SUPABASE_*` 셋 다 비워두면(또는 `DB_BACKEND=local`)
`services/db.get_db()` 가 `services/localdb.py`(전체 마이그레이션 적용 스키마 자동 생성,
`LOCAL_DB_PATH` 기본 `data/heartcritique.db`)로 폴백하고, 인증은 게스트 토큰
(`services/localauth.py`, `POST /api/auth/guest`, HMAC 서명)으로 대체된다. `/api/config` 의
`auth_mode: "guest"` 를 보고 프론트가 게스트 모드로 전환. votes 라우터는
`get_anon_db().auth.get_user()` 인터페이스가 로컬에서도 동일해 무변경.

로컬 저장 엔진은 **pyturso(Turso Database — SQLite 를 Rust 로 재작성한 인프로세스 DB)가 기본**이고
미설치 시 stdlib sqlite3(C) 자동 폴백(`LOCAL_DB_ENGINE=turso|sqlite` 강제 가능). 두 엔진은 SQLite
파일 포맷(핫 WAL 포함)이 양방향 호환이라 같은 DB 파일을 변환 없이 공유한다(실측 검증). 제약 위반
메시지는 같은 문구를 포함해(turso 는 ' (19)' 접미) APIError 코드 매핑이 양쪽에서 같다. 로컬 모드
계약(에러코드 23505/23503, or_ 필터 문법, PG NULLS 정렬, count/head, RPC
`delete_orphan_pending_stories`)은 `tests/test_localdb.py` 가 **두 엔진 파라미터라이즈**로 고정한다.

⚠️ **turso 는 DB 파일을 프로세스 단위로 독점 잠금**한다(실측: 앱 가동 중 두 번째 프로세스의
`turso.connect` 는 즉시 `Locking error`) — 동시 접근 사고를 원천 차단하는 대신, 앱 가동 중
점검 스크립트·마이그레이션 재실행이 같은 파일을 못 연다. 가동 중 점검은 파일 사본으로:
`docker compose exec app bash -c 'cp data/heartcritique.db* /tmp/' 후 사본을 stdlib sqlite3
(read-only) 로 오픈`. sqlite 엔진은 다중 프로세스 접근 가능(기존 SQLite 의미론).

**Supabase → 로컬 마이그레이션**: `docker compose build app && docker compose run --rm
--no-deps app python scripts/migrate_supabase_to_local.py` — PostgREST 를 읽기 전용으로
id 키셋 페이지네이션 export → LocalClient **자연키 upsert**(votes=story_id,user_id /
citation_checks=story_id,url / captured·wayback=url, stories 만 id + origin URL 사전 스킵;
재실행 안전) → 테이블별 행 수 대조. 이전 중 델타 쓰기를 막으려면 `docker compose stop app`
후 실행하고, `.env` 에 `DB_BACKEND=local` 추가 뒤 재기동한다. 한계: 델타 재실행은 원본
삭제를 미러링하지 않고, 이전된 OAuth 투표 신원과 게스트 신원은 매핑되지 않는다(이중투표
가능 — 임계값 여유로 흡수).

## Environment Variables

| 변수 | 필수 | 설명 |
|---|---|---|
| `SUPABASE_URL` | 선택 | Supabase 프로젝트 URL. **미설정 시 SQLite 로컬 백엔드로 자동 폴백** |
| `SUPABASE_ANON_KEY` | Supabase 모드 | 프론트엔드용 anon 키 |
| `SUPABASE_SERVICE_ROLE_KEY` | Supabase 모드 | 서버용 서비스 롤 키 |
| `DB_BACKEND` | | `local`/`supabase` 강제 오버라이드(미설정 시 자동 판별) |
| `LOCAL_DB_PATH` | | 로컬 모드 DB 파일 경로(기본 `data/heartcritique.db`, compose는 `./data` 볼륨) |
| `LOCAL_DB_ENGINE` | | 로컬 모드 저장 엔진 `turso`(Rust, **기본**)/`sqlite`(C stdlib). pyturso 미설치 시 자동 sqlite 폴백. 파일 포맷 호환이라 한 파일을 두 엔진이 공유 |
| `GUEST_TOKEN_SECRET` | | 게스트 토큰 HMAC 키(미설정 시 `data/guest_secret` 자동 생성·영속) |
| `NATIVE_TEXT_ENABLED` | | tracker 텍스트 파이프라인 Rust 가속(`hc_native`) 사용 여부. **기본 `true`** — 미설치·비호환 패턴이면 자동으로 동작 동일한 파이썬 폴백. `false`로 강제 폴백 가능 |
| `AGENT_PRIVATE_KEY` | ✓ | 에이전트 ETH 개인키 (서명 + Irys 수수료) |
| `IRYS_NETWORK` | | `devnet`(기본/테스트, **약 60일 후 삭제 — 영구 아님**) 또는 `mainnet`(진짜 영구 박제, 소액 ETH 필요). devnet이면 UI가 자동으로 '임시' 라벨 + devnet.irys.xyz 링크 표시 |
| `VOTE_THRESHOLD` | | 박제 트리거 투표수 (기본: 3, `services/threshold.py`의 `DEFAULT_THRESHOLD`가 단일 출처) |
| `COLLECTOR_ENABLED` | | 공개 목록에서 원문을 수집한다. 기본값은 `false`다. |
| `COLLECTOR_ORIGINALS_ONLY` | | 원글 선별을 사용한다. Supabase는 `migrations/014_capture_selection.sql`까지 적용한다. |
| `CAPTURE_MAX_STORE_BYTES` | | 캡처 파일의 용량 상한. 기본값은 10GiB다. |
| `CAPTURE_ROTATE_OLDEST` | | 로컬 DB의 오래된 비공개 사본부터 정리한다. 현재 운영 서버는 30GiB 상한과 여유 공간 10GiB를 적용한다. |
| `COLLECTOR_WIDE_CAPTURE`, `COLLECTOR_REVISIT_BATCH` | | 공개 게시판의 확대 수집 및 이전 저장소에만 있는 원문 재수집. 현재 버전은 과거 자료와 구분한다. |
| `WAYBACK_ENABLED` | | Wayback 위임 박제(`services/wayback.py`) 켜기. **기본 `false`** — `migrations/007` 적용 + `TRACKER_ENABLED=true` 필요. 원본 삭제 대비 중립 외부 스냅샷을 IA Save Page Now 에 위임 |
| `IA_ACCESS_KEY` / `IA_SECRET_KEY` | Wayback save | IA S3 키(`archive.org/account/s3.php`). 없으면 availability(기존 스냅샷 조회)만 동작, 신규 save 불가 |
| `PROXY_FETCH_ENABLED` | | 추적 불가(봇차단) 출처의 프록시 2차 관측(`services/proxyfetch.py`) 켜기. **기본 `false`**(출처 URL 이 프록시 사업자에 전달됨 — 옵트인). soft 신호 전용이라 임계값엔 영향 없음. `PROXY_FETCH_BASE`(기본 Jina Reader)·`PROXY_FETCH_API_KEY` 로 프록시 교체/인증 |
| `VALUE_W_*` | | 아카이브 가치 점수의 가중치. 적용한 값은 `GET /api/transparency`에서 확인한다. |
| `VERIFY_CACHE_TTL` | | `GET /api/verify/{id}` 결과 프로세스 캐시(초, 기본 600) — 게이트웨이 GET 남용 방지 |
| `STORY_CLEANUP_MAX_VOTES` | | 이 표 수 이하의 오래된 미박제 글만 정리(기본: 임계값-1). 기존 복원글(`from_capture`)은 어떤 경로로도 정리하지 않음 — RPC 경로는 `migrations/010_cleanup_preserve_captures` 적용 필요 |

## Key Design Decisions

- 화면과 주석은 한국어로 작성한다.
- 소셜 로그인 또는 로컬 게스트 신원으로 투표할 수 있다.
- 공개 기록의 출처는 로그인 없이 확인할 수 있다. 새로 수집된 비공개 원문은 노출하지 않는다.
- **업로더 분리**: Irys는 공식 Node.js SDK만 지원하므로 별도 컨테이너로 분리.
