-- Private remote object catalog. Apply after 013 when using Supabase.
begin;
alter table public.captured_posts
  add column if not exists body_ref text,
  add column if not exists selection_reason text,
  add column if not exists selected_at timestamptz;
create index if not exists idx_captured_selected
  on public.captured_posts(selected_at) where selected_at is not null;
create index if not exists idx_captured_manifest
  on public.captured_posts(capture_manifest_path) where capture_manifest_path is not null;
create index if not exists idx_captured_unmigrated_body
  on public.captured_posts(id) where body_text is not null;
create index if not exists idx_captured_original_hash
  on public.captured_posts(content_hash) where captured_at is not null;

create table if not exists public.capture_bundles (
  id text primary key,
  file_id text not null unique,
  size_bytes bigint not null default 0 check (size_bytes >= 0),
  sha256 text,
  verified_at timestamptz
);
create table if not exists public.capture_bundle_entries (
  id text primary key,
  bundle_id text not null references public.capture_bundles(id),
  member text not null,
  sha256 text not null,
  created_at timestamptz not null default now()
);
create index if not exists idx_capture_entries_bundle on public.capture_bundle_entries(bundle_id);
alter table public.capture_bundles enable row level security;
alter table public.capture_bundle_entries enable row level security;
revoke all on public.capture_bundles, public.capture_bundle_entries from anon, authenticated;
grant select, insert, update, delete on public.capture_bundles, public.capture_bundle_entries to service_role;

create or replace function public.prune_verified_capture_body(p_id uuid, p_ref text, p_sha256 text)
returns boolean language plpgsql security invoker set search_path = pg_catalog, public as $$
begin
  update public.captured_posts as p set body_text = null
  where p.id = p_id and p.body_ref = p_ref
    and encode(sha256(convert_to(p.body_text, 'UTF8')), 'hex') = p_sha256
    and exists (
      select 1 from public.capture_bundle_entries e
      join public.capture_bundles b on b.id = e.bundle_id
      where e.id = p_ref and e.sha256 = p_sha256 and b.verified_at is not null
    );
  return found;
end;
$$;
revoke all on function public.prune_verified_capture_body(uuid,text,text) from public, anon, authenticated;
grant execute on function public.prune_verified_capture_body(uuid,text,text) to service_role;
commit;
