import { supabaseAdmin } from '../../lib/supabase.js';
import { parseGeneratedAt } from '../briefShared/parseGeneratedAt.js';
import { easternClock } from './freshness.js';

/** Subscriber sends open at 07:00 ET. */
export const SEND_WINDOW_START_ET = 7 * 60;
/** Subscriber sends close at 10:30 ET, inclusive. */
export const SEND_WINDOW_END_ET = 10 * 60 + 30;

export type BriefSendStatus =
  | 'claimed'
  | 'sending'
  | 'sent'
  | 'failed'
  | 'blocked'
  | 'skipped'
  | 'void';

export type BriefSendTrigger = 'production' | 'test' | 'unknown';

/** Statuses that occupy the one-row-per-day unique index. */
export const LOCKING_STATUSES = ['claimed', 'sending', 'sent', 'failed'] as const;
const LOCKING = new Set<BriefSendStatus>(LOCKING_STATUSES);

export interface BriefSendRow {
  id: string;
  asOf: string;
  edition: string;
  status: BriefSendStatus;
  trigger: BriefSendTrigger;
  forced: boolean;
  forceReason: string | null;
  artifactId: string | null;
  artifactGeneratedAt: string | null;
  qaStatus: string | null;
  qaCodes: string[] | null;
  qaClock: string | null;
  newsCount: number | null;
  recipientCount: number | null;
  sentCount: number | null;
  failedCount: number | null;
  apiBuild: string | null;
  createdAt: string;
  updatedAt: string;
}

export type BriefSendInsert = Omit<BriefSendRow, 'id' | 'createdAt' | 'updatedAt'>;
export type BriefSendPatch = Partial<Omit<BriefSendRow, 'id' | 'asOf' | 'edition' | 'createdAt'>>;

export type ClaimResult =
  | { ok: true; row: BriefSendRow }
  | { ok: false; existing: BriefSendRow };

export interface SendLedger {
  claim(row: BriefSendInsert): Promise<ClaimResult>;
  update(id: string, patch: BriefSendPatch): Promise<void>;
  latest(asOf: string, edition: string, status: BriefSendStatus): Promise<BriefSendRow | null>;
  rows(): BriefSendRow[];
}

export function easternWeekdayIndex(ms: number): number {
  const name = new Intl.DateTimeFormat('en-US', {
    timeZone: 'America/New_York',
    weekday: 'short',
  }).format(new Date(ms));
  return ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'].indexOf(name);
}

export function insideMorningSendWindow(ms: number): boolean {
  const weekday = easternWeekdayIndex(ms);
  if (weekday < 1 || weekday > 5) return false;
  const clock = easternClock(ms);
  return clock.minutes >= SEND_WINDOW_START_ET && clock.minutes <= SEND_WINDOW_END_ET;
}

export function formatEtTime(ms: number): string {
  const time = new Intl.DateTimeFormat('en-US', {
    timeZone: 'America/New_York',
    hour: 'numeric',
    minute: '2-digit',
    hour12: true,
  }).format(new Date(ms));
  return `${time} ET`;
}

export function formatGeneratedEt(raw: string | null | undefined): string {
  if (!raw) return 'unknown';
  const ms = parseGeneratedAt(raw);
  if (Number.isNaN(ms)) return raw;
  return formatEtTime(ms);
}

export function briefApiBuild(): string {
  const sha = process.env.BRIEF_API_BUILD_SHA?.trim();
  return sha || 'unknown';
}

export function readTrigger(header: string | undefined): BriefSendTrigger {
  const value = (header ?? '').trim();
  if (value === 'production' || value === 'test') return value;
  return 'unknown';
}

export function blankSend(args: {
  asOf: string;
  status: BriefSendStatus;
  trigger: BriefSendTrigger;
  forced: boolean;
  forceReason: string | null;
  clock: Date;
  artifactId?: string | null;
  artifactGeneratedAt?: string | null;
  qaStatus?: string | null;
  qaCodes?: string[] | null;
  newsCount?: number | null;
}): BriefSendInsert {
  return {
    asOf: args.asOf,
    edition: 'morning',
    status: args.status,
    trigger: args.trigger,
    forced: args.forced,
    forceReason: args.forced ? args.forceReason : null,
    artifactId: args.artifactId ?? null,
    artifactGeneratedAt: args.artifactGeneratedAt ?? null,
    qaStatus: args.qaStatus ?? null,
    qaCodes: args.qaCodes ?? null,
    qaClock: args.clock.toISOString(),
    newsCount: args.newsCount ?? null,
    recipientCount: null,
    sentCount: null,
    failedCount: null,
    apiBuild: briefApiBuild(),
  };
}

export function createMemorySendLedger(): SendLedger {
  const stored: BriefSendRow[] = [];
  let seq = 0;
  return {
    rows: () => stored.map((row) => ({ ...row, qaCodes: row.qaCodes ? [...row.qaCodes] : null })),
    async latest(asOf, edition, status) {
      const hits = stored.filter((row) => row.asOf === asOf && row.edition === edition && row.status === status);
      if (!hits.length) return null;
      return { ...hits[hits.length - 1], qaCodes: hits[hits.length - 1].qaCodes ? [...hits[hits.length - 1].qaCodes!] : null };
    },
    async claim(row) {
      if (LOCKING.has(row.status)) {
        const existing = stored.find(
          (item) => item.asOf === row.asOf && item.edition === row.edition && LOCKING.has(item.status)
        );
        if (existing) {
          return { ok: false, existing: { ...existing, qaCodes: existing.qaCodes ? [...existing.qaCodes] : null } };
        }
      }
      const now = new Date().toISOString();
      const saved: BriefSendRow = {
        ...row,
        qaCodes: row.qaCodes ? [...row.qaCodes] : null,
        id: `mem-${++seq}`,
        createdAt: now,
        updatedAt: now,
      };
      stored.push(saved);
      return { ok: true, row: { ...saved, qaCodes: saved.qaCodes ? [...saved.qaCodes] : null } };
    },
    async update(id, patch) {
      const row = stored.find((item) => item.id === id);
      if (!row) throw new Error(`brief send ${id} not found`);
      Object.assign(row, patch, { updatedAt: new Date().toISOString() });
      if (patch.qaCodes) row.qaCodes = [...patch.qaCodes];
    },
  };
}

type DbSend = Record<string, unknown>;

function toDb(row: BriefSendInsert): DbSend {
  return {
    as_of: row.asOf,
    edition: row.edition,
    status: row.status,
    trigger: row.trigger,
    forced: row.forced,
    force_reason: row.forceReason,
    artifact_id: row.artifactId,
    artifact_generated_at: row.artifactGeneratedAt,
    qa_status: row.qaStatus,
    qa_codes: row.qaCodes,
    qa_clock: row.qaClock,
    news_count: row.newsCount,
    recipient_count: row.recipientCount,
    sent_count: row.sentCount,
    failed_count: row.failedCount,
    api_build: row.apiBuild,
  };
}

function fromDb(raw: DbSend): BriefSendRow {
  const codes = raw.qa_codes;
  return {
    id: String(raw.id),
    asOf: String(raw.as_of).slice(0, 10),
    edition: String(raw.edition),
    status: raw.status as BriefSendStatus,
    trigger: raw.trigger as BriefSendTrigger,
    forced: Boolean(raw.forced),
    forceReason: raw.force_reason == null ? null : String(raw.force_reason),
    artifactId: raw.artifact_id == null ? null : String(raw.artifact_id),
    artifactGeneratedAt: raw.artifact_generated_at == null ? null : String(raw.artifact_generated_at),
    qaStatus: raw.qa_status == null ? null : String(raw.qa_status),
    qaCodes: Array.isArray(codes) ? codes.map(String) : null,
    qaClock: raw.qa_clock == null ? null : String(raw.qa_clock),
    newsCount: raw.news_count == null ? null : Number(raw.news_count),
    recipientCount: raw.recipient_count == null ? null : Number(raw.recipient_count),
    sentCount: raw.sent_count == null ? null : Number(raw.sent_count),
    failedCount: raw.failed_count == null ? null : Number(raw.failed_count),
    apiBuild: raw.api_build == null ? null : String(raw.api_build),
    createdAt: String(raw.created_at),
    updatedAt: String(raw.updated_at),
  };
}

function toPatch(patch: BriefSendPatch): DbSend {
  const out: DbSend = { updated_at: new Date().toISOString() };
  if (patch.status !== undefined) out.status = patch.status;
  if (patch.trigger !== undefined) out.trigger = patch.trigger;
  if (patch.forced !== undefined) out.forced = patch.forced;
  if (patch.forceReason !== undefined) out.force_reason = patch.forceReason;
  if (patch.artifactId !== undefined) out.artifact_id = patch.artifactId;
  if (patch.artifactGeneratedAt !== undefined) out.artifact_generated_at = patch.artifactGeneratedAt;
  if (patch.qaStatus !== undefined) out.qa_status = patch.qaStatus;
  if (patch.qaCodes !== undefined) out.qa_codes = patch.qaCodes;
  if (patch.qaClock !== undefined) out.qa_clock = patch.qaClock;
  if (patch.newsCount !== undefined) out.news_count = patch.newsCount;
  if (patch.recipientCount !== undefined) out.recipient_count = patch.recipientCount;
  if (patch.sentCount !== undefined) out.sent_count = patch.sentCount;
  if (patch.failedCount !== undefined) out.failed_count = patch.failedCount;
  if (patch.apiBuild !== undefined) out.api_build = patch.apiBuild;
  return out;
}

async function lockingRow(asOf: string, edition: string): Promise<BriefSendRow | null> {
  const { data, error } = await supabaseAdmin
    .from('brief_sends')
    .select('*')
    .eq('as_of', asOf)
    .eq('edition', edition)
    .in('status', [...LOCKING_STATUSES])
    .order('created_at', { ascending: false })
    .limit(1)
    .maybeSingle();
  if (error) throw new Error(error.message);
  return data ? fromDb(data as DbSend) : null;
}

export const supabaseSendLedger: SendLedger = {
  rows: () => [],
  async latest(asOf, edition, status) {
    const { data, error } = await supabaseAdmin
      .from('brief_sends')
      .select('*')
      .eq('as_of', asOf)
      .eq('edition', edition)
      .eq('status', status)
      .order('created_at', { ascending: false })
      .limit(1)
      .maybeSingle();
    if (error) throw new Error(error.message);
    return data ? fromDb(data as DbSend) : null;
  },
  async claim(row) {
    const { data, error } = await supabaseAdmin.from('brief_sends').insert(toDb(row)).select('*').single();
    if (error) {
      if (error.code === '23505') {
        const existing = await lockingRow(row.asOf, row.edition);
        if (!existing) throw new Error(error.message);
        return { ok: false, existing };
      }
      throw new Error(error.message);
    }
    return { ok: true, row: fromDb(data as DbSend) };
  },
  async update(id, patch) {
    const { error } = await supabaseAdmin.from('brief_sends').update(toPatch(patch)).eq('id', id);
    if (error) throw new Error(error.message);
  },
};

export function batchCounts(
  raw: { sent: number; failed: number; total: number } | void | undefined,
  total: number
): { sent: number; failed: number; total: number } {
  if (raw && typeof raw.sent === 'number' && typeof raw.failed === 'number' && typeof raw.total === 'number') {
    return raw;
  }
  return { sent: total, failed: 0, total };
}
