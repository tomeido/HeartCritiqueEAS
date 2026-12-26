# Heart & Critique (EAS-free Web2.5 Edition)

한국 커뮤니티의 공개 이야기를 읽고, 출처의 변화를 확인하고, 투표로 보존할 기록을 선택하는 아카이브입니다.

> Supabase 없이도 돌아갑니다 — `SUPABASE_*` 를 비워두면 **내장 로컬 DB(기본 엔진: Rust 재작성 SQLite 인 [Turso Database](https://github.com/tursodatabase/turso)) + 게스트 인증**으로 자동 폴백됩니다([5-1b 참고](#1-b-supabase-없이-실행-로컬-모드--rust-db-엔진)). 기존 Supabase 데이터는 `scripts/migrate_supabase_to_local.py` 로 통째로 이전할 수 있습니다.

## TheWitness v0.1

AINSpace 주민형 archivist로의 전환을 위한 첫 vertical slice가 함께 제공됩니다. 현재
`/.well-known/agent.json`은 A2A v1 Agent Card를, `/a2a`는 TheWitness JSON-RPC endpoint를
제공합니다. Event/Memory 분리, deterministic significance, Recall, daily Chronicle과
5개 SQLite 테이블이 구현되어 있으며 기존 이야기 조회 및 투표와 독립적으로 작동합니다.

실행 및 메시지 예시는 [`docs/THEWITNESS.md`](docs/THEWITNESS.md)를 참고하세요.

---

## 1. 공개 기록과 비공개 원문

공개 목록은 `stories`의 기존 기록을 보여 줍니다. 검색과 공유, 투표, 출처 재검사와 서명 검증을 지원합니다.
새 원문과 이미지는 별도의 비공개 저장소에 보관합니다. 원본 사이트에서 삭제되어도 공개 이야기로 전환하지 않습니다.
---

## 2. 시스템 아키텍처 (Architecture)

사용자는 지갑 없이 투표할 수 있습니다. 서버는 투표가 임계값에 도달한 글의 서명과 업로드를 처리합니다.

```text
[User] OAuth Social Login (Google) — Supabase 미설정 시 게스트 신원(HMAC 토큰) ➔ Vote 'Approve' (공론화 찬성)
   │
   ▼
[Backend/DB] Supabase(또는 내장 SQLite 로컬 백엔드) 테이블에 투표수 누적 & 중복 체크
   │
   ▼
[Trigger] 특정 사건의 'Approve' 투표수가 임계값(Threshold)을 달성하는 순간
   │
   ▼
[Crypto Agent Worker] 
   1. 해당 사건 데이터 + 인간 투표 로그를 JSON 데이터셋으로 묶음
   2. 에이전트의 프라이빗 키로 데이터셋에 암호화 서명(Sign) 추가
   3. Irys(구 Bundlr) SDK를 사용하여 Arweave에 영구 박제 (가스비 대납)
   │
   ▼
[Frontend UI] 박제가 완료되면 아위브 트랜잭션 ID(Tx ID) 링크를 화면에 영구 노출
```

### 디렉토리 구조 (Directory Structure)

```text
Docker
├── app (Python/FastAPI :8000)
│   ├── main.py               # FastAPI 진입점 + JSON-RPC A2A 엔드포인트
│   ├── routers/
│   │   ├── stories.py        # GET /api/stories[/{id}]
│   │   ├── votes.py          # POST /api/vote/{id}, GET /api/vote/{id}/status
│   │   ├── auth.py           # POST /api/auth/guest — 로컬 모드 게스트 신원 발급(Supabase 모드에선 404)
│   │   ├── stats.py          # GET /api/stats (대시보드 통계)
│   │   ├── feed.py           # GET /feed/*.xml (Atom 피드: all/archived/extreme/deleted)
│   │   └── transparency.py   # GET /api/transparency(정책 스냅샷), GET /api/verify/{id}(서명 검증)
│   └── services/
│       ├── originality.py    # 원글 선별 기준
│       ├── collector.py      # 선제 수집기 — RSS로 화제글 미리 캡처(본문+해시+삭제확률) → 삭제 감시
│       ├── preservation.py   # HTML·이미지 로컬 저장 및 무결성 검증
│       ├── volatility.py     # 삭제확률 예측기(결정적) — 캡처 우선순위·필터·UI 배지 랭킹 전용
│       ├── value.py          # 아카이브 가치 스코어러(결정적) — 캡처 우선순위·스팸 제외(docs/ARCHIVAL_CRITERIA.md)
│       ├── pii.py            # 구조화된 개인정보 패턴 검사 유틸리티
│       ├── wayback.py        # Wayback 위임 박제 — IA Save Page Now 큐(원본 삭제 대비 외부 스냅샷)
│       ├── proxyfetch.py     # 추적 불가(봇차단) 출처의 프록시 2차 관측 — soft 신호 전용(옵트인)
│       ├── tracker.py        # 출처/수집글 삭제 추적 + 적응형 재검사 스케줄(compute_next_check)
│       ├── nativetext.py     # tracker 텍스트 파이프라인 Rust 가속 래퍼 — 미설치 시 동작 동일 파이썬 폴백
│       ├── transparency.py   # 정책·가중치 실시간 스냅샷 + 박제물 서명 검증(docs/TRANSPARENCY.md)
│       ├── db.py             # Supabase 클라이언트 싱글톤 — SUPABASE_* 미설정 시 localdb 로 자동 폴백
│       ├── localdb.py        # 로컬 백엔드 (supabase-py 호환 서브셋, 스키마 자동 생성) — 기본 엔진
│       │                     #   pyturso(Rust 재작성 SQLite, 파일 포맷 호환), 미설치 시 sqlite3 폴백
│       ├── localauth.py      # 게스트 인증 — HMAC 서명 토큰 발급·검증 (로컬 모드 전용)
│       ├── dberrors.py       # APIError 단일 수입 지점 (postgrest 부재 환경 호환)
│       ├── crypto.py         # EC 키 서명·검증 (secp256k1 ECDSA-SHA256)
│       └── archive.py        # 스토리+투표 번들 → uploader 서비스 호출
├── uploader (Node.js/Irys :3000)
│   └── index.js              # POST /upload → Irys → Arweave Tx ID 반환
├── native/ (Rust, PyO3)      # hc_native — tracker 가시텍스트 추출+패턴 스캔 가속 (실측 8배, GIL 해제)
│   └── src/lib.rs            # Dockerfile 멀티스테이지에서 abi3 휠로 빌드·설치
└── static/
    └── index.html            # 프론트엔드 (Supabase JS + 바닐라 JS UI) — 글 공유(/s/<id>)·🧾영수증 PNG/QR 내보내기 포함
```

---

## 3. 핵심 기능 흐름 (Key Workflows)

### 1) 이야기 열람
- `GET /api/stories`에서 목록을 검색하고 `GET /api/stories/{id}`에서 본문과 출처 상태를 확인합니다.
- `POST /api/recheck/{id}`로 기존 공개 글의 출처를 다시 살펴볼 수 있습니다.

### 2) 투표 & 동적 임계값 (Threshold)
- 사용자가 구글 소셜 로그인 후 찬성(Approve) 투표를 누릅니다.
  - **로컬(SQLite) 모드**에선 로그인 대신 **게스트 신원**이 자동 발급됩니다: 프론트가 `POST /api/auth/guest`로 HMAC 서명 토큰을 받아 localStorage에 보관하고 같은 Bearer 경로로 투표합니다(중복 투표는 동일하게 DB UNIQUE로 차단, 401 시 1회 자동 재발급). 게스트 신원은 브라우저 단위라 OAuth만큼 강하지 않습니다 — 공개 운영엔 Supabase 모드 권장.
- **박제 임계값(Threshold)**:
  - 기본값은 `VOTE_THRESHOLD` (기본값: **3**). 단일 출처는 [services/threshold.py](file:///home/tomeido/HeartCritiqueEAS/services/threshold.py)의 `DEFAULT_THRESHOLD`입니다.
  - `DYNAMIC_THRESHOLD=true`로 활성화 시 활성 투표자 수에 비례하여 동적으로 조정됩니다.
  - 검열 신호(출처 글 삭제 감지, 언론 보도 격차 발생 등)가 감지되면 임계값이 최저 1표까지 낮아져, 본문이 완전히 사라지기 전에 박제되도록 유도합니다.

### 3) 암호화 서명 및 Arweave 박제 (Irys)
- 투표수가 임계값에 도달하는 즉시 백그라운드에서 `archive_story()`가 트리거됩니다.
- 에이전트의 개인키(`AGENT_PRIVATE_KEY`)를 통해 ECDSA 서명(secp256k1 SHA-256)을 생성하여 데이터 신뢰성을 보장합니다.
- Node.js 기반의 `uploader` 컨테이너가 Irys SDK를 사용해 데이터를 Arweave에 업로드하고 트랜잭션 ID(Tx ID)를 받아 Supabase에 반영합니다.

### 4) 선제 수집 & 삭제 감시 (Collector + Tracker) — "사라지기 전에 잡는다"
- `COLLECTOR_ENABLED=true`이면 RSS와 공개 목록에서 발견한 URL을 영속 대기열에 넣고 원문을 확인합니다.
- `COLLECTOR_ORIGINALS_ONLY=true`이면 직접 경험·창작·비교가 담긴 글을 선별합니다. 본문은 비공개 DB에, HTML·지원 이미지와 해시 기록은 `data/captures`에 저장합니다. 파일 저장 상한은 기본 10GiB입니다.
- **Tracker** (`compute_next_check` 적응형 주기): 캡처/출처 URL을 재방문해 삭제를 감지합니다. **HTTP 404/410(hard 삭제)**가 확인되면 `hard_deleted_at`을 기록합니다 — 이것이 '확정 삭제' 신호입니다. 본문 패턴·메인 리다이렉트 같은 *soft 신호*는 오탐(살아있는 글의 정상 UI에 매치) 가능성이 있어 자동 박제 트리거로 쓰지 않습니다.

**수집 사이트 확인:** 화면 상단의 **수집 사이트**에서 사이트명·게시판·도메인을 검색하고,
수집 대상 / 확인 필요 / 수집 제외로 필터링할 수 있습니다. 수집 방식, 마지막 확인 시각,
새 링크·캡처 건수와 오류 사유를 함께 표시합니다. 가벼운 공개 API는 `GET /api/sources`입니다.

카탈로그는 **23개 사이트·26개 목록**, 자동 수집 대상은 **12개 사이트·15개 목록**입니다.
인벤 오픈이슈갤러리·루리웹 유머 베스트·퀘이사존 자유게시판을 추가했습니다.
접근 제한 또는 허가가 필요한 11개 목록은 사유를 표시하고 자동 수집에서 제외합니다. 전체 게시판과 동작 설명은
[수집 사이트 안내](docs/COMMUNITY_SOURCES.md), 단일 설정 목록은
[`services/community_sources.py`](services/community_sources.py)를 참고하세요.

보존물 검증과 Wayback/Common Crawl 과거 사본 복구 명령은
[커뮤니티 아카이빙 운영 안내](docs/COMMUNITY_ARCHIVING_OPERATIONS.md)에 있습니다.

### 5) Wayback Machine 위임 박제 (Wayback)
- `WAYBACK_ENABLED=true` 설정 시 작동합니다.
- 수집된 출처 URL을 Internet Archive(IA)의 Save Page Now API에 대기열(Queue) 형태로 위임 요청합니다.
- 이를 통해 크롤링 차단 우회 및 공인된 외부 스냅샷 링크(`archive_url`)를 확보하고, 스토리 조회 시 제공합니다.

### 6) 글 공유 & 영수증 내보내기 (Frontend Share / Export)

별도 백엔드 없이 **클라이언트 사이드(`static/index.html`)에서만** 동작하는 두 가지 내보내기 기능입니다.

- **🔗 공유**: 각 글마다 OG 미리보기가 붙는 영속 링크 `/s/<id>`를 복사하거나 네이티브 공유 시트로 전달합니다. 주소창은 글을 열 때 `#story=<id>`로 동기화되어 새로고침·뒤로가기·딥링크가 가능합니다.
- **🧾 영수증**: 글을 *영수증 형태의 PNG 이미지*로 저장합니다. 외부 렌더 라이브러리 없이 **순수 `<canvas>`**로 그립니다.
  - **상단 QR 코드** — 박제된 글이면 *Arweave 영구 원본*(`gateway.irys.xyz`/devnet) 주소를, 아직 박제 전이면 *글 영속링크*(`/s/<id>`)를 가리킵니다. QR 아래에 해당 URL을 텍스트로도 인쇄합니다.
  - **하단 본문** — 글 내용을 영수증체 작은 글씨로(한글 글자 단위 자동 줄바꿈) 출력하고, 그 위에 메타 영수증 행(분류·발행일·글번호·출처/삭제 수·박제 Tx 또는 투표 현황·체인)과 가짜 바코드·위아래 절취선(톱니)을 그려 실제 영수증 질감을 냅니다.
  - **QR 인코더**(`qrcode-generator`)는 버튼 클릭 시점에 jsdelivr CDN에서 **1회 지연 로드**하며 **SRI 해시로 고정**(변조 시 실행 거부)합니다. 로드/생성에 실패하면 QR 대신 링크 박스로 우아하게 폴백합니다.
  - **저장 방식**: 데스크톱은 `<a download>`로 바로 다운로드, 터치 기기(특히 iOS)는 파일 공유 시트(`navigator.share({files})`)로 사진·파일에 저장합니다.
  - **안전장치**: 동시 호출 차단, 본문 줄 수 클램프(브라우저 캔버스 32767px 한계 회피), QR 입력 길이 가드, `toBlob→toDataURL` 폴백.

### 7) 이야기 검색 (Search)
- 목록 헤더의 🔍 검색창에 키워드를 입력하면 (로드된 목록이 아니라) **전체 아카이브를 서버에서 검색**합니다(`GET /api/stories?q=`). 본문(`body`)과 시적 사유(`poetic_reason`)를 대소문자 무시 **부분일치**로 매칭합니다.
- 입력 문자열은 PostgREST 필터 구조 문자(`* % _ , ( ) \ "`)를 제거(`_sanitize_search`)해 **필터 인젝션·와일드카드 누수를 차단**한 뒤 `or_(body.ilike.*kw*,poetic_reason.ilike.*kw*)`로 질의합니다.
- 프론트엔드는 300ms 디바운스(+Enter 즉시 실행)로 호출하며, 결과 수·빈 결과 안내·지우기(✕)를 표시합니다. 기존 카테고리 필터 칩은 검색 결과 위에 그대로 적용됩니다.

### 8) 아카이브 가치 선별 (Archival Value Scoring)
- `services/value.py`가 **"사라지면 아까운 정도"를 0~10 결정적 점수**로 평가합니다(기준 연구: `docs/ARCHIVAL_CRITERIA.md` — 셸렌버그 증거/정보가치, 유일성, DocNow 윤리 하한). 1인칭 직접 경험·물증(녹취/영수증/CCTV)·공익 제보(실명+고발)·내부고발·소비자 안전·목격 미담은 가산, 질문글·기사 펌글·한 줄 글은 감산됩니다.
- 수집기는 광고·거래 글을 제외합니다. 원글 선별 모드에서는 원글 점수와 대기 시간을 함께 고려하고, 일반 모드에서는 삭제 위험과 가치 점수를 더해 정렬합니다.
- 원칙: volatility와 동일하게 점수는 **우선순위·표시 전용** — 박제 결정·투표 임계값에는 절대 주입하지 않습니다. 가중치는 `VALUE_W_*`로 튜닝하며 현재 적용값은 `GET /api/transparency`로 공개됩니다.

### 9) 프록시 관측 (추적 불가 사이트 2차 채널, 옵트인)
- fmkorea 등 봇차단으로 "🚫 삭제 추적 불가"였던 출처를 `services/proxyfetch.py`가 렌더링 프록시(기본 Jina Reader)로 2차 관측합니다. 직접 관측이 봇차단으로 실패했을 때만 발동합니다.
- **soft 신호 전용 설계**: 절대 hard(404/410)를 만들지 않아 임계값 인하에 영향이 없고, 배지·표시만 정확해집니다. 프록시 관측에 성공하면 추적 불가 라벨이 해제됩니다.
- 기본 꺼짐(`PROXY_FETCH_ENABLED=false`) — 출처 URL이 프록시 사업자에 전달되는 트레이드오프가 있어 옵트인이며, 이 한계는 `docs/TRANSPARENCY.md`에 공개되어 있습니다.

### 10) 투명성·검증 — "우릴 믿지 말고 검증하라"
- `GET /api/transparency`: 서버가 **지금 실제로 적용 중인** 정책·가중치·활성 모듈·에이전트 공개키의 실시간 스냅샷. 문서(`docs/TRANSPARENCY.md`)의 '약속'과 대조하면 약속 위반이 드러나는 구조입니다.
- `GET /api/verify/{story_id}`: 박제된 글의 Arweave 번들을 허용 게이트웨이에서 직접 받아 ECDSA(secp256k1-SHA256) 서명을 검증하고, **박제 이후 DB 본문이 몰래 바뀌지 않았는지**까지 대조합니다(`body_matches_db`). 서버 없이 재현하는 절차는 `docs/TRANSPARENCY.md` 참고.
- 출처 citation에 `content_fingerprint`(첫 생존 확인 시점 본문의 sha256)가 노출되어, 원문 재공개 없이 "그 시각에 그 내용이 존재했음"을 제3자가 대조할 수 있습니다.
- 프론트 하단의 접이식 **투명성 패널**이 같은 스냅샷을 사람이 읽는 여러 섹션으로 렌더하고, 박제된 글 상세의 "🔐 박제 무결성 검증" 카드는 브라우저에서 서명 검증 + 박제본↔화면 본문 대조를 독립 수행합니다.
- **'목격한 삭제'만 임계값 인하**: 살아있는 원본을 직접 확인(기준선 캡처)한 뒤의 hard 404/410/403 만 박제 임계값을 낮춥니다 — 첫 접촉부터 죽어 있던 링크(오탐 구분 불가)는 배지 전용. 기존 복원 글의 죽은 원본은 collector 의 생전 목격 기록을 기준선으로 승계합니다.

### 11) Supabase 없이 동작 (로컬 모드: Rust DB 엔진 + 게스트 인증)
- `SUPABASE_*` 미설정(또는 `DB_BACKEND=local`) 시 `services/db.get_db()`가 `services/localdb.py`로 자동 폴백합니다. supabase-py 쿼리 인터페이스의 사용 서브셋(에러코드 `23505`/`23503`, `or_` 중첩 필터, PostgreSQL식 NULLS 정렬, `count=exact`, RPC 등)을 그대로 재현해 **라우터·tracker·cleanup 코드 무수정**으로 동작하며, 전체 마이그레이션이 적용된 스키마를 자동 생성합니다.
- 저장 엔진은 기본이 **pyturso**(Turso Database — SQLite 를 Rust 로 재작성한 인프로세스 DB, SQLite 파일 포맷·핫 WAL 양방향 호환)이고, 미설치 환경은 stdlib `sqlite3`(C)로 자동 폴백합니다(`LOCAL_DB_ENGINE`으로 강제 가능). 같은 DB 파일을 두 엔진이 그대로 공유하므로 엔진 전환에 변환이 필요 없습니다.
- 인증은 게스트 토큰(`services/localauth.py`)으로 대체되고, `/api/config`의 `auth_mode: "guest"`를 보고 프론트가 자동 전환합니다. 기존 Supabase 배포는 무변경(env 있으면 기존 경로). 계약은 `tests/test_localdb.py`가 **두 엔진 파라미터라이즈**로 고정합니다. 실행법은 [5-1b](#1-b-supabase-없이-실행-로컬-모드--rust-db-엔진) 참고.
- 기존 Supabase 데이터 이전: `docker compose build app && docker compose run --rm --no-deps app python scripts/migrate_supabase_to_local.py` (읽기 전용 export → 자연키 upsert, 재실행 안전, 행 수 대조 리포트).

### 12) 성능 — tracker 텍스트 파이프라인 Rust 가속 (`native/`)
- 출처 삭제 감시의 CPU 핫패스(가시텍스트 추출 + 삭제/차단/봇 패턴 매칭)를 Rust(`hc_native`, PyO3 + regex crate)로 가속: 실측 **8배**(80KB 페이지 14.8ms→1.9ms), GIL 해제 실행으로 async 이벤트 루프 스톨 제거.
- 탐지 패턴의 단일 출처는 여전히 `tracker.py`의 `re.compile` — `.pattern` 문자열을 그대로 전달하므로 패턴 수정이 자동 반영됩니다. `hc_native` 미설치·패턴 비호환·`NATIVE_TEXT_ENABLED=false`면 **동작 동일한 파이썬 폴백**으로 조용히 전환됩니다(패리티는 `tests/test_nativetext.py`의 픽스처+퍼즈 200케이스가 고정).

### 13) 개인 아카이브
- **🗳 내 투표(`GET /api/my/votes`)**: 로그인 계정으로 투표한 글만 모아 보는 개인 아카이브 필터 — 내 결단이 박제로 남는 과정을 추적할 수 있습니다.

---

## 4. 환경 변수 설정 (Environment Variables)

프로젝트를 실행하려면 루트 디렉토리에 `.env` 파일을 만들고 아래 변수들을 설정해야 합니다.

| 변수명 | 필수 여부 | 기본값 | 설명 |
|---|---|---|---|
| `SUPABASE_URL` | 선택 | - | Supabase 프로젝트 URL. **미설정 시 SQLite 로컬 백엔드 + 게스트 인증으로 자동 폴백** (아래 'Supabase 없이 실행' 참고) |
| `SUPABASE_ANON_KEY` | Supabase 사용 시 | - | 클라이언트(프론트엔드)용 Supabase Anon Key |
| `SUPABASE_SERVICE_ROLE_KEY` | Supabase 사용 시 | - | 서버 사이드 관리자 권한용 Service Role Key |
| `DB_BACKEND` | 선택 | 자동 | `local`(로컬 강제) 또는 `supabase`(강제). 미설정 시 SUPABASE_* 유무로 자동 판별 |
| `LOCAL_DB_PATH` | 선택 | `data/heartcritique.db` | 로컬 모드 DB 파일 경로 (Docker에선 `./data` 볼륨에 영속) |
| `LOCAL_DB_ENGINE` | 선택 | 자동(`turso`) | 로컬 모드 저장 엔진: `turso`(Rust, pyturso) 또는 `sqlite`(C stdlib). pyturso 미설치 시 자동 `sqlite` 폴백 — 파일 포맷이 같아 두 엔진이 한 파일을 공유 |
| `GUEST_TOKEN_SECRET` | 선택 | 자동 생성 | 게스트 토큰 HMAC 비밀키. 미설정 시 데이터 디렉터리 `guest_secret` 파일에 자동 생성·영속 |
| `GUEST_RATELIMIT_PER_IP` | 선택 | `10` | 게스트 신원 발급(로컬 모드) IP당 윈도우 내 상한 |
| `AGENT_PRIVATE_KEY` | **필수** | - | 에이전트 Ethereum 개인키 (서명 및 Irys 가스비 대납용) |
| `IRYS_NETWORK` | 선택 | `devnet` | `devnet`(약 60일 임시 저장) 또는 `mainnet`(영구 저장, 가스비 소모). `devnet` 모드 시 UI에 임시 배지가 표시됩니다. |
| `VOTE_THRESHOLD` | 선택 | `3` | 박제 트리거에 필요한 기본 투표수 |
| `DYNAMIC_THRESHOLD` | 선택 | `true` | 활성 투표자 수 및 검열 신호에 따라 임계값 동적 변동 여부 |
| `COLLECTOR_ENABLED` | 선택 | `false` | RSS·공개 목록 선제 수집기 활성화 여부 (`migrations/006` 및 `013` 필요) |
| `COLLECTOR_ORIGINALS_ONLY` | 선택 | 코드 `false`, 예시 설정 `true` | 직접 경험이나 창작이 담긴 원문 선별. Supabase에서는 `014_capture_selection.sql` 적용 |
| `CAPTURE_ROOT` | 선택 | `data/captures` | 비공개 파일 보존 경로 |
| `CAPTURE_MAX_STORE_BYTES` | 선택 | `10737418240` | 캡처 파일 용량 상한 |
| `CAPTURE_MIN_FREE_BYTES` | 선택 | `536870912` | 최소 여유 공간 |
| `RATELIMIT_ENABLED` / `RATELIMIT_WINDOW_SEC` | 선택 | `true` / `600` | 게스트 신원 발급과 재검사·검증 요청의 IP별 제한 및 적용 시간(초) |
| `STORY_CLEANUP_MAX_VOTES` | 선택 | 임계값-1 | 이 표 수 이하의 오래된 미박제 글만 정리. 기존 복원글(`from_capture`)은 항상 보존 (`migrations/010` 권장) |
| `WAYBACK_ENABLED` | 선택 | `false` | Internet Archive Wayback Machine 백업 위임 활성화 여부 (`migrations/007` 필요) |
| `IA_ACCESS_KEY` | Wayback 사용 시 | - | Internet Archive S3 Access Key |
| `IA_SECRET_KEY` | Wayback 사용 시 | - | Internet Archive S3 Secret Key |
| `PROXY_FETCH_ENABLED` | 선택 | `false` | 봇차단 출처의 프록시 2차 관측. soft 신호 전용 — 임계값 영향 없음. 출처 URL이 프록시 사업자에 전달됨(옵트인) |
| `PROXY_FETCH_BASE` / `PROXY_FETCH_API_KEY` | 선택 | Jina Reader / - | 렌더링 프록시 교체·인증(키 없이도 동작, 낮은 레이트리밋) |
| `VALUE_W_*` | 선택 | `value.py` 참고 | 가치 스코어러 가중치(캡처 우선순위 전용, 박제 결정 미주입). 적용값은 `/api/transparency`로 공개 |
| `VERIFY_CACHE_TTL` | 선택 | `600` | `/api/verify` 결과 캐시(초) — 게이트웨이 GET 남용 방지 |
| `NATIVE_TEXT_ENABLED` | 선택 | `true` | tracker 텍스트 파이프라인 Rust 가속(`native/`의 `hc_native`, Docker 빌드 포함). 실측 8배 + GIL 해제. 미설치·비호환 시 동작 동일한 파이썬 자동 폴백 |

---

## 5. 실행 및 개발 가이드 (Getting Started)

### 1) 빠른 시작 (Docker Compose)

가장 간단하게 시스템을 실행하는 방법입니다. FastAPI 백엔드, Node.js 업로더, DB(Supabase 또는 내장 로컬 DB — 기본 Rust 엔진)가 유기적으로 연결됩니다. Supabase 를 쓰지 않을 거라면 2번(스키마 실행) 단계를 건너뛰고 [1-b](#1-b-supabase-없이-실행-로컬-모드--rust-db-엔진)를 따르세요.

```bash
# 1. 환경변수 파일 생성 및 작성
cp .env.example .env

# 2. Supabase SQL Editor 에서 아래 스키마 스크립트들을 순서대로 실행 (멱등성 보장)
# - supabase_schema.sql
# - supabase_migration_2026-06.sql                  (원자적 cleanup RPC 등 2026-06 갱신)
# - migrations/006_captured_posts_and_adaptive.sql  (선제 수집/적응형 추적)
# - migrations/007_wayback_snapshots.sql            (선택: Wayback 위임)
# - migrations/008_poetic_reason_and_volatility.sql (박제 사유/휘발성 점수)
# - migrations/009_capture_promotion_bridge.sql     (삭제 확인 시각 및 과거 기록 호환)
# - migrations/010_cleanup_preserve_captures.sql     (기존 복원 기록 보호)
# - migrations/011_value_score.sql                   (원문 가치 점수)
# - migrations/012_story_value_score.sql             (기존 공개 글 가치 점수)
# - migrations/013_discovery_queue.sql               (영속 발견 큐·원문 보존물 참조)
# - migrations/014_capture_selection.sql             (원글 선별 및 기존 참조 보호)

# 3. Docker 컨테이너 빌드 및 실행
docker compose up -d

# 4. 로그 확인
docker compose logs -f app
```

### 1-b) Supabase 없이 실행 (로컬 모드 — Rust DB 엔진)

Supabase 프로젝트가 없어도 전체 기능이 동작합니다. `.env` 에서 `SUPABASE_URL` /
`SUPABASE_ANON_KEY` / `SUPABASE_SERVICE_ROLE_KEY` 를 **비워두면**:

- **DB**: `services/localdb.py` 가 로컬 파일(`./data/heartcritique.db`, `LOCAL_DB_PATH`로 변경 가능)에
  동일한 스키마(전체 마이그레이션 적용 상태)를 자동 생성합니다. Supabase SQL Editor 단계가 필요 없습니다.
  저장 엔진은 기본이 **pyturso(Turso Database)** — SQLite 를 Rust 로 재작성한 인프로세스 DB 로,
  SQLite 파일 포맷과 완전 호환이라 기존 SQLite 파일도 변환 없이 그대로 씁니다
  (미설치 시 stdlib `sqlite3` 자동 폴백, `LOCAL_DB_ENGINE`으로 강제 선택 가능).
  참고: turso 엔진은 DB 파일을 프로세스 단위로 독점 잠금하므로 앱 가동 중에는 다른 프로세스가
  같은 파일을 열 수 없습니다 — 가동 중 점검은 파일 사본을 떠서 하세요(사본은 stdlib sqlite3 로도 열림).
- **인증**: Google OAuth 대신 **게스트 인증**이 켜집니다. 브라우저가 `POST /api/auth/guest` 로
  HMAC 서명 토큰을 받아 투표합니다(UI 우측 상단에 '게스트' 배지 표시).
  게스트 신원은 브라우저 단위라 OAuth 만큼 중복투표에 강하지 않습니다.
- **백그라운드 루프**(tracker/collector/cleanup)와 박제(Irys)·검증(/api/verify)은 그대로 동작합니다.

```bash
cp .env.example .env      # SUPABASE_* 는 비워두고 서명·보존 설정 확인
docker compose up -d      # ./data 볼륨에 DB 파일 영속
```

**기존 Supabase 배포에서 갈아타기** — 데이터 전체(스토리·투표·수집글·Wayback 큐)를
로컬 DB 로 이전한 뒤 `DB_BACKEND=local` 로 전환합니다(원본 Supabase 는 읽기만 하므로 무변경):

```bash
docker compose build app               # 마이그레이션 스크립트가 든 최신 이미지 먼저 빌드
docker compose stop app                # 이전 중 델타 쓰기 방지
docker compose run --rm --no-deps app python scripts/migrate_supabase_to_local.py
echo 'DB_BACKEND=local' >> .env        # SUPABASE_* 는 남겨둬도 됨(local 이 우선)
docker compose up -d app
```

알아둘 것: ① 스크립트 재실행(델타 흡수)은 원본의 *추가/수정*만 반영하고 *삭제*는
미러링하지 않으므로(유령 행 잔존 가능) 앱을 멈춘 상태의 1회 실행이 정석입니다.
② 이전된 투표의 user_id 는 기존 Google OAuth 신원 그대로라, 게스트 인증 전환 후
같은 사람이 새 게스트 신원으로 다시 투표하는 것까지 막지는 못합니다.

이미 Supabase 를 쓰던 배포는 전환 전까지 아무 변화 없습니다(환경변수가 있으면 기존 경로 그대로).

### 2) 로컬 개발 모드 (Docker 없이)

백엔드 파이썬 서버나 Node uploader를 개별적으로 수정하며 개발할 때 유용합니다.

**파이썬 백엔드 실행:**
```bash
pip install -r requirements.txt
uvicorn main:app --reload --port 8000
```

**Irys 업로더 단독 실행:**
```bash
cd uploader
npm install
node index.js
```

---

## 6. 운영 및 모니터링 (Operations)

- **단일 프로세스 실행 권장**: 백그라운드 스케줄러(Collector, Tracker, Cleanup) 및 인메모리 캐시/레이트리밋 구조로 인해 `--workers 1`로 실행되어야 합니다. 수평 확장이 필요할 경우 백그라운드 루프를 독립된 컨테이너로 분리하십시오.
- **디재스터 복구 및 DB 초기화**: `supabase_schema.sql`은 멱등하게 설계되어 재실행해도 기존 데이터를 덮어쓰지 않습니다. DB를 완전히 초기화하려면 [supabase_reset.sql](file:///home/tomeido/HeartCritiqueEAS/supabase_reset.sql)을 실행하십시오. (🚨 주의: 데이터 영구 삭제) **로컬(SQLite) 모드**의 초기화는 컨테이너 중지 후 `./data/heartcritique.db`(및 WAL 파일)를 삭제하면 됩니다 — `data/guest_secret`까지 지우면 기존 게스트 토큰도 무효화됩니다.
- 게스트 신원 발급과 출처 재검사·보존 기록 검증에는 IP별 요청 한도가 적용됩니다. 설정은 `.env.example`을 참고하세요.

---

## 7. 테스트 (Testing)

로컬에서 단위 테스트를 수행하여 로직(서명 검증, 임계값 계산, Wayback 백오프, 로컬 DB 계약, Rust 패리티 등)의 안정성을 검증할 수 있습니다.

```bash
python -m pip install -r requirements-dev.txt
python -m pytest -q
```

`pytest.ini`는 단위 테스트 경로를 `tests/`로 제한하여 운영 `data/`와 로컬 연구 파일을 탐색하지 않습니다.
또한 [pytest-socket](https://github.com/miketheman/pytest-socket)의
`--disable-socket --allow-unix-socket`을 기본 적용하여 테스트 모듈 수집과 실행 중 Python의
TCP/UDP 소켓 생성과 `getaddrinfo`·`gethostbyname` 조회를 차단합니다. asyncio 내부 통신에 필요한 Unix 소켓은
허용하며, HTTP·DNS 응답은 fixture/mock으로 제공합니다.
`tests/conftest.py`의 수집 훅은 `--collect-only`에도 차단을 적용하고 수집 종료·오류 시
원래 소켓 함수를 복원합니다. 테스트별 marker/fixture와 `--allow-hosts` 예외는 실행 단계에만
적용됩니다. `--force-enable-socket`이나 `--disable-socket` 기본 옵션 제거는 수집 차단도 해제합니다.
`tests/test_offline_ci.py`는 실제 하위 pytest에서 수집 시 차단·복원과 asyncio 실행을 검증합니다.
이 설정은 초기 플러그인·conftest 로딩과 세션 시작 훅, 별도 외부 프로세스·네이티브 라이브러리까지
격리하는 방화벽은 아닙니다.

`tests/conftest.py`는 앱을 import하기 전에 `.env` 로딩을 끄고, 상속된 DB·인증·외부 서비스
설정을 테스트용으로 덮어씁니다. 기본 DB와 Witness DB는 메모리를 사용하고, 게스트 인증은
고정된 테스트 값을 사용하며 서명키·외부 서비스 키와 백그라운드 작업은 비활성화합니다.
따라서 일반 `python -m pytest -q`에도 이 격리가 적용됩니다. dotenv 차단을 지원하는
`python-dotenv>=1.2`는 개발 의존성으로 지정합니다. 개별 테스트는 fixture/monkeypatch로
필요한 설정을 바꿀 수 있으며, `NATIVE_TEXT_ENABLED`는 보존해 비활성화된 native 검증이
필수 CI에서 실패하도록 합니다.
`tests/test_test_environment.py`는 빈 환경과 합성 설정을 주입한 하위 pytest에서 수집 단계부터 이 동작을 검증합니다.

- `tests/test_localdb.py` — SQLite·Turso 로컬 백엔드의 supabase-py 호환 계약(에러코드·필터·정렬·RPC) 고정. Turso가 없으면 해당 엔진 테스트는 `skipped`로 표시됩니다.
- `tests/test_nativetext.py` — Rust 텍스트 파이프라인과 파이썬 폴백의 결과 완전 일치(픽스처+퍼즈 200케이스). `hc_native`가 없으면 Rust 패리티 테스트는 `skipped`로 표시됩니다.

### 외부 서비스 없이 CI 재현

[기본 CI](.github/workflows/unit.yml)는 push·pull request마다 Python 3.12에서
네이티브 wheel을 빌드·설치하고 전체 단위 테스트를 실행합니다. 별도 Node 22 작업은
업로더의 문법만 검사합니다. 실제 Supabase·업로드나 저장소 secrets는 필요하지
않으며, DB·HTTP는 메모리/임시 fixture와 mock으로 검증합니다.

Python 3.12, Rust 1.96.1(`rustup`), Node 22가 준비된 환경에서:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.txt 'maturin>=1.5,<2'
RUSTUP_TOOLCHAIN=1.96.1 .venv/bin/python -m maturin build \
  --locked --release --manifest-path native/Cargo.toml --out native/target/wheels
.venv/bin/python -m pip install --force-reinstall native/target/wheels/*.whl
.venv/bin/python -m pip check
env -i PATH="$PATH" PYTHON_DOTENV_DISABLED=1 \
  DB_BACKEND=local LOCAL_DB_PATH=:memory: GUEST_TOKEN_SECRET=ci-test-secret \
  AGENT_PRIVATE_KEY= NATIVE_TEXT_ENABLED=true TRACKER_ENABLED=false \
  AUTO_HUNT_ENABLED=false STORY_CLEANUP_ENABLED=false \
  .venv/bin/python -m pytest -q --require-native-backends
node --check uploader/index.js
```

`--require-native-backends`는 `hc_native`·Turso 로딩과 실제 백엔드 선택을 확인하여
미설치·로드 실패·폴백을 실패로 처리합니다. 테스트 실행 중 skip뿐 아니라 모듈 수집
중 skip도 실패로 처리하므로, 다른 테스트가 통과해도 생략된 필수 검증을 숨길 수 없습니다.
`tests/test_required_backends.py`는 두 skip 경로를 실제 pytest 종료 코드로 검증합니다.
필수 검증을 건너뛴 결과를 성공으로 보고하지 않도록 CI에서 이 옵션을 항상 사용합니다.
위 재현 명령은 테스트 공통 격리에 더해 상속 환경 전체를 비워 기타 로컬 튜닝 설정도 제외합니다.
Node 문법 검사는 npm 설치나 업로더 실행이 필요하지 않으며, 브라우저 UI 검증은 포함하지 않습니다.

---

## 8. 주요 API 엔드포인트 (API Reference)

- **스토리 목록 조회** (`q`로 본문·시적 사유 부분일치 검색, `limit`으로 개수 조절)
  ```bash
  curl http://localhost:8000/api/stories
  curl "http://localhost:8000/api/stories?q=택시&limit=200"   # 키워드 검색(전체 아카이브 대상)
  ```
- **대시보드 통계 집계**
  ```bash
  curl http://localhost:8000/api/stats
  ```
- **게스트 신원 발급 + 투표 (로컬 모드 전용 — Supabase 모드에선 404)**
  ```bash
  TOKEN=$(curl -s -X POST http://localhost:8000/api/auth/guest | python3 -c "import sys,json;print(json.load(sys.stdin)['token'])")
  curl -X POST http://localhost:8000/api/vote/<story_id> -H "Authorization: Bearer $TOKEN"
  ```
- **투명성 스냅샷 / 박제 검증 / 글 공유 링크**
  ```bash
  curl http://localhost:8000/api/transparency          # 지금 적용 중인 정책·가중치
  curl http://localhost:8000/api/verify/<story_id>     # 서명 검증 + DB 본문 대조 (/api/recheck 와 per-IP 레이트리밋 공유)
  curl -i http://localhost:8000/s/<story_id>           # OG 미리보기 + SPA 리다이렉트 (5분 공용 캐시)
  ```
- 수집 사이트와 최근 보존 결과는 `GET /api/sources`에서 확인합니다. 별도의 TheWitness 메시지 API는 [TheWitness 안내](docs/THEWITNESS.md)를 참고하세요.

---


## 9. 영수증 샘플
<img width="1152" height="2900" alt="heart-critique-receipt-0a945a2c" src="https://github.com/user-attachments/assets/7977b8b7-f74b-4898-b1a8-8b0de3ace35d" />
<img width="1152" height="2622" alt="heart-critique-receipt-e136403b" src="https://github.com/user-attachments/assets/27143db1-06cf-4be8-bbe5-b9fa92ff43e9" />

---



## 10. 영상


https://github.com/user-attachments/assets/5bb99954-6c67-4204-9ff4-72f7c41a9db4
