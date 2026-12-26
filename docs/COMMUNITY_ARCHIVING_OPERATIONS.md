# 커뮤니티 원문 보존 운영

현재 대상과 제한 사유는 [수집 사이트](COMMUNITY_SOURCES.md), 설계 근거와 조사 당시 상태는 [조사 문서](KOREAN_COMMUNITY_ARCHIVING_RESEARCH.md)에 있다. 조사 문서는 과거 관측 기록이며 현재 구현 상태는 이 문서를 기준으로 한다.

## 비공개 원문을 로컬에 보관하기

`COLLECTOR_ENABLED=true`이면 새 URL을 `discovery_queue`에 기록한다. `COLLECTOR_ORIGINALS_ONLY=true`를 함께 설정하면 직접 경험, 작업 기록, 창작, 비교가 담긴 원글을 선별한다. 동일한 장문을 이미 보존한 경우 중복 저장을 피한다.

본문은 비공개 `captured_posts.body_text`에 보관하고, 원본 HTML과 지원 이미지, 읽기 사본, 해시 목록은 `CAPTURE_ROOT` 아래에 보관한다. 기본 경로는 `data/captures`다. 파일 저장 상한은 기본 10GiB이며 DB 파일 크기는 이 한도에 포함되지 않는다. 디스크에는 최소 512MiB를 남긴다. 공간이 부족하면 기존 파일을 유지하고 새 원문 보존을 다음 주기로 미룬다.

기존 DB에 본문 대신 `body_ref`만 있는 행은 이전 저장소의 기록이다. 앱은 이 참조를 덮어쓰거나 외부에서 내려받지 않는다. 해당 참조만으로 로컬 원문 보유 여부를 확인할 수 없다. 현재 서버에 있는 보존본은 다음 명령으로 검사할 수 있다.

```bash
docker compose exec -T app python scripts/verify_captures.py --limit 100
docker compose exec -T app python scripts/verify_captures.py --root data/recovered --limit 20
```

`GET /api/sources`의 `last_result.storage_available`이 `false`이면 캡처 저장 경로와 여유 공간을 확인한다. `selection.selected_today`는 UTC 기준 오늘 선별한 건수다.

### 원글 선별 검토

읽기 전용 DB 체크포인트와 대응하는 보존본을 사용해 `scripts/evaluate_capture_selection.py sample`로 블라인드 표본 200편을 만든다. 두 검토자는 순위가 없는 `cards.json`을 보고 각자 평가한다. 사진 중심 글은 카드에 있는 오프라인 사본을 확인한다. `compare`는 각 검토자의 상위 20편에서 읽을 만한 원글이 3편 이상 늘고, 장르 수가 줄지 않으며, 재전재가 늘지 않았는지 집계한다. 표본에는 원문이 들어 있으므로 비공개 작업 위치에 보관한다.

## 이미 삭제된 URL의 과거 사본

아래 `https://example.com/post/123`과 시각을 실제 공개 글 URL 및 삭제 관측 UTC 시각으로 바꾼다. 기본 명령은 **검색만** 수행하며 공개·DB 변경은 하지 않는다.

```bash
docker compose exec -T app python scripts/recover_post.py \
  'https://example.com/post/123' --before '2026-09-26T00:00:00Z'

# 후보 0번을 조회·검증해 로컬 `data/recovered`에 저장
docker compose exec -T app python scripts/recover_post.py \
  'https://example.com/post/123' --before '2026-09-26T00:00:00Z' --save 0

```

Wayback CDX와 지정 시점에 가까운 Common Crawl 3개 컬렉션을 조회한다. 크롤 주차가 지정 시점 이후인 컬렉션은 제외하고 조회한 이름을 결과에 기록한다. `--commoncrawl-indexes 0`이면 Wayback만, 최대 5개까지 조정할 수 있다. 후보의 URL·시각·HTTP 상태를 검사하고 실제 HTML이 정상 본문으로 판정되어야 저장한다. Common Crawl은 WARC Range·원 URL·원 응답 시각도 검증한다. `errors`에 제공자 장애/거부가 기록되면 ‘원문이 존재하지 않음’으로 단정하지 않는다.

과거 HTML 복구 시 현재 원본 사이트의 이미지를 다운로드해 섞지 않는다. 당시 이미지까지 복구하지 않은 항목은 `partial`이며, snapshot timestamp와 실제 가져온 시각을 따로 남긴다. 과거 HTML 구조가 달라 현재 파서가 본문을 확인하지 못하면 자동 저장을 거부한다. 검색 범위 밖의 더 오래된 사본은 추가 조사 대상이다.

Wayback 자동 큐는 IA 키가 없어도 기존 사본 조회를 처리한다. 새 Save Page Now 요청은 IA 키가 있을 때만 수행한다. 외부 큐의 `success`는 외부 스냅샷 작업/링크 상태이며 로컬 원문 전체 확보를 뜻하지 않는다.

## 스키마와 배포

로컬 SQLite/Turso는 시작할 때 기존 DB에 보존물 참조 컬럼과 대기열을 추가한다. Supabase를 사용할 때는 기존 마이그레이션에 이어 `migrations/013_discovery_queue.sql`, `migrations/014_capture_selection.sql`을 순서대로 적용한다. 기존 보존물 및 참조 테이블은 유지한다.

```bash
docker compose build app
docker compose up -d --no-deps app
curl --fail http://127.0.0.1:8000/health
curl --fail http://127.0.0.1:8000/api/sources
```

배포 검증은 health 외에 새 source ID, 실제 첫 폴링 결과, 캡처 파일 검증을 포함해야 한다. `/api/sources` 최근 결과는 메모리이므로 재시작 직후에는 ‘첫 확인 대기’지만 DB 큐는 유지된다.

## 로컬 백업과 장기 보존

원문을 추가할 때는 프로세스 간 쓰기 잠금 안에서 저장소 총량을 다시 계산한 뒤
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
