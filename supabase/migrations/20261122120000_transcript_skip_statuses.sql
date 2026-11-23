-- Person-source outcomes that are logged and not retried, and that must not
-- page Slack: the weekly cap, and a video with no native captions.
-- Apply on the same database the personal transcript workflow writes to.

alter table public.transcripts drop constraint if exists transcripts_status_check;

alter table public.transcripts
  add constraint transcripts_status_check
  check (status in ('saved', 'waiting', 'failed', 'skipped_cap', 'no_native_captions'));
