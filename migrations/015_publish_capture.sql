-- 014 이후 적용. 캡처 원문과 발행 기록은 서버에서만 접근한다.
begin;

alter table public.captured_posts
  add column if not exists promoted_story_id uuid,
  add column if not exists promotion_status text,
  add column if not exists promotion_retry_at timestamptz;
alter table public.citation_checks add column if not exists deleted_at timestamptz;

create index if not exists idx_captured_unpublished
  on public.captured_posts(status, captured_at desc, id)
  where body_text is not null and captured_at is not null
    and promotion_status is null and promoted_story_id is null;
create index if not exists idx_captured_promoted_hash
  on public.captured_posts(content_hash)
  where promoted_story_id is not null or promotion_status = 'promoted';

-- id는 공개 글의 UUID다. 글이 삭제돼도 일일 한도와 중복 방지 기록은 유지한다.
create table if not exists public.publication_log (
  id uuid primary key,
  category text not null check (category in ('kindness', 'critique')),
  source text not null,
  content_hash text not null unique,
  published_at timestamptz not null,
  day_kst text not null,
  unique (day_kst, category)
);
alter table public.publication_log enable row level security;
revoke all on public.publication_log from public, anon, authenticated;
grant select, insert on public.publication_log to service_role;
drop policy if exists publication_log_svc on public.publication_log;
create policy publication_log_svc on public.publication_log for all to service_role
  using (true) with check (true);

-- 호출자는 익명화 및 검사를 마친 요약과 인용 제목만 전달한다.
create or replace function public.publish_capture(
  p_capture_id uuid, p_hash text, p_category text, p_body text,
  p_citation_title text, p_published_at timestamptz, p_expected_code int
) returns uuid
language plpgsql
security invoker
set search_path = ''
as $$
declare
  c public.captured_posts%rowtype;
  story_id uuid := gen_random_uuid();
begin
  if p_category is null or p_category not in ('kindness', 'critique')
     or p_published_at is null or coalesce(p_hash, '') !~ '[^[:space:]]'
     or coalesce(p_body, '') !~ '[^[:space:]]' or coalesce(p_citation_title, '') !~ '[^[:space:]]'
  then return null;
  end if;

  select * into c from public.captured_posts
   where id = p_capture_id and content_hash = p_hash and http_code = p_expected_code
     and captured_at is not null and body_text ~ '[^[:space:]]' and selection_reason is null
     and promoted_story_id is null and promotion_status is null
     and (promotion_retry_at is null or promotion_retry_at <= p_published_at)
     and ((status = 'deleted' and http_code in (404, 410) and hard_deleted_at is not null)
       or (p_category = 'kindness' and status = 'live' and http_code = 200 and hard_deleted_at is null))
   for update;
  if not found or btrim(c.body_text, E' \n\r\t') in
       (btrim(p_body, E' \n\r\t'), btrim(p_citation_title, E' \n\r\t'))
  then return null;
  end if;

  if exists (select 1 from public.captured_posts
              where content_hash = p_hash
                and (promoted_story_id is not null or promotion_status = 'promoted')
             union all
             select 1 from public.captured_posts prev
             join public.stories s on s.origin_captured_url = prev.url
              where prev.content_hash = p_hash and prev.captured_at is not null)
  then return null;
  end if;

  insert into public.publication_log (id, category, source, content_hash, published_at, day_kst)
  values (story_id, p_category, c.source, p_hash, p_published_at,
          to_char(p_published_at at time zone 'Asia/Seoul', 'YYYY-MM-DD'));
  insert into public.stories (id, category, body, citations, created_at, from_capture,
      origin_captured_url, captured_hard_deleted_at, volatility_score, value_score)
  values (story_id, p_category, p_body,
          jsonb_build_array(jsonb_build_object('uri', c.url, 'title', p_citation_title)),
          p_published_at, true, c.url, c.hard_deleted_at, c.volatility_score, c.value_score);
  insert into public.citation_checks (story_id, url, status, http_code, first_seen,
      last_checked, check_count, baseline_at, baseline_hash, deleted_at, next_check_at)
  values (story_id, c.url, c.status, c.http_code, c.captured_at,
          case when c.http_code = 200 then p_published_at else c.last_checked end,
          c.check_count, c.captured_at, p_hash,
          coalesce(c.deleted_at, c.hard_deleted_at), p_published_at);
  update public.captured_posts
     set promoted_story_id = story_id, promotion_status = 'promoted', promotion_retry_at = null
   where id = p_capture_id;
  return story_id;
exception when unique_violation then
  -- URL·본문·한국 날짜별 분류 중복 시 이 블록의 변경은 모두 롤백된다.
  return null;
end;
$$;

revoke all on function public.publish_capture(uuid, text, text, text, text, timestamptz, int)
  from public, anon, authenticated;
grant execute on function public.publish_capture(uuid, text, text, text, text, timestamptz, int)
  to service_role;

commit;
