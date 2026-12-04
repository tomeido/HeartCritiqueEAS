# 커뮤니티 원문 보존 운영

현재 대상과 제한 사유는 [수집 사이트](COMMUNITY_SOURCES.md), 설계 근거와 조사 당시 상태는 [조사 문서](KOREAN_COMMUNITY_ARCHIVING_RESEARCH.md)에 있다. 조사 문서는 과거 관측 기록이며 현재 구현 상태는 이 문서를 기준으로 한다.

## Google Drive 보존

Docker Compose의 앱은 기본적으로 `CAPTURE_BACKEND=drive`를 사용한다. 제목과 추출한 본문에서 직접 경험·작업 과정·관찰·비교를 확인한 뒤 선정한 원글과 본문 이미지를 비공개로 저장한다. 제목만 있는 후보에도 탐색 기회를 배정한다. 선정에서 제외된 글에는 이유를 기록한다. DB에는 원격 파일을 찾을 참조, 체크섬과 상태를 보관한다. 검토와 승격 시에는 본문을 읽어서 기존 개인정보 검사를 수행한다.

Drive의 **HeartCritiqueEAS Archive** 전용 비공개 폴더에 HTML·본문·읽기 사본·검증 기록을 무손실 압축하고 이미지는 원래 형식으로 보존한다. 프로젝트 상한은 **1TB(10¹²바이트)**, 알림은 90%다. 계정 여유와 프로젝트 여유를 함께 확인한다. 전송·검증은 메모리에서 처리해 **128MiB** 로컬 임시 파일 예산 중 디스크에 쓰는 보존 데이터는 0바이트다. 운영 DB, 회계 인덱스, 이관 전 기존 원본, 사용자가 명시적으로 내보낸 복구 사본은 별도다. Drive 장애 시 영속 대기열에 남기고 신규 파일 쓰기를 보류한다.

### 운영 계정 최초 연결

1. 원본을 보관할 Google 계정의 Cloud 프로젝트에서 Google Drive API를 활성화한다. OAuth 동의 화면을 설정하고 **데스크톱 앱** 클라이언트 JSON을 `~/.config/heartcritique/drive-client.json`에 저장한다. 외부 앱의 테스트 상태에서는 장기 갱신 권한이 만료될 수 있으므로 운영용 상태를 사용한다. [데스크톱 OAuth 안내](https://developers.google.com/identity/protocols/oauth2/native-app) · [갱신 토큰 만료 조건](https://developers.google.com/identity/protocols/oauth2#expiration)
2. 호스트에서 아래 명령을 실행하고 원하는 계정으로 동의한다. 원격 서버라면 브라우저를 띄울 컴퓨터에서 먼저 `ssh -L 8765:127.0.0.1:8765 사용자@서버`로 접속한 뒤 실행한다. 콜백은 루프백에서만 수신한다. 스크립트가 출력한 URL을 브라우저로 열면 완료된다.

```bash
python3 scripts/authorize_capture_drive.py
```

`drive.file` 권한과 사용자 지정 Google OAuth 클라이언트가 들어 있는 `rclone.conf`가 있으면 그 클라이언트로 다시 인증할 수 있다. Google이 기존 갱신 토큰에 `invalid_grant`를 반환할 때 이 방법으로 새 동의를 받는다. 원격 서버에서는 브라우저를 띄울 컴퓨터에 `ssh -L 53682:127.0.0.1:53682 사용자@서버`로 포트를 연결한다.

```bash
python3 scripts/authorize_capture_drive.py --rclone-config ~/.config/heartcritique/rclone.conf
```

인증 파일 `drive-oauth.json`은 소유자 전용 권한으로 저장한다. Compose는 전용 디렉터리를 앱에 읽기 전용으로 연결하며 수집기는 다음 주기에 새 인증 파일을 읽는다. 계정 전체 파일 접근을 요청하지 않고 앱이 만든 파일에 대한 `drive.file` 권한을 사용한다. 서버나 원격 폴더를 복구할 때는 운영 DB와 `data/.capture-drive`의 계정·영수증 정보도 보존한다. 파일 ID로 재시도하므로 같은 작업이 재시작되어도 검증된 사본을 다시 생성하지 않는다. [Drive 접근 범위](https://developers.google.com/workspace/drive/api/guides/api-specific-auth)

### 기존 자료 이관과 검증

기본 명령은 이관 대상 수와 크기만 확인한다. SQLite 체크포인트로 집계한 건수에는 최신 WAL 변경분이 빠질 수 있다.

```bash
docker compose exec -T app python scripts/migrate_captures_to_drive.py
```

서버에서 `CAPTURE_MIGRATE_ON_CONNECT=true`를 설정하면 인증 후 같은 앱 프로세스의 DB 연결을 사용해 기존 원본과 텍스트를 순차 이관한다. 수동으로 실행하는 경우 로컬 Turso에서는 앱을 먼저 정지해 DB 쓰기 프로세스를 하나로 유지한다. `--apply`는 복사·검증, `--prune`은 Drive에서 다시 다운로드해 모든 구성 파일의 해시를 확인하고 DB에 원격 참조를 기록한 원본만 정리한다. 예전 텍스트 전용 글은 당시 확보한 텍스트 그대로 옮긴다. DB 행의 본문을 비워도 DB 파일은 빈 페이지를 보유할 수 있다.

```bash
docker compose stop app
docker compose run --rm --no-deps app python scripts/migrate_captures_to_drive.py --apply --limit 20
docker compose run --rm --no-deps app python scripts/migrate_captures_to_drive.py --apply --prune
docker compose up -d --no-deps app
```

서버의 **수집 사이트**에서 오늘의 선정 건수와 압축 업로드 바이트, Drive 누적 사용량, 임시 공간, 남은 기존 로컬 보존본 크기를 확인한다. 새 캡처의 `complete`는 해당 HTML과 지원 이미지 범위의 완료다. 확인용 내보내기는 운영자가 지정한 새 비공개 디렉터리에만 수행한다.

```bash
docker compose exec -T app python scripts/verify_captures.py --limit 100
docker compose exec -T app python scripts/verify_captures.py --manifest '실제_원격_참조' --export /tmp/capture-inspection
# 남아 있는 옛 로컬 파일을 명시적으로 검사
docker compose exec -T app python scripts/verify_captures.py --root data/captures --limit 100
```

### 원글 선별 검토

이관 전 읽기 전용 DB 체크포인트와 대응하는 보존본을 사용해 `scripts/evaluate_capture_selection.py sample`로 블라인드 표본 200편을 만든다. 두 검토자는 순위가 없는 `cards.json`을 보고 각자 평가한다. 사진 중심 글은 카드에 있는 오프라인 사본을 확인한다. `compare`는 각 검토자의 상위 20편에서 읽을 만한 원글이 3편 이상 늘고, 장르 수가 줄지 않으며, 재전재가 늘지 않았는지 집계한다. 표본에는 원문이 들어 있으므로 비공개 작업 위치에 보관한다.

## 이미 삭제된 URL의 과거 사본

아래 `https://example.com/post/123`과 시각을 실제 공개 글 URL 및 삭제 관측 UTC 시각으로 바꾼다. 기본 명령은 **검색만** 수행하며 공개·승격·DB 변경은 하지 않는다.

```bash
docker compose exec -T app python scripts/recover_post.py \
  'https://example.com/post/123' --before '2026-09-26T00:00:00Z'

# 후보 0번을 조회·검증해 구성된 보존소에 저장
docker compose exec -T app python scripts/recover_post.py \
  'https://example.com/post/123' --before '2026-09-26T00:00:00Z' --save 0

```

Wayback CDX와 지정 시점에 가까운 Common Crawl 3개 컬렉션을 조회한다. 크롤 주차가 지정 시점 이후인 컬렉션은 제외하고 조회한 이름을 결과에 기록한다. `--commoncrawl-indexes 0`이면 Wayback만, 최대 5개까지 조정할 수 있다. 후보의 URL·시각·HTTP 상태를 검사하고 실제 HTML이 정상 본문으로 판정되어야 저장한다. Common Crawl은 WARC Range·원 URL·원 응답 시각도 검증한다. `errors`에 제공자 장애/거부가 기록되면 ‘원문이 존재하지 않음’으로 단정하지 않는다.

과거 HTML 복구 시 현재 원본 사이트의 이미지를 다운로드해 섞지 않는다. 당시 이미지까지 복구하지 않은 항목은 `partial`이며, snapshot timestamp와 실제 가져온 시각을 따로 남긴다. 과거 HTML 구조가 달라 현재 파서가 본문을 확인하지 못하면 자동 저장을 거부한다. 검색 범위 밖의 더 오래된 사본은 추가 조사 대상이다.

Wayback 자동 큐는 IA 키가 없어도 기존 사본 조회를 처리한다. 새 Save Page Now 요청은 IA 키가 있을 때만 수행한다. 외부 큐의 `success`는 외부 스냅샷 작업/링크 상태이며 로컬 원문 전체 확보를 뜻하지 않는다.

## 스키마와 배포

로컬 SQLite/Turso는 시작 시 기존 DB에 보존물 참조 컬럼을 추가하고 새 대기열을 생성한다. Supabase 사용 시 기존 마이그레이션 후 `migrations/013_discovery_queue.sql`과 `migrations/014_drive_captures.sql`을 순서대로 적용한다. 공개 읽기 정책은 추가하지 않는다.

```bash
docker compose build app
docker compose up -d --no-deps app
curl --fail http://127.0.0.1:8000/health
curl --fail http://127.0.0.1:8000/api/sources
```

배포 검증은 health 외에 새 source ID, 실제 첫 폴링 결과, 캡처 파일 검증을 포함해야 한다. `/api/sources` 최근 결과는 메모리이므로 재시작 직후에는 ‘첫 확인 대기’지만 DB 큐는 유지된다.

## 기존 로컬 모드 백업과 장기 보존

명시적으로 `CAPTURE_BACKEND=local`을 선택한 경우, 원문을 추가할 때는 프로세스 간 쓰기 잠금 안에서 저장소 총량을 다시 계산한 뒤
`CAPTURE_MAX_STORE_BYTES`와 `CAPTURE_MIN_FREE_BYTES`를 확인한다. 일반 파일의 메타데이터를
한 번씩 읽으며, 비정상 종료로 남은 `.pending-*` 파일도 총량에 포함한다.
총량 캐시는 사용하지 않으므로 재시작 후에도 파일을 기준으로 계산하지만, 매 추가의
전체 탐색 비용은 여전히 파일 수에 비례한다. 한도에 걸려도 기존 원문을 삭제하지 않는다.

각 파일의 내용과 임시 `.pending-*` 디렉터리의 엔트리를 `fsync`한 뒤 최종 버전명으로
이동하고 부모 디렉터리를 동기화한다. 임시 디렉터리 동기화에 실패하면 버전명을 확정하지
않고 오류를 전달하며 임시 파일 정리를 시도한다. 기존 원문은 수정하지 않는다.
이는 임시 디렉터리 동기화 보강이며, 새 저장소·상위 디렉터리 생성의 내구성까지 보장하지는
않는다. 실제 전원 차단 후 복구는 검증하지 않았고 총량 캐시도 아직 도입하지 않았다.

Turso DB와 WAL을 일관되게 백업하려면 앱을 잠시 중지한 상태에서 **data 디렉터리 전체**를 백업한다. DB만 복사하면 이미지·manifest·게스트 신원이 빠진다. 실행 중 파일을 단순 복사해서 일관된 DB 백업이라고 간주하지 않는다.

원문 파일은 불변 버전이므로 별도 저장장치의 접근 통제된 백업에 복사하고, 복구 위치에서 `verify_captures.py --root ...`를 실행한다. 이번 배포의 사전 백업은 같은 호스트의 롤백용 사본이며 별도 장치 장애 대비 백업과 다르다. 원격 백업 대상은 운영자가 별도로 설정해야 한다.

원문 저장 수명은 로컬 볼륨·백업 유지에 달려 있다. 현재 Irys `devnet` 업로드는 약 60일 테스트 보관이고, 비공개 로컬 원문 저장과 별개다. 이번 수집기 배포는 지갑 입금·유료 mainnet 전환을 포함하지 않는다. Arweave 영구 저장으로 전환할 때는 기존 SDK의 목적 체인과 종료 예정 endpoint를 별도 검증해야 한다.

## 2026-09-26 배포 검증

운영 앱에 배포했고 공개 HTTPS health 및 모바일·데스크톱 수집 목록을 확인했다. 12개 도메인의 15개 목록이 활성화되어 있다. 첫 주기에 246건을 발견해 20건을 보존하고 226건을 영속 대기열에 남겼다. 보존본 20건의 객체 89개가 모두 해시 검증을 통과했으며, 지원 범위를 확보한 `complete` 12건과 미디어 누락·한도가 기록된 `partial` 8건으로 구분된다. 이미지 49개를 저장했다.

별도 비공개 위치로 복사한 두 보존본은 네트워크를 차단한 Chromium에서 이미지 10개가 정상 표시됐고 스크립트·HTTP 요청은 없었다. 배포 이미지 전체 테스트 475개와 추가 과거 복구 회귀 테스트를 통과했다. 기존 캡처 217,072건과 스토리 367건은 교체 직후 유지됐다. 이미지 식별자·중지 상태에서 만든 전체 데이터 백업·검증 집계는 [배포 기록](research/deployment-2026-09-26.json)에 있다.
