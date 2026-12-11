-- One subscriber send per morning. claimed, sending, sent, and failed take the lock.
-- To send a date again on purpose, set that row's status to 'void' by hand.
-- void, skipped, and blocked are outside the unique index.
create table if not exists public.brief_sends (
  id uuid primary key default gen_random_uuid(),
  as_of date not null,
  edition text not null,
  status text not null check (status in ('claimed', 'sending', 'sent', 'failed', 'blocked', 'skipped', 'void')),
  trigger text not null check (trigger in ('production', 'test', 'unknown')),
  forced boolean not null default false,
  force_reason text,
  artifact_id text,
  artifact_generated_at timestamptz,
  qa_status text,
  qa_codes text[],
  qa_clock timestamptz,
  news_count int,
  recipient_count int,
  sent_count int,
  failed_count int,
  api_build text,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

create unique index if not exists brief_sends_one_active_per_day
  on public.brief_sends (as_of, edition)
  where status in ('claimed', 'sending', 'sent', 'failed');

alter table public.brief_sends enable row level security;
revoke all on public.brief_sends from anon, authenticated;
grant select, insert, update, delete on public.brief_sends to service_role;
