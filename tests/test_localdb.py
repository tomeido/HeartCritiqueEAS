"""services/localdb.py — 로컬 백엔드(supabase-py 호환 서브셋) 단위 테스트.

외부 의존성 없이(:memory:) 실제 코드베이스가 쓰는 쿼리 패턴을 그대로 재현해 검증한다:
representation 반환, APIError 코드(23505/23503/42703/PGRST204/PGRST202),
or_ 중첩 and()/not.in 파싱, PG NULLS 정렬 기본값, count/head, upsert, RPC, 게스트 인증.

두 엔진 — sqlite3(C stdlib)와 pyturso(Rust, 설치된 경우) — 를 파라미터라이즈로 돌려
계약 패리티를 고정한다. pyturso 미설치 환경에선 Turso 검증을 명시적으로 건너뛴다.
"""

import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

os.environ.setdefault("GUEST_TOKEN_SECRET", "test-secret-for-localdb")

from services import localdb  # noqa: E402
from services.dberrors import APIError  # noqa: E402
from services.localdb import LocalClient  # noqa: E402


@pytest.fixture(params=["sqlite", "turso"])
def db(request) -> LocalClient:
    if request.param == "turso" and localdb.resolve_engine("turso") != "turso":
        pytest.skip("pyturso 미설치 또는 로드 실패 — Turso 계약 미검증")
    client = LocalClient(":memory:", engine=request.param)
    # 요청한 엔진이 조용히 폴백으로 뭉개지면 패리티 검증이 무의미해진다
    assert client.engine == request.param
    return client


def _mk_story(db, **over):
    row = {
        "category": "kindness",
        "body": "테스트 본문",
        "citations": [{"uri": "https://ex.am/1", "title": "출처"}],
        "search_queries": ["질의"],
        "vote_count": 0,
    }
    row.update(over)
    return db.table("stories").insert(row).execute().data[0]


def test_insert_returns_representation_and_json_roundtrip(db):
    s = _mk_story(db)
    assert s["id"] and len(s["id"]) == 36           # 앱 생성 uuid4
    assert s["created_at"].endswith("+00:00")       # 캐노니컬 timestamptz TEXT
    assert s["citations"] == [{"uri": "https://ex.am/1", "title": "출처"}]

    got = db.table("stories").select("*").eq("id", s["id"]).limit(1).execute()
    assert got.data[0]["citations"][0]["uri"] == "https://ex.am/1"
    assert got.data[0]["search_queries"] == ["질의"]
    assert got.data[0]["from_capture"] is False      # bool 역변환


def test_negated_null_filter_can_use_archive_partial_index(db):
    query = db.table("captured_posts").eq("capture_manifest_path", "archive/manifest.json")
    query.not_.is_("capture_manifest_path", "null")
    where, params = query._where_sql()
    plan = db._conn.execute("EXPLAIN QUERY PLAN SELECT capture_manifest_sha256 FROM captured_posts"
                            + where + " LIMIT 2", params).fetchall()
    assert any("idx_captured_manifest" in row[3] for row in plan)


def test_vote_unique_and_fk_error_codes(db):
    s = _mk_story(db)
    uid = "11111111-1111-4111-8111-111111111111"
    db.table("votes").insert({"story_id": s["id"], "user_id": uid}).execute()
    try:
        db.table("votes").insert({"story_id": s["id"], "user_id": uid}).execute()
        assert False, "중복 투표가 통과됨"
    except APIError as e:
        assert e.code == "23505"
    try:
        db.table("votes").insert({
            "story_id": "99999999-9999-4999-8999-999999999999", "user_id": uid,
        }).execute()
        assert False, "FK 위반이 통과됨"
    except APIError as e:
        assert e.code == "23503"
    # 무결성 오류 후에도 커넥션은 계속 사용 가능해야 한다(롤백 후 재쓰기)
    s2 = _mk_story(db)
    db.table("votes").insert({"story_id": s2["id"], "user_id": uid}).execute()


def test_conditional_update_and_returning(db):
    s = _mk_story(db)
    # votes 라우터의 단조증가 가드: eq + lt
    r = (db.table("stories").update({"vote_count": 3})
         .eq("id", s["id"]).lt("vote_count", 3).execute())
    assert len(r.data) == 1 and r.data[0]["vote_count"] == 3
    # 이미 3인데 더 낮은 값으로 → 매칭 0행 (에러 아님)
    r2 = (db.table("stories").update({"vote_count": 2})
          .eq("id", s["id"]).lt("vote_count", 2).execute())
    assert r2.data == []
    # archive claim 패턴: is_(null) 조건 update
    r3 = (db.table("stories").update({"arweave_tx_id": "__pending__"})
          .eq("id", s["id"]).is_("arweave_tx_id", "null").execute())
    assert len(r3.data) == 1
    r4 = (db.table("stories").update({"arweave_tx_id": "__pending__"})
          .eq("id", s["id"]).is_("arweave_tx_id", "null").execute())
    assert r4.data == []  # 두 번째 claim 은 실패(단일 승자)


def test_count_exact_head_and_with_rows(db):
    for _ in range(3):
        _mk_story(db)
    _mk_story(db, category="critique")
    head = db.table("stories").select("*", count="exact", head=True).execute()
    assert head.count == 4 and head.data == []
    kind = (db.table("stories").select("id", count="exact")
            .eq("category", "kindness").execute())
    assert kind.count == 3 and len(kind.data) == 3
    # count 는 limit 과 무관한 전체 매칭 수
    lim = db.table("stories").select("id", count="exact").limit(1).execute()
    assert lim.count == 4 and len(lim.data) == 1


def test_or_filter_nested_and_not_in(db):
    s = _mk_story(db)
    rows = [
        {"story_id": s["id"], "url": "https://a", "status": "live", "http_code": 200},
        {"story_id": s["id"], "url": "https://b", "status": "deleted", "http_code": 404},
        {"story_id": s["id"], "url": "https://c", "status": "deleted", "http_code": None},
        {"story_id": s["id"], "url": "https://d", "status": "deleted", "http_code": 200},
    ]
    db.table("citation_checks").insert(rows).execute()
    # tracker RECHECK_QUEUE_FILTER: hard 삭제(404/410)만 큐에서 제외
    q = ("status.neq.deleted,and(status.eq.deleted,http_code.is.null),"
         "and(status.eq.deleted,http_code.not.in.(404,410))")
    r = db.table("citation_checks").select("url").or_(q).execute()
    urls = {row["url"] for row in r.data}
    assert urls == {"https://a", "https://c", "https://d"}
    # 이중 or_() = AND 결합 (_due_filter)
    r2 = (db.table("citation_checks").select("url").or_(q)
          .or_("next_check_at.is.null,next_check_at.lte.2020-01-01T00:00:00+00:00")
          .execute())
    assert {row["url"] for row in r2.data} == {"https://a", "https://c", "https://d"}


def test_or_pending_filter(db):
    _mk_story(db)                                     # arweave_tx_id NULL
    _mk_story(db, arweave_tx_id="__pending__")
    _mk_story(db, arweave_tx_id="realtx", archived_at="2026-07-01T00:00:00+00:00")
    r = (db.table("stories").select("id", count="exact")
         .or_("arweave_tx_id.is.null,arweave_tx_id.eq.__pending__")
         .gte("created_at", "2000-01-01T00:00:00+00:00").execute())
    assert r.count == 2


def test_not_property_is_not_null_and_neq(db):
    _mk_story(db, arweave_tx_id="tx1", archived_at="2026-07-01T00:00:00+00:00")
    _mk_story(db, arweave_tx_id="__pending__")
    _mk_story(db)
    r = (db.table("stories").select("id")
         .not_.is_("arweave_tx_id", "null")
         .neq("arweave_tx_id", "__pending__").execute())
    assert len(r.data) == 1
    c = (db.table("stories").select("*", count="exact", head=True)
         .not_.is_("archived_at", "null").execute())
    assert c.count == 1


def test_order_pg_null_defaults_and_nullsfirst(db):
    a = _mk_story(db, archived_at=None, arweave_tx_id="t1")
    b = _mk_story(db, archived_at="2026-07-02T00:00:00+00:00", arweave_tx_id="t2")
    c = _mk_story(db, archived_at="2026-07-03T00:00:00+00:00", arweave_tx_id="t3")
    # PG 기본: DESC → NULLS FIRST (feed archived.xml 의존)
    r = db.table("stories").select("id").order("archived_at", desc=True).execute()
    assert [x["id"] for x in r.data] == [a["id"], c["id"], b["id"]]
    # 명시적 nullsfirst=False → NULLS LAST (value_score desc)
    r2 = (db.table("stories").select("id")
          .order("archived_at", desc=True, nullsfirst=False).execute())
    assert [x["id"] for x in r2.data] == [c["id"], b["id"], a["id"]]
    # ASC nullsfirst=True (tracker next_check_at)
    r3 = (db.table("stories").select("id")
          .order("archived_at", desc=False, nullsfirst=True).execute())
    assert [x["id"] for x in r3.data] == [a["id"], b["id"], c["id"]]


def test_search_or_ilike_and_in(db):
    _mk_story(db, body="따뜻한 어묵 국물 한 그릇", poetic_reason=None)
    _mk_story(db, body="다른 이야기", poetic_reason="어묵의 온기")
    _mk_story(db, body="무관한 글", poetic_reason=None)
    r = (db.table("stories").select("id,body")
         .or_("body.ilike.*어묵*,poetic_reason.ilike.*어묵*")
         .order("created_at", desc=True).limit(50).execute())
    assert len(r.data) == 2
    _mk_story(db, gap_score="extreme")
    _mk_story(db, gap_score="high")
    r2 = db.table("stories").select("id").in_("gap_score", ["extreme", "high"]).execute()
    assert len(r2.data) == 2
    r3 = db.table("stories").select("id").in_("gap_score", []).execute()
    assert r3.data == []


def test_bool_eq_and_ts_normalization(db):
    _mk_story(db, from_capture=True, origin_captured_url="https://dead/1")
    _mk_story(db)
    r = (db.table("stories").select("*", count="exact", head=True)
         .eq("from_capture", True).execute())
    assert r.count == 1
    # 'Z' 표기 필터도 캐노니컬로 정규화되어 매칭
    z = (db.table("stories").select("id")
         .gte("created_at", "2000-01-01T00:00:00Z").execute())
    assert len(z.data) == 2
    # 'Z' 표기로 쓴 값도 캐노니컬로 저장
    s = _mk_story(db, archived_at="2026-07-01T12:00:00Z", arweave_tx_id="t")
    assert s["archived_at"] == "2026-07-01T12:00:00+00:00"


def test_upsert_on_conflict_and_ignore_duplicates(db):
    s = _mk_story(db)
    db.table("citation_checks").upsert(
        [{"story_id": s["id"], "url": "https://a", "status": "unchecked"}],
        on_conflict="story_id,url").execute()
    db.table("citation_checks").upsert(
        [{"story_id": s["id"], "url": "https://a", "status": "live"}],
        on_conflict="story_id,url").execute()
    r = db.table("citation_checks").select("status").eq("story_id", s["id"]).execute()
    assert len(r.data) == 1 and r.data[0]["status"] == "live"
    # wayback: ignore_duplicates=True → 기존 행 보존
    db.table("wayback_snapshots").upsert(
        [{"url": "https://a", "status": "queued"}],
        on_conflict="url", ignore_duplicates=True).execute()
    db.table("wayback_snapshots").upsert(
        [{"url": "https://a", "status": "success"}],
        on_conflict="url", ignore_duplicates=True).execute()
    w = db.table("wayback_snapshots").select("status").eq("url", "https://a").execute()
    assert w.data[0]["status"] == "queued"


def test_delete_returns_rows_and_fk_cascade(db):
    s = _mk_story(db, created_at="2020-01-01T00:00:00+00:00")
    db.table("votes").insert({
        "story_id": s["id"], "user_id": "11111111-1111-4111-8111-111111111111",
    }).execute()
    db.table("citation_checks").insert({
        "story_id": s["id"], "url": "https://a", "status": "unchecked",
    }).execute()
    r = (db.table("stories").delete().in_("id", [s["id"]])
         .is_("arweave_tx_id", "null").lte("vote_count", 2).execute())
    assert len(r.data) == 1
    assert db.table("votes").select("id").execute().data == []          # cascade
    assert db.table("citation_checks").select("id").execute().data == []


def test_rpc_cleanup_preserves_captures_and_counts_real_votes(db):
    old = "2020-01-01T00:00:00+00:00"
    orphan = _mk_story(db, created_at=old)
    capture = _mk_story(db, created_at=old, from_capture=True,
                        origin_captured_url="https://dead/2")
    voted = _mk_story(db, created_at=old, vote_count=0)  # 캐시는 0이지만 실표 3
    for i in range(3):
        db.table("votes").insert({
            "story_id": voted["id"],
            "user_id": f"00000000-0000-4000-8000-00000000000{i}",
        }).execute()
    fresh = _mk_story(db)
    resp = db.rpc("delete_orphan_pending_stories",
                  {"p_cutoff": "2026-01-01T00:00:00+00:00", "p_max_votes": 2}).execute()
    assert resp.data == 1  # orphan 만 삭제
    remain = {r["id"] for r in db.table("stories").select("id").execute().data}
    assert remain == {capture["id"], voted["id"], fresh["id"]}
    assert orphan["id"] not in remain
    # 미지의 RPC → PGRST202 (cleanup 레거시 폴백 계약)
    try:
        db.rpc("nonexistent_fn", {}).execute()
        assert False
    except APIError as e:
        assert e.code == "PGRST202"


def _publishable(db, key="a", **over):
    row = {
        "source": "ex.am", "url": f"https://ex.am/{key}", "content_hash": f"hash-{key}",
        "title": "비공개 제목", "body_text": "비공개 캡처 원문", "status": "live", "http_code": 200,
        "captured_at": "2026-12-01T10:00:00Z", "last_checked": "2026-12-02T10:00:00Z",
        "check_count": 3, "value_score": 8, "volatility_score": 4,
    }
    return db.table("captured_posts").insert(row | over).execute().data[0]


def _publish(db, capture, **over):
    params = {
        "p_capture_id": capture["id"], "p_hash": capture["content_hash"], "p_category": "kindness",
        "p_expected_code": capture["http_code"],
        "p_body": "공개 요약", "p_citation_title": "참고 출처", "p_published_at": "2026-12-31T14:59:59Z",
    }
    return db.rpc("publish_capture", params | over).execute().data


@pytest.mark.parametrize(("category", "http_code"), [("kindness", 200), ("kindness", 410), ("critique", 404)])
def test_publish_capture_links_only_the_summary_and_observed_source(db, category, http_code):
    state = {} if http_code == 200 else {
        "status": "deleted", "http_code": http_code, "hard_deleted_at": "2026-12-02T10:00:00Z",
    }
    row = _publishable(db, promotion_retry_at="2026-12-30T00:00:00Z", **state)
    sid = _publish(db, row, p_category=category)
    assert sid and len(sid) == 36
    [story] = db.table("stories").select("*").execute().data
    [check] = db.table("citation_checks").select("*").execute().data
    [log] = db.table("publication_log").select("*").execute().data
    [saved] = db.table("captured_posts").select("*").execute().data
    assert story["id"] == check["story_id"] == log["id"] == saved["promoted_story_id"] == sid
    assert saved["promotion_status"] == "promoted" and saved["promotion_retry_at"] is None
    assert saved["body_text"] == row["body_text"] and "비공개" not in str([story, check, log])
    assert story["category"] == log["category"] == category and story["body"] == "공개 요약"
    assert story["citations"] == [{"uri": row["url"], "title": "참고 출처"}]
    assert story["vote_count"] == 0 and story["from_capture"] is True
    assert story["origin_captured_url"] == row["url"] == check["url"]
    assert story["captured_hard_deleted_at"] == row["hard_deleted_at"] == check["deleted_at"]
    assert (story["value_score"], story["volatility_score"]) == (8, 4)
    assert check["first_seen"] == check["baseline_at"] == row["captured_at"]
    assert check["baseline_hash"] == log["content_hash"] == row["content_hash"]
    assert log["source"] == row["source"] and log["day_kst"] == "2026-12-31"
    assert check["next_check_at"] == log["published_at"] == story["created_at"] == "2026-12-31T14:59:59+00:00"
    assert check["last_checked"] == (log["published_at"] if http_code == 200 else row["last_checked"])
    for field in ("status", "http_code", "check_count"):
        assert check[field] == row[field]


def test_publish_capture_rechecks_state_and_protects_originals(db):
    row = _publishable(db)
    for invalid in (
        {"p_hash": "stale"}, {"p_expected_code": 404}, {"p_category": "critique"}, {"p_category": "other"},
        {"p_body": "  "}, {"p_body": row["body_text"]}, {"p_citation_title": row["body_text"]},
    ):
        assert _publish(db, row, **invalid) is None
    for i, invalid in enumerate((
        {"captured_at": None}, {"body_text": None, "body_ref": "remote"}, {"body_text": " \t\n"},
        {"promotion_status": "blocked_pii"}, {"promoted_story_id": row["id"]}, {"selection_reason": "excluded"},
        {"promotion_retry_at": "2027-01-01T00:00:00Z"},
        {"status": "blocked"}, {"http_code": 403}, {"hard_deleted_at": row["last_checked"]},
        {"status": "deleted", "http_code": 404},
        {"status": "deleted", "http_code": 200, "hard_deleted_at": row["last_checked"]},
    )):
        assert _publish(db, _publishable(db, str(i), **invalid)) is None
    for table in ("stories", "publication_log", "citation_checks"):
        assert db.table(table).select("*").execute().data == []


def test_publish_capture_kst_limit_and_deduplication(db):
    row, other = _publishable(db), _publishable(db, "b")
    assert _publish(db, row)
    assert _publish(db, other) is None
    midnight = "2026-12-31T15:00:00Z"
    assert _publish(db, row, p_published_at=midnight) is None
    copy = _publishable(db, "c", content_hash=row["content_hash"])
    assert _publish(db, copy, p_published_at=midnight) is None
    assert _publish(db, other, p_published_at=midnight)
    days = db.table("publication_log").select("day_kst").order("day_kst").execute().data
    assert days == [{"day_kst": "2026-12-31"}, {"day_kst": "2027-01-01"}]


def test_publish_capture_legacy_duplicates_do_not_consume_quota(db):
    row = _publishable(db)
    legacy = _mk_story(db, from_capture=True, origin_captured_url=row["url"])
    # 옛 승격에서 연결 정보가 일부 누락된 양쪽 경우에도 같은 본문을 다시 발행하지 않는다.
    assert _publish(db, row) is None
    assert _publish(db, _publishable(db, "b", content_hash=row["content_hash"])) is None
    db.table("stories").update({"origin_captured_url": None}).eq("id", legacy["id"]).execute()
    db.table("captured_posts").update({"promoted_story_id": legacy["id"]}).eq("id", row["id"]).execute()
    assert _publish(db, _publishable(db, "d", content_hash=row["content_hash"])) is None
    assert db.table("publication_log").select("*").execute().data == []
    assert _publish(db, _publishable(db, "c"))
    assert db.table("citation_checks").select("*", count="exact").execute().count == 1


def test_publish_capture_rollback_on_citation_failure(db, monkeypatch):
    # 세 번째 쓰기에서 예외가 나도 앞서 쓴 발행 한도와 공개 글이 남지 않아야 한다.
    row = _publishable(db)
    execute = db._conn.execute

    def fail_citation(sql, params=()):
        if "INSERT INTO citation_checks" in sql:
            raise RuntimeError("citation write failed")
        return execute(sql, params)

    from types import SimpleNamespace

    with monkeypatch.context() as patch:
        patch.setattr(db, "_conn", SimpleNamespace(
            execute=fail_citation, rollback=db._conn.rollback, commit=db._conn.commit))
        with pytest.raises(RuntimeError, match="citation write failed"):
            _publish(db, row)
    for table in ("stories", "publication_log", "citation_checks"):
        assert db.table(table).select("*").execute().data == []
    assert _publish(db, row)


def test_publish_capture_competing_workers_do_not_split_daily_quota(db):
    from concurrent.futures import ThreadPoolExecutor

    rows = [_publishable(db, str(i)) for i in range(6)]
    with ThreadPoolExecutor(max_workers=6) as pool:
        winners = [sid for sid in pool.map(lambda r: _publish(db, r), rows) if sid]
    assert len(winners) == 1
    winner = winners[0]
    for table, key in (("stories", "id"), ("citation_checks", "story_id"), ("publication_log", "id")):
        assert db.table(table).select(key).execute().data == [{key: winner}]
    assert db.table("captured_posts").select("promoted_story_id").eq(
        "promotion_status", "promoted").execute().data == [{"promoted_story_id": winner}]


def test_publish_capture_additive_upgrade_and_candidate_index(db, tmp_path):
    import sqlite3

    path = str(tmp_path / "before-publication.db")
    old = "\n".join(line for line in localdb._DDL.splitlines()
                    if not line.strip().startswith(("promoted_story_id", "promotion_status", "promotion_retry_at")))
    with sqlite3.connect(path) as conn:
        conn.executescript(old)
        conn.execute("INSERT INTO captured_posts (id, url, source, first_seen, body_text) "
                     "VALUES ('old', 'https://ex.am', 'ex.am', '2026-12-01', 'private')")
    for _ in range(2):
        client = LocalClient(path, engine=db.engine)
        [row] = client.table("captured_posts").select("*").execute().data
        assert row["body_text"] == "private"
        assert all(row[col] is None for col in ("promotion_status", "promoted_story_id", "promotion_retry_at"))
        plan = client._conn.execute("""
            EXPLAIN QUERY PLAN SELECT id FROM captured_posts WHERE status='live'
             AND captured_at IS NOT NULL AND body_text IS NOT NULL
             AND promotion_status IS NULL AND promoted_story_id IS NULL
             ORDER BY captured_at DESC, id LIMIT 20
        """).fetchall()
        assert any("idx_captured_unpublished" in step[3] for step in plan)


def test_missing_column_error_codes(db):
    try:
        db.table("stories").select("no_such_col").limit(1).execute()
        assert False
    except APIError as e:
        assert e.code == "42703" and "no_such_col" in str(e)
    try:
        db.table("stories").insert({"category": "kindness", "body": "b",
                                    "bogus_col": 1}).execute()
        assert False
    except APIError as e:
        assert e.code == "PGRST204" and "bogus_col" in str(e)


def test_guest_auth_roundtrip(db):
    from services.localauth import issue_guest_token, verify_guest_token
    token, uid = issue_guest_token()
    assert verify_guest_token(token) == uid
    assert verify_guest_token(token + "x") is None
    assert verify_guest_token("guest." + uid + ".deadbeef") is None
    assert verify_guest_token("") is None
    user = db.auth.get_user(token)
    assert user.user.id == uid
    try:
        db.auth.get_user("bogus")
        assert False
    except ValueError:
        pass


def test_ilike_ascii_case_insensitive(db):
    """검색(q=samsung ↔ 'Samsung') ASCII 대소문자 무시 — 엔진 간 패리티 고정."""
    _mk_story(db, body="Samsung Electronics 대규모 리콜")
    r = db.table("stories").select("id").ilike("body", "*samsung*").execute()
    assert len(r.data) == 1
    r2 = (db.table("stories").select("id")
          .or_("body.ilike.*SAMSUNG*,poetic_reason.ilike.*SAMSUNG*").execute())
    assert len(r2.data) == 1


def test_uuid_case_and_format_normalization(db):
    """PG uuid 타입은 대소문자를 흡수 — 로컬 TEXT 도 canonical 로 정규화돼야 한다."""
    s = _mk_story(db)
    got = db.table("stories").select("id").eq("id", s["id"].upper()).execute()
    assert [r["id"] for r in got.data] == [s["id"]]
    uid = "11111111-1111-4111-8111-111111111111"
    v = (db.table("votes")
         .insert({"story_id": s["id"].upper(), "user_id": uid.upper()})
         .execute().data[0])
    assert v["story_id"] == s["id"] and v["user_id"] == uid  # 쓰기+FK 매칭도 canonical


def test_batch_partial_failure_leaves_no_residue(db):
    """PostgREST 배치 원자성: 실패한 배치의 선행 행이 이후 무관한 commit 에
    편승해 저장되면 안 된다(무결성/비무결성 실패 모두)."""
    s = _mk_story(db)
    # (a) 비무결성 실패(PGRST204): 2행째 미지 컬럼 → 1행째도 남지 않아야
    try:
        db.table("citation_checks").insert([
            {"story_id": s["id"], "url": "https://ok", "status": "unchecked"},
            {"story_id": s["id"], "url": "https://bad", "bogus_col": 1},
        ]).execute()
        assert False
    except APIError as e:
        assert e.code == "PGRST204"
    db.table("citation_checks").insert(
        {"story_id": s["id"], "url": "https://later", "status": "unchecked"}).execute()
    urls = {r["url"] for r in db.table("citation_checks").select("url").execute().data}
    assert urls == {"https://later"}
    # (b) 무결성 실패(23505) 배치도 동일
    try:
        db.table("citation_checks").insert([
            {"story_id": s["id"], "url": "https://two", "status": "unchecked"},
            {"story_id": s["id"], "url": "https://later", "status": "unchecked"},
        ]).execute()
        assert False
    except APIError as e:
        assert e.code == "23505"
    db.table("stories").update({"vote_count": 1}).eq("id", s["id"]).execute()
    urls = {r["url"] for r in db.table("citation_checks").select("url").execute().data}
    assert urls == {"https://later"}


def test_multithread_shared_client(db):
    """앱은 이벤트루프 + asyncio.to_thread 풀 여러 스레드에서 단일 커넥션을
    RLock 직렬화로 공유한다 — 두 엔진 모두에서 스레드 간 공유가 성립해야 한다."""
    import threading
    errs: list = []

    def work(i: int):
        try:
            st = _mk_story(db, body=f"스레드 {i}")
            got = db.table("stories").select("id").eq("id", st["id"]).execute()
            assert len(got.data) == 1
        except Exception as e:  # noqa: BLE001
            errs.append(repr(e))

    threads = [threading.Thread(target=work, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errs == []
    n = db.table("stories").select("*", count="exact", head=True).execute().count
    assert n == 8


def test_votes_flow_like_router(db):
    """routers/votes.py 의 실제 시퀀스를 로컬 백엔드로 재현."""
    s = _mk_story(db)
    from services.localauth import issue_guest_token
    token, uid = issue_guest_token()
    user_id = db.auth.get_user(token).user.id
    db.table("votes").insert({"story_id": s["id"], "user_id": user_id}).execute()
    vr = (db.table("votes").select("id", count="exact")
          .eq("story_id", s["id"]).execute())
    assert vr.count == 1
    (db.table("stories").update({"vote_count": vr.count})
     .eq("id", s["id"]).lt("vote_count", vr.count).execute())
    got = db.table("stories").select("vote_count").eq("id", s["id"]).execute()
    assert got.data[0]["vote_count"] == 1
    mine = (db.table("votes").select("story_id,created_at").eq("user_id", uid)
            .order("created_at", desc=True).limit(500).execute())
    assert [r["story_id"] for r in mine.data] == [s["id"]]
