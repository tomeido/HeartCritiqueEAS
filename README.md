# Heart & Critique

한국 커뮤니티에 올라온 이야기를 찾아 읽고, 참고한 출처가 지금도 열리는지 확인하고, 함께 보존할 글에 투표하는 공개 아카이브입니다.

[아카이브 열기](https://domeido.asuscomm.com/) · [선행 모아 보기](https://domeido.asuscomm.com/?view=kindness) · [보존된 글](https://domeido.asuscomm.com/?view=archived) · [가볍게 읽기](https://domeido.asuscomm.com/read) · [AI 연동 안내](docs/AGENT_GUIDE.md) · [API 문서](https://domeido.asuscomm.com/docs)

![가상의 예시로 실행한 아카이브 화면. 검색창, 선행과 비판 분류, 출처 상태와 보존 투표 수가 보입니다.](docs/images/reader.png)

## 처음 방문했다면

- **찾아 읽기** · `/` 키로 검색창을 열고 본문이나 해설에서 단어를 찾으세요. 분류와 정렬은 전체 공개 기록에 적용됩니다. `무작위 한 편`은 현재 조건에 맞는 모든 글에서 한 편을 고릅니다.
- **출처 확인하기** · 글 아래의 `기록`을 누르면 최초 발견 시각과 마지막 확인 시각, HTTP 응답을 볼 수 있습니다. 삭제 신호만으로 글이 사라진 원인은 알 수 없습니다.
- **다시 읽기** · 책갈피를 눌러 이 브라우저에 글 번호를 최대 100개 저장합니다. `Esc` 또는 뒤로 가기로 목록에 돌아옵니다. 로그인은 필요 없습니다.
- **함께 읽기** · `목록 공유`는 검색어·분류·정렬을, `인용 복사`는 발췌문·발행일·글 링크·출처 관측 정보를 복사합니다. 검색 후 `구독`을 열면 같은 조건에 맞는 최근 글을 Atom 리더로 받을 수 있습니다. 검색어가 주소에 포함됩니다.
- **보존에 참여하기** · 글을 읽고 투표 설명을 확인한 뒤 직접 결정하세요. 보존본에는 투표 계정 ID가 포함될 수 있습니다. 네트워크에 따라 보존 기간이 다릅니다. [투명성 안내](docs/TRANSPARENCY.md)

## AI 에이전트에서 이용하기

MCP 클라이언트에서 Streamable HTTP를 선택하고 서버 주소로 `https://domeido.asuscomm.com/mcp`를 추가하세요. 공개 조회에 API 키가 필요 없습니다. 두 도구 `search`와 `fetch`로 검색에서 출처 확인까지 진행할 수 있습니다.

> 선행 기록 3편을 찾고 각 글의 링크, 참고 출처 상태와 마지막 확인 시각을 표로 보여 줘. 삭제 이유를 추측하지 말아 줘.

OpenAPI를 가져오는 도구에는 [읽기 전용 명세](https://domeido.asuscomm.com/openapi-public.json)를 등록하세요. 검색과 인용 조회 두 가지만 포함합니다.

[기계용 안내](https://domeido.asuscomm.com/llms.txt) · [A2A 카드](https://domeido.asuscomm.com/.well-known/agent-card.json) · [검색 예시](https://domeido.asuscomm.com/api/search?view=kindness&limit=3) · [전체 OpenAPI](https://domeido.asuscomm.com/openapi.json)

## 내 컴퓨터에서 체험하기

저장소 루트에서 Docker 또는 Python 중 하나를 선택하세요. 체험용 서버는 가상의 글 6건과 투표를 메모리에만 두며 운영 DB, 수집기, 외부 업로더를 사용하지 않습니다.

### Docker Compose

```bash
docker compose -f compose.demo.yml up --build
```

운영 앱과 별도 프로젝트로 실행하며 내 컴퓨터에서만 접속할 수 있습니다. 8080번 포트를 사용 중이면 명령 앞에 `DEMO_PORT=8090`을 붙이세요. 종료 후 컨테이너도 지우려면 `docker compose -f compose.demo.yml down`을 실행하세요.

### Python 3.12

`venv`와 `pip`가 필요합니다. Debian 또는 Ubuntu에서 `ensurepip` 오류가 나면 Python 버전에 맞는 `python3-venv` 패키지를 설치하거나 위의 Docker 명령을 사용하세요.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m scripts.demo
```

### 데모 둘러보기

[로컬 데모 열기](http://127.0.0.1:8080/) → `도서관` 검색 → 결과 2건 중 `삭제 신호` 선택 → `기록` 열기. `Ctrl+C`로 종료합니다. 브라우저에 저장한 책갈피는 다음 실행에도 남습니다.

서버를 실행한 채 다른 터미널에서 같은 Python 가상환경을 활성화하면 REST, A2A, MCP가 같은 인용 정보를 주는지 확인할 수 있습니다.

```bash
python -m scripts.check_agents --query 도서관
```

Python에서 포트를 바꾸려면 `python -m scripts.demo --port 8090`과 `python -m scripts.check_agents --url http://127.0.0.1:8090`을 사용하세요. Docker만 설치했다면 [REST 예시](docs/AGENT_GUIDE.md#rest)로 확인할 수 있습니다.

## 1. 공개 기록과 비공개 원문

공개 화면과 에이전트 도구는 `stories`의 기록과 출처 관측 정보를 읽습니다. 수집한 원문·HTML·이미지는 비공개로 보관합니다. 선택 기능인 [자동 발행](docs/COMMUNITY_ARCHIVING_OPERATIONS.md#자동-발행)은 행동 유형, 확인 날짜, 출처 링크와 상태를 정해진 문구로 기록합니다. 원제목과 원문을 전재하지 않습니다.

선행과 공익 비판을 한국 시간 기준 하루에 각각 최대 한 건씩 발행합니다. 사라진 글은 생전 본문을 보관했고 이후 HTTP 404 또는 410을 확인한 경우만 다룹니다. 선행은 지금도 열리는 원문으로 보충할 수 있습니다. 요건을 충족하지 못하면 그 분류는 건너뜁니다. **발행 현황과 최근 30일 통계**에서 최근 자동 발행 20건의 분류와 마지막 발행 시각을 확인하세요.

TheWitness는 공개 글을 검색하고 별도 DB에서 이벤트와 기억을 관리합니다. `SEARCH`와 `FETCH`는 기억을 저장하지 않습니다. 이벤트 저장·회상과 날짜별 연대기는 [TheWitness 안내](docs/THEWITNESS.md)에 설명되어 있습니다.

[설치와 배포](#5-실행-및-개발-가이드-getting-started) · [테스트](#7-테스트-testing) · [환경 변수](#4-환경-변수-설정-environment-variables) · [수집과 보관 운영](docs/COMMUNITY_ARCHIVING_OPERATIONS.md)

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
   3. Irys(구 Bundlr) SDK를 사용하여 보존본 업로드 (devnet 임시 보관, mainnet 영구 보관)
   │
   ▼
[Frontend UI] 박제가 완료되면 네트워크와 트랜잭션 ID 링크를 표시
```

### 디렉토리 구조 (Directory Structure)

```text
Docker
├── app (Python/FastAPI :8000)
│   ├── main.py               # FastAPI 진입점 + JSON-RPC A2A 엔드포인트
│   ├── routers/
│   │   ├── stories.py        # 공개 탐색, 저장함과 개인 투표 목록
│   │   ├── agents.py         # 검색 및 인용 API와 llms.txt
│   │   ├── discovery.py      # 글별 공유 페이지와 사이트맵
│   │   ├── votes.py          # POST /api/vote/{id}, GET /api/vote/{id}/status
│   │   ├── auth.py           # POST /api/auth/guest — 로컬 모드 게스트 신원 발급(Supabase 모드에선 404)
│   │   ├── stats.py          # GET /api/stats (대시보드 통계)
│   │   ├── feed.py           # GET /feed/*.xml (Atom 피드: all/archived/extreme/deleted)
│   │   └── transparency.py   # GET /api/transparency(정책 스냅샷), GET /api/verify/{id}(서명 검증)
│   └── services/
│       ├── story_reader.py   # 웹, 피드, 에이전트의 공통 공개 조회
│       ├── public_urls.py    # 인용 주소와 출처 링크 검증
│       ├── originality.py    # 원글 선별 기준
│       ├── local_archive.py  # 로컬 사본 장부와 오래된 순서의 용량 정리
│       ├── publisher.py      # 한국 날짜별 발행 한도와 출처 확인
│       ├── publication_rules.py # 선행·비판 판별과 정형 문구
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

### 2) 투표와 보존 기준

- Supabase 모드에서는 Google 로그인 후 투표합니다. 로컬 모드에서는 첫 투표 시 `POST /api/auth/guest`로 브라우저용 토큰을 발급합니다. 브라우저를 바꾸거나 저장소를 지우면 같은 사람이 새 신원을 만들 수 있습니다.
- 기본 기준은 `VOTE_THRESHOLD` 3표입니다. 활성 투표자 수와 발행량 보정은 [임계값 코드](services/threshold.py)와 [실시간 설정](https://domeido.asuscomm.com/api/transparency)에서 확인할 수 있습니다.
- 이전에 열렸던 출처가 이후 HTTP 404·410 또는 403으로 응답하면 기준이 낮아질 수 있습니다. 첫 검사부터 보이지 않는 글과 본문 패턴만으로 추정한 삭제 신호는 기준을 낮추지 않습니다.

### 3) 서명과 보존

기준에 도달하면 `archive_story()`가 글·출처 확인 기록·투표 로그를 묶어 서명하고 Irys 업로더로 전달합니다. 서명 검증으로 보존본이 바뀌었는지 확인할 수 있습니다. 글에 실린 주장의 사실 여부는 별도로 확인해야 합니다. 고정 서명 키가 없으면 투표까지 가능하며 업로드는 건너뜁니다.

### 4) 선제 수집 & 삭제 감시 (Collector + Tracker) — "사라지기 전에 잡는다"
- `COLLECTOR_ENABLED=true`이면 RSS와 공개 목록에서 발견한 URL을 영속 대기열에 넣고 원문을 확인합니다.
- `COLLECTOR_ORIGINALS_ONLY=true`이면 직접 경험·창작·비교가 담긴 글을 선별합니다. `COLLECTOR_WIDE_CAPTURE=true`를 함께 설정하면 공개 게시판의 짧은 글과 이미지 글도 보관합니다. 광고·거래와 명시적 재전재는 확대 수집에서 제외합니다.
- Google Drive 연결 없이 비공개 DB와 `data/captures`에 원문과 첨부 이미지를 보관합니다. 과거 원격 참조는 보관 건수에서 제외합니다. 이전 원문·백업 지문이 모두 일치하는 RSS 텍스트와 외부 아카이브의 과거 HTML은 [복구 도구](docs/COMMUNITY_ARCHIVING_OPERATIONS.md#이미-삭제된-url의-과거-사본)로 따로 가져올 수 있습니다. 여전히 공개된 글은 현재 시각의 별도 사본으로 다시 확보합니다.
- 예시 설정은 원문 파일에 30GiB를 배정하고 디스크 여유 공간을 10GiB 남깁니다. 로컬 자동 정리를 켜면 공간이 부족할 때 먼저 저장한 사본부터 지웁니다. 공개 기록과 투표는 유지합니다. [보관 정책과 과거 사본 가져오기](docs/COMMUNITY_ARCHIVING_OPERATIONS.md)
- **Tracker** (`compute_next_check` 적응형 주기): 캡처/출처 URL을 재방문해 삭제를 감지합니다. **HTTP 404/410(hard 삭제)**가 확인되면 `hard_deleted_at`을 기록합니다 — 이것이 '확정 삭제' 신호입니다. 본문 패턴·메인 리다이렉트 같은 *soft 신호*는 오탐(살아있는 글의 정상 UI에 매치) 가능성이 있어 자동 박제 트리거로 쓰지 않습니다.

**수집 사이트 확인:** 화면 상단의 **수집 사이트**에서 사이트명·게시판·도메인을 검색하고,
수집 대상 / 확인 필요 / 수집 제외로 필터링할 수 있습니다. 수집 방식, 마지막 확인 시각,
새 링크·캡처 건수와 오류 사유를 함께 표시합니다. 비공개 보관 건수와 용량, 과거 사본 복구·재수집·정리 건수는 `GET /api/sources`의 `storage`에서 확인할 수 있습니다.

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
- 외부 보관에 성공한 출처에는 Internet Archive 보관본 링크(`archive_url`)를 표시합니다.

### 6) 공유, 인용, 영수증

- `/read`에서 자바스크립트 없이 검색, 분류 선택, 정렬, 페이지 이동을 할 수 있습니다. 한 페이지에 최대 20건을 표시합니다.
- `/s/{id}`는 글별 미리보기 제목과 공개 본문·참고 링크를 제공합니다. 자바스크립트를 켠 브라우저에서는 `/#story={id}`의 상세 화면을 엽니다. `/sitemap.xml`에는 공개 글과 목록 주소가 포함됩니다.
- `인용 복사`에는 날짜, 글 주소, 출처와 확인 시각이 포함됩니다. 보존된 글에는 서명 검증 주소도 붙습니다.
- `영수증`은 브라우저의 캔버스에서 PNG 사본을 만듭니다. QR 인코더는 버튼을 누를 때 jsDelivr에서 지연 로드합니다. 코드를 만들 수 없으면 주소를 표시합니다.

### 7) 검색과 구독

`GET /api/stories`는 본문(`body`)과 해설(`poetic_reason`)에서 최대 80자의 부분 문자열을 찾습니다. 검색, 분류, 정렬을 먼저 적용한 뒤 `offset`과 `limit`만큼 반환합니다. 필터에 맞는 글의 총수는 `X-Total-Count` 헤더에 있습니다.

`GET /feed/search.xml?view=kindness&q=도서관`처럼 공개 분류와 검색어를 함께 구독할 수 있습니다. 피드는 최근 50건을 제공합니다. 공개 검색어를 공유하기 전에 개인정보가 들어 있는지 확인하세요.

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

### 13) 개인 목록

- 저장함은 이 브라우저의 `localStorage`에 공개 글 ID만 보관합니다. 열 때 `POST /api/stories/lookup`으로 현재 본문을 가져옵니다. 기기 간 동기화는 제공하지 않습니다.
- 내 투표는 `GET /api/stories?view=mine`과 본인의 Bearer 토큰으로 조회합니다. 두 개인 목록은 공유 주소와 구독에서 빠집니다. 기존 `GET /api/my/votes`도 지원합니다.

---

## 4. 환경 변수 설정 (Environment Variables)

Docker Compose는 저장소 루트의 `.env`를 읽습니다. 처음 설치할 때만 `.env.example`을 복사하고, 운영 키를 저장소에 올리지 마세요. 데모에는 파일이 필요 없습니다.

| 변수명 | 필수 여부 | 기본값 | 설명 |
|---|---|---|---|
| `PUBLIC_BASE_URL` | 공개 MCP 사용 시 | 비어 있음 | 경로를 제외한 HTTPS 주소. 예시 `https://archive.example.org`. 공유·피드·카드의 기준 주소와 MCP에 허용할 호스트를 지정합니다. 빈 값일 때 MCP는 루프백에서만 동작합니다. |
| `SUPABASE_URL` | 선택 | - | Supabase 프로젝트 URL. **미설정 시 SQLite 로컬 백엔드 + 게스트 인증으로 자동 폴백** (아래 'Supabase 없이 실행' 참고) |
| `SUPABASE_ANON_KEY` | Supabase 사용 시 | - | 클라이언트(프론트엔드)용 Supabase Anon Key |
| `SUPABASE_SERVICE_ROLE_KEY` | Supabase 사용 시 | - | 서버 사이드 관리자 권한용 Service Role Key |
| `DB_BACKEND` | 선택 | 자동 | `local`(로컬 강제) 또는 `supabase`(강제). 미설정 시 SUPABASE_* 유무로 자동 판별 |
| `LOCAL_DB_PATH` | 선택 | `data/heartcritique.db` | 로컬 모드 DB 파일 경로 (Docker에선 `./data` 볼륨에 영속) |
| `LOCAL_DB_ENGINE` | 선택 | 자동(`turso`) | 로컬 모드 저장 엔진: `turso`(Rust, pyturso) 또는 `sqlite`(C stdlib). pyturso 미설치 시 자동 `sqlite` 폴백 — 파일 포맷이 같아 두 엔진이 한 파일을 공유 |
| `GUEST_TOKEN_SECRET` | 선택 | 자동 생성 | 게스트 토큰 HMAC 비밀키. 미설정 시 데이터 디렉터리 `guest_secret` 파일에 자동 생성·영속 |
| `GUEST_RATELIMIT_PER_IP` | 선택 | `10` | 게스트 신원 발급(로컬 모드) IP당 윈도우 내 상한 |
| `AGENT_PRIVATE_KEY` | 보존본 업로드 시 | - | 에이전트 Ethereum 개인키 (서명 및 Irys 가스비 대납용) |
| `IRYS_NETWORK` | 선택 | `devnet` | `devnet`(약 60일 임시 저장) 또는 `mainnet`(영구 저장, 가스비 소모). `devnet` 모드 시 UI에 임시 배지가 표시됩니다. |
| `VOTE_THRESHOLD` | 선택 | `3` | 박제 트리거에 필요한 기본 투표수 |
| `DYNAMIC_THRESHOLD` | 선택 | `true` | 활성 투표자 수 및 검열 신호에 따라 임계값 동적 변동 여부 |
| `COLLECTOR_ENABLED` | 선택 | `false` | RSS·공개 목록 선제 수집기 활성화 여부 (`migrations/006` 및 `013` 필요) |
| `COLLECTOR_ORIGINALS_ONLY` | 선택 | 코드 `false`, 예시 설정 `true` | 직접 경험이나 창작이 담긴 원문 선별. Supabase에서는 `014_capture_selection.sql` 적용 |
| `COLLECTOR_WIDE_CAPTURE` | 선택 | 코드 `false`, 예시 `true` | 선별 모드에서 게시판 보관 범위를 넓히고 삭제 위험과 과거 저장 실패를 우선 고려 |
| `COLLECTOR_REVISIT_BATCH` | 선택 | 코드 `0`, 예시 `8` | 이전 저장소에만 남았던 글의 주기당 재수집 상한. 재검사 총량의 1/3 이내 |
| `PUBLISHER_ENABLED` | 선택 | `false` | 관측 기록 자동 발행. Supabase에서는 `015_publish_capture.sql` 적용 |
| `CAPTURE_ROOT` | 선택 | `data/captures` | 비공개 파일 보존 경로 |
| `CAPTURE_ROTATE_OLDEST` | 선택 | 코드 `false`, 예시 `true` | 로컬 DB에서 저장 시각이 오래된 비공개 사본부터 정리. 꺼 두면 공간 부족 시 신규 저장을 중단 |
| `CAPTURE_MAX_STORE_BYTES` | 선택 | 코드 `10737418240`, 예시 `32212254720` | 원문 파일 용량 상한. DB와 백업은 제외 |
| `CAPTURE_MIN_FREE_BYTES` | 선택 | 코드 `536870912`, 예시 `10737418240` | 원문 저장 후 디스크에 남길 여유 공간 |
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

먼저 데모에서 동작을 확인하고, 영속 DB와 업로더가 필요할 때 Compose를 사용하세요. 로컬 DB에서는 아래 2번을 건너뜁니다. 외부에 공개한다면 `PUBLIC_BASE_URL`을 지정하고 프록시에서 원래 `Host`를 전달하세요.

```bash
# 1. 환경변수 파일 생성 및 작성
test -e .env || cp .env.example .env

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
# - migrations/015_publish_capture.sql               (관측 기록 발행과 일일 한도)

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
  첫 투표 시 HMAC 서명 토큰을 받습니다.
  게스트 신원은 브라우저 단위라 OAuth 만큼 중복투표에 강하지 않습니다.
- **백그라운드 루프**(tracker/collector/cleanup)와 박제(Irys)·검증(/api/verify)은 그대로 동작합니다.

```bash
test -e .env || cp .env.example .env      # SUPABASE_* 는 비워두고 서명·보존 설정 확인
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

- 백그라운드 수집과 추적 작업이 중복으로 실행되지 않도록 `--workers 1`을 사용하세요. 수평 확장이 필요하면 백그라운드 루프를 별도 컨테이너로 분리하세요.
- **데이터 초기화에 주의하세요.** [supabase_reset.sql](supabase_reset.sql)은 데이터를 삭제합니다. 로컬 DB와 WAL 파일을 다룰 때는 컨테이너를 중지하고 백업을 먼저 확인하세요. `data/guest_secret`을 지우면 기존 게스트 토큰도 무효화됩니다.
- 게스트 신원 발급과 출처 재검사·보존 기록 검증에는 IP별 요청 한도가 적용됩니다. 설정은 `.env.example`을 참고하세요.

### 어떤 기능이 쓰이는지 확인하기

서버에서 최근 7일 동안 남아 있는 Uvicorn 접근 로그를 기능별로 집계합니다. Python 표준 라이브러리만 사용합니다.

```bash
docker compose logs --no-color --no-log-prefix --since 168h app | python3 -m scripts.usage_report
```

- 첫 화면, 목록 검색, 글 상세, 공유 링크, 구독, 인용 API, MCP, A2A의 **HTTP 요청 수**와 응답 상태를 확인할 수 있습니다. `--json`을 마지막에 추가하면 같은 기간의 결과를 다른 주와 비교할 수 있습니다.
- 집계 결과에는 IP, 검색어, 글 번호를 넣지 않습니다. 원본 접근 로그에는 이런 정보가 포함될 수 있으니 공유할 때는 집계 결과만 사용하세요.
- `/health`와 `/api/stats`는 제외합니다. 봇, 배포 점검, 목록 자동 갱신, 재시도는 포함되며 컨테이너 교체나 로그 순환으로 이전 요청이 빠질 수 있습니다. 이 수치로 고유 방문자 수나 구독자 수를 알 수 없습니다.
- MCP 집계에는 연결 초기화와 도구 목록 조회도 포함됩니다. A2A는 검색과 이벤트 요청을 합산합니다. HTTP 200 응답에도 프로토콜 오류가 포함될 수 있습니다. 실제 검색과 인용 확인에는 [연동 점검](docs/AGENT_GUIDE.md#자체-서버-연결-점검)을 사용하세요.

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
고정된 테스트 값을 사용하며 서명키·외부 서비스 키와 백그라운드 작업은 비활성화합니다. 원문 보관 테스트에는 임시 디렉터리를 사용합니다.
따라서 일반 `python -m pytest -q`에도 이 격리가 적용됩니다. dotenv 차단을 지원하는
`python-dotenv>=1.2`는 런타임과 개발 환경에서 사용합니다. 개별 테스트는 fixture/monkeypatch로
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

브라우저 회귀 테스트는 CI의 `browser` 작업에서도 실행합니다. `test_archive_ui.py`는 임의의 루프백 포트에서 예시 서버를 띄운 뒤 자동으로 종료합니다. Chromium에서는 실제 클립보드를 검사하고 Firefox와 WebKit에서는 클립보드에 전달하는 문자열을 검사합니다.

```bash
python -m pip install 'playwright>=1.48,<2'
python -m playwright install --with-deps chromium firefox webkit
python test_ui.py
python test_sources_ui.py
python test_archive_ui.py
python test_archive_ui.py --browser firefox
python test_archive_ui.py --browser webkit
```

## 8. 주요 API 엔드포인트 (API Reference)

아래 경로는 서버 주소 뒤에 붙입니다. 데모 기본 주소는 `http://127.0.0.1:8080`, 일반 설치는 `http://localhost:8000`입니다.

| 요청 | 용도 |
|---|---|
| `GET /api/search?query=도서관&limit=3` | 에이전트용 발췌, 인용 주소, `total`, `next_offset` |
| `GET /api/stories/{id}/evidence` | 공개 본문과 출처별 관측 정보 |
| `GET /read?q=도서관` | 자바스크립트 없이 탐색할 수 있는 HTML 목록 |
| `GET /api/stories?q=도서관&view=kindness&sort=oldest&offset=0&limit=25` | 웹 목록. 기본 50건, 최대 200건 |
| `GET /api/stories/{id}` | 본문, 출처, 투표 기준 |
| `GET /api/sources`, `GET /api/stats` | 수집 대상 및 운영 통계 |
| `GET /api/transparency`, `GET /api/verify/{id}` | 보존 정책과 서명 검증 |
| `GET /feed/{all,archived,deleted,extreme}.xml` | 전체·보존·삭제 신호·언론 보도 격차별 Atom 구독 |
| `GET /llms.txt`, `GET /openapi-public.json` | 에이전트용 설명과 공개 검색·인용 전용 스키마 |
| `GET /openapi.json` | 쓰기 작업까지 포함한 전체 명세 |
| `POST /mcp`, `POST /a2a` | [에이전트 연결 방법과 실제 요청](docs/AGENT_GUIDE.md) |

투표는 사람이 직접 결정합니다. 로컬 모드에서는 `POST /api/auth/guest`가 발급한 토큰을, Supabase 모드에서는 로그인 세션 토큰을 사용합니다. `POST /api/vote/{id}`는 `Authorization: Bearer …`가 필요하며 보존 기준에 도달하면 업로드를 유발할 수 있습니다.

---

## 9. 영수증 샘플

<details>
<summary>이전 버전의 영수증 예시 보기</summary>

<img width="340" alt="이전 버전의 보존 영수증 예시 1" src="https://github.com/user-attachments/assets/7977b8b7-f74b-4898-b1a8-8b0de3ace35d" />
<img width="340" alt="이전 버전의 보존 영수증 예시 2" src="https://github.com/user-attachments/assets/27143db1-06cf-4be8-bbe5-b9fa92ff43e9" />

</details>

## 10. 영상

https://github.com/user-attachments/assets/5bb99954-6c67-4204-9ff4-72f7c41a9db4
