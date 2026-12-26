-- Private local capture selection. Apply after 013 when using Supabase.
-- Keep body_ref on older rows so rechecks cannot overwrite existing evidence.
begin;
alter table public.captured_posts
  add column if not exists body_ref text,
  add column if not exists selection_reason text,
  add column if not exists selected_at timestamptz;
create index if not exists idx_captured_selected
  on public.captured_posts(selected_at) where selected_at is not null;
create index if not exists idx_captured_manifest
  on public.captured_posts(capture_manifest_path) where capture_manifest_path is not null;
create index if not exists idx_captured_original_hash
  on public.captured_posts(content_hash) where captured_at is not null;

-- Retire the old body-removal RPC. Preserve all data and historical references.
drop function if exists public.prune_verified_capture_body(uuid, text, text);
commit;
