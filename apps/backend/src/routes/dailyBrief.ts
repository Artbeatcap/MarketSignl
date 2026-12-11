import { Hono } from 'hono';
import { mkdir, writeFile } from 'fs/promises';
import { resolve, dirname } from 'path';
import { fileURLToPath } from 'url';
import { getUserFromToken, supabaseAdmin } from '../lib/supabase.js';
import { saveArtifact, getLatestArtifact } from '../services/dailyBrief/store.js';
import { checkArtifactFreshness } from '../services/dailyBrief/freshness.js';
import {
  batchCounts,
  blankSend,
  briefApiBuild,
  createMemorySendLedger,
  formatEtTime,
  formatGeneratedEt,
  insideMorningSendWindow,
  readTrigger,
  supabaseSendLedger,
  type BriefSendInsert,
  type BriefSendRow,
  type BriefSendTrigger,
  type SendLedger,
} from '../services/dailyBrief/sendGuard.js';
import { postDailyBriefAlert } from '../services/dailyBrief/alert.js';
import { assessCatalystHold } from '../lib/briefQaLive.js';
import { parseDailyContent } from '../services/dailyBrief/validate.js';
import { sanitizeAiField, sanitizeDailySections } from '../lib/briefSanitize.js';
import { filterMoversByType } from '../lib/tickerMeta.js';
import {
  buildPreheader,
  buildSubject,
  renderDailyBriefEmail,
} from '../services/dailyBrief/renderEmail.js';
import {
  fetchRecipients,
  sendBatchInBackground,
  sendTestEmail,
} from '../services/dailyBrief/sendEmail.js';
import { getApiBaseUrl } from '../services/dailyBrief/brand.js';
import { ZodError } from 'zod';
import { loadWeekAhead } from '../lib/weekAheadLoad.js';
import { buildThisWeekBlock, ATLAS_HARD_RULE, ATLAS_CALENDAR_OUTPUT_RULES } from '../lib/weekAhead.js';
import { refreshEarningsCalendar } from '../lib/earningsCalendarRefresh.js';
import { unsubscribeByToken } from '../lib/newsletter.js';
import { buildLiveAtlasPrompt, flagStalePrompt, prepareDailyContent } from '../lib/briefQaLive.js';
import { classifyRun, formatQaCodes, guardMorningSend, priorCloseWeekday, renderQa, ROUTE_CHECKS, saveBriefRun } from '../lib/briefRenderQa.js';
export { ROUTE_CHECKS };
import { supabaseBriefDb } from '../services/dailyBrief/briefStore.js';
import { publishGatedBrief, type PublishResult } from '../services/dailyBrief/publish.js';
import {
  accountForMorningPush,
  holdMorningPush,
  sendDailyBriefPush,
  type BriefPushResult,
} from '../services/dailyBrief/push.js';
import { easternDay } from '../services/dailyBrief/easternDay.js';
import { checkDailyBriefReceipts } from '../services/dailyBrief/receipts.js';
import { registerPublicBriefRoutes } from '../services/dailyBrief/publicRead.js';
import type { DailyContent, StoredDailyBrief } from '../services/dailyBrief/types.js';

/** Flip to false to hold a brief whose every section fell back to the skeleton. */
export const SEND_SKELETON_ONLY = true;

export function briefPassLine(content: { section_outcomes?: Array<{ section: string; outcome: string }> }): string {
  const rows = content.section_outcomes ?? [];
  const written = rows.filter((row) => row.outcome === 'model' || row.outcome === 'model after repair');
  if (rows.length > 0 && written.length === rows.length) {
    return `BRIEF pass (full ${written.length}/${rows.length})`;
  }
  const fallen = rows
    .filter((row) => row.outcome.startsWith('skeleton'))
    .map((row) => {
      const reason = row.outcome
        .replace(/^(?:skeleton\b[:\s]*)+/i, '')
        .replace(/^\((.*)\)$/, '$1')
        .trim();
      return reason ? `${row.section} skeleton ${reason}` : `${row.section} skeleton`;
    });
  const detail = fallen.length ? `: ${fallen.join(', ')}` : '';
  return `BRIEF PARTIAL ${written.length}/${rows.length}${detail}`;
}
import type { SupabaseClient } from '@supabase/supabase-js';

const __filename = fileURLToPath(import.meta.url);
const __dirname = dirname(__filename);
const DRY_RUN_PATH = resolve(__dirname, '../../tmp/daily-brief-dryrun.html');

const internalDailyBriefRoute = new Hono();
const publicDailyBriefRoute = new Hono();

type SendHooks = {
  loadArtifact?: (supabase: SupabaseClient) => Promise<StoredDailyBrief | null>;
  prepare?: typeof prepareDailyContent;
  publish?: (content: DailyContent) => Promise<PublishResult>;
  push?: (input: { asOf: string; content: DailyContent; onlyUserId?: string }) => Promise<BriefPushResult>;
  fetchRecipients?: typeof fetchRecipients;
  sendBatch?: (
    ...args: Parameters<typeof sendBatchInBackground>
  ) => Promise<{ sent: number; failed: number; total: number } | void>;
  sendTest?: typeof sendTestEmail;
  loadWeekAhead?: () => Promise<{ rows: Awaited<ReturnType<typeof loadWeekAhead>>['rows'] }>;
  /** Test-only. Keeps saveBriefRun off the production brief_runs table. */
  writeBriefRun?: (path: string, body: string) => Promise<void>;
  /** Test-only. Rewrites the rendered HTML after the guard and before renderQa. */
  alterRenderedHtml?: (html: string) => string;
  /** Clock for subscriber sends. Rehearsals may still pass a body clock. */
  now?: () => number;
  /** Test-only in-memory stand-in for brief_sends. */
  claimSend?: SendLedger['claim'];
  updateSend?: SendLedger['update'];
  latestSend?: SendLedger['latest'];
};

let sendHooks: SendHooks | null = null;
let testLedger: SendLedger | null = null;

export function setDailyBriefSendHooksForTests(next: SendHooks | null): void {
  sendHooks = next;
  testLedger = next ? createMemorySendLedger() : null;
}

function activeLedger(): SendLedger {
  if (sendHooks?.claimSend && sendHooks.updateSend && sendHooks.latestSend) {
    return {
      claim: sendHooks.claimSend,
      update: sendHooks.updateSend,
      latest: sendHooks.latestSend,
      rows: () => [],
    };
  }
  if (testLedger) return testLedger;
  return supabaseSendLedger;
}

class LedgerStop {
  constructor(readonly response: Response) {}
}

function alreadyAttemptedLine(asOf: string, existing: BriefSendRow): string {
  const when = formatEtTime(Date.parse(existing.createdAt));
  const counts =
    existing.sentCount == null || existing.failedCount == null || existing.recipientCount == null
      ? 'counts unknown'
      : `sent ${existing.sentCount} of ${existing.recipientCount}`;
  return (
    `BRIEF SEND REFUSED morning ${asOf}: already attempted at ${when} ` +
    `(status ${existing.status}, ${counts}, trigger ${existing.trigger}). ` +
    `Set that brief_sends row to void to send again.`
  );
}

let publicDbOverride: ReturnType<typeof supabaseBriefDb> | null = null;

export function setBriefPublicDbForTests(
  next: ReturnType<typeof supabaseBriefDb> | null
): void {
  publicDbOverride = next;
}

function briefDb() {
  return publicDbOverride ?? supabaseBriefDb(supabaseAdmin);
}

registerPublicBriefRoutes(publicDailyBriefRoute, {
  db: briefDb,
  userFromAuthHeader: async (header) => {
    if (!header?.startsWith('Bearer ')) return null;
    return getUserFromToken(header.slice(7));
  },
});

/** Shared ingest secret with weekly; optional DAILY_CONTENT_INGEST_SECRET override. */
function checkIngestSecret(c: { req: { header: (name: string) => string | undefined } }): boolean {
  const secret = c.req.header('x-ingest-secret');
  const expected =
    process.env.DAILY_CONTENT_INGEST_SECRET || process.env.WEEKLY_CONTENT_INGEST_SECRET;
  return !!expected && secret === expected;
}

function checkCronSecret(c: { req: { header: (name: string) => string | undefined } }): boolean {
  const secret = c.req.header('x-cron-secret');
  const expected = process.env.CRON_SECRET;
  return !!expected && secret === expected;
}

internalDailyBriefRoute.post('/ingest', async (c) => {
  if (!checkIngestSecret(c)) {
    return c.json({ success: false, error: 'Unauthorized' }, 401);
  }

  let body: unknown;
  try {
    body = await c.req.json();
  } catch {
    return c.json({ success: false, error: 'Invalid JSON body' }, 400);
  }

  try {
    const content = parseDailyContent(body);
    await flagStalePrompt(content.promptVersion);
    content.sections = sanitizeDailySections(content.sections);
    if (content.preheader) content.preheader = sanitizeAiField(content.preheader);
    const before = content.movers.length;
    content.movers = await filterMoversByType(content.movers);
    console.log(
      JSON.stringify({
        event: 'movers_filter',
        candidates: before,
        rendered: content.movers.length,
      })
    );
    if (content.movers.length < 3) {
      console.warn(`[daily-brief] movers_filter rendered ${content.movers.length} (< 3)`);
    }
    const { id } = await saveArtifact(supabaseAdmin, content);
    console.log(`[daily-brief] Ingested artifact ${id} for ${content.date_label}`);
    return c.json({ success: true, id });
  } catch (err) {
    if (err instanceof ZodError) {
      return c.json(
        {
          success: false,
          error: 'Invalid artifact shape',
          details: err.errors.map((e) => `${e.path.join('.')}: ${e.message}`),
        },
        400
      );
    }
    console.error('[daily-brief] Ingest error:', err);
    return c.json(
      { success: false, error: err instanceof Error ? err.message : 'Ingest failed' },
      500
    );
  }
});

internalDailyBriefRoute.post('/send', async (c) => {
  if (!checkCronSecret(c)) {
    return c.json({ success: false, error: 'Unauthorized' }, 401);
  }

  const dryRun = c.req.query('dryRun') === '1';
  const testEmail = c.req.query('testEmail');
  const force = c.req.query('force') === '1';
  const forceReason = (c.req.header('x-brief-force-reason') ?? '').trim();
  const trigger: BriefSendTrigger = readTrigger(c.req.header('x-brief-trigger'));
  if (force && !forceReason) {
    return c.json({ success: false, error: 'force_reason_required' }, 400);
  }
  // A click in the n8n editor sends trigger "test". That stays a dry run unless forced.
  const manualDry = trigger === 'test' && !force;
  const rehearsal = dryRun || !!testEmail || manualDry;

  // A rehearsal may carry its own artifact and clock. A subscriber send never does.
  let inline: { artifact?: unknown; clock?: string } = {};
  if (rehearsal && (c.req.header('content-type') ?? '').includes('application/json')) {
    try {
      inline = (await c.req.json()) as typeof inline;
    } catch {
      return c.json({ success: false, error: 'Invalid JSON body' }, 400);
    }
  }
  const clockMs = inline.clock ? Date.parse(inline.clock) : sendHooks?.now ? sendHooks.now() : Date.now();
  if (Number.isNaN(clockMs)) return c.json({ success: false, error: `Invalid clock: ${inline.clock}` }, 400);
  const clock = new Date(clockMs);
  const asOf = easternDay(clockMs);
  const ledger = activeLedger();

  async function ledgerStep<T>(step: string, fn: () => Promise<T>): Promise<T | LedgerStop> {
    try {
      return await fn();
    } catch (err) {
      const message = err instanceof Error ? err.message : String(err);
      await postDailyBriefAlert(
        `BRIEF SEND LEDGER UNAVAILABLE morning ${asOf}: ${step}: ${message}. Nothing was emailed.`
      );
      return new LedgerStop(
        c.json({ success: false, error: 'ledger_unavailable', skipped: true, step }, 503)
      );
    }
  }

  async function recordBlock(row: BriefSendInsert): Promise<void> {
    try {
      await ledger.claim(row);
    } catch (err) {
      const message = err instanceof Error ? err.message : String(err);
      console.error('[daily-brief] blocked-row write failed:', err);
      await postDailyBriefAlert(
        `BRIEF SEND LEDGER WRITE FAILED morning ${asOf}: could not record the block (${message}). A later run today may not see it.`
      );
    }
  }

  if (!rehearsal && !force && !insideMorningSendWindow(clockMs)) {
    try {
      await ledger.claim(blankSend({
        asOf,
        status: 'skipped',
        trigger,
        forced: false,
        forceReason: null,
        clock,
      }));
    } catch (err) {
      console.error('[daily-brief] skipped-row write failed:', err);
    }
    await postDailyBriefAlert(
      `BRIEF SEND REFUSED morning ${asOf}: outside the send window at ${formatEtTime(clockMs)} (trigger ${trigger})`
    );
    return c.json({ success: false, error: 'outside_send_window', skipped: true }, 409);
  }

  if (!rehearsal && !force) {
    const earlierResult = await ledgerStep('blocked check', () => ledger.latest(asOf, 'morning', 'blocked'));
    if (earlierResult instanceof LedgerStop) return earlierResult.response;
    if (earlierResult) {
      const codes = earlierResult.qaCodes ?? [];
      await postDailyBriefAlert(
        `BRIEF SEND REFUSED morning ${asOf}: blocked earlier today (${codes.join(', ') || 'none'})`
      );
      return c.json({ success: false, error: 'blocked_earlier_today', skipped: true, codes }, 409);
    }
  }

  let stored: StoredDailyBrief | null;
  if (inline.artifact) {
    let parsed: DailyContent;
    try {
      parsed = parseDailyContent(inline.artifact);
    } catch (err) {
      const details = err instanceof ZodError ? err.errors.map((e) => `${e.path.join('.')}: ${e.message}`) : [String(err)];
      return c.json({ success: false, error: 'Invalid artifact shape', details }, 400);
    }
    parsed.sections = sanitizeDailySections(parsed.sections);
    if (parsed.preheader) parsed.preheader = sanitizeAiField(parsed.preheader);
    parsed.movers = await filterMoversByType(parsed.movers);
    stored = {
      id: 'inline',
      date_label: parsed.date_label,
      generated_at: clock.toISOString(),
      data_stale: parsed.data_stale,
      artifact: parsed,
      received_at: clock.toISOString(),
    };
  } else {
    stored = await (sendHooks?.loadArtifact ?? getLatestArtifact)(supabaseAdmin);
  }
  const tag = inline.artifact ? `[REHEARSAL clock ${clock.toISOString()}] ` : '';
  const freshness = checkArtifactFreshness(stored, clockMs);

  if (!freshness.ok) {
    console.warn(`[daily-brief] Send skipped: ${freshness.reason}`);
    return c.json({ success: false, error: freshness.reason, skipped: true }, 409);
  }

  const verdict = assessCatalystHold(stored!.artifact as Parameters<typeof assessCatalystHold>[0]);
  if (verdict.hold) {
    console.warn(`[daily-brief] Send held: ${verdict.codes.join(",")}`);
    if (!rehearsal) {
      await recordBlock(blankSend({
        asOf,
        status: 'blocked',
        trigger,
        forced: force,
        forceReason,
        clock,
        artifactId: stored!.id,
        artifactGeneratedAt: stored!.generated_at,
        qaStatus: 'blocked',
        qaCodes: verdict.codes,
      }));
    }
    await postDailyBriefAlert(verdict.alert);
    return c.json({ success: false, error: "top story unexplained", skipped: true, held: true, codes: verdict.codes }, 409);
  }

  const storedContent = stored!.artifact;
  const prepared = await (sendHooks?.prepare ?? prepareDailyContent)({
    content: storedContent,
    edition: 'morning',
    notify: !dryRun && !manualDry,
    persist: !rehearsal,
    now: clock,
  });
  const guarded = guardMorningSend({
    content: prepared.content,
    weekday: priorCloseWeekday(prepared.content.date_label),
    moves: prepared.moves,
  });
  const content = guarded.content;
  if (guarded.status !== 'pass') {
    await postDailyBriefAlert(
      `${tag}BRIEF QA FIXED morning ${content.date_label}\nrepairs: ${guarded.repairs.join(', ') || 'none'}\nomitted: ${guarded.omitted.join(', ') || 'none'}`
    );
  }
  const placeholderUnsub = `${getApiBaseUrl()}/api/daily-brief/unsubscribe?token=preview`;
  const weekAhead = sendHooks?.loadWeekAhead
    ? await sendHooks.loadWeekAhead()
    : await loadWeekAhead();
  const calendar = weekAhead.rows;

  const renderedHtml = renderDailyBriefEmail({
    content,
    preheader: content.preheader || buildPreheader(content),
    unsubscribeUrl: placeholderUnsub,
    calendar: guarded.calendar.length ? guarded.calendar : calendar,
    priorLevels: prepared.gradedLines,
    tapeCaption: guarded.tapeCaption,
  });
  const previewHtml = sendHooks?.alterRenderedHtml ? sendHooks.alterRenderedHtml(renderedHtml) : renderedHtml;
  const renderCodes = renderQa({
    html: previewHtml,
    tapeCaption: guarded.tapeCaption,
    expectedCaption: guarded.tapeCaption,
    topStory: guarded.topStory,
    calendarBlocks: (guarded.calendar.length ? guarded.calendar : calendar).length ? 1 : 0,
  });
  const draftBlocks = [...(prepared.qa.blockCodes ?? []), ...guarded.blockCodes];
  const hardRender = renderCodes.filter((code) => code !== 'headline_irrelevant');
  const renderStatus = hardRender.length || draftBlocks.length
    ? 'blocked'
    : classifyRun(renderCodes, guarded.repairs, renderCodes);
  const blockedCodes = [...hardRender, ...draftBlocks];
  console.log(JSON.stringify({ event: 'brief_qa', asOf: content.date_label, edition: 'morning', status: renderStatus, blocks: renderStatus === 'blocked' ? renderCodes.length : 0, blocksBeforeRepair: renderCodes.length, repairs: guarded.repairs }));
  console.log(JSON.stringify({ event: 'render_qa', status: renderCodes.length ? 'blocked' : 'pass', repairs: guarded.repairs, codes: renderCodes, isoDateSnippets: renderCodes.isoDateSnippets }));
  if (renderCodes.isoDateSnippets.length) {
    console.error(JSON.stringify({ event: 'iso_date', field: null, snippets: renderCodes.isoDateSnippets }));
  }
  // A blocked render does not go out, including a skeleton brief.
  if (!dryRun && !manualDry && renderStatus === 'blocked') {
    if (!testEmail) {
      await recordBlock(blankSend({
        asOf,
        status: 'blocked',
        trigger,
        forced: force,
        forceReason,
        clock,
        artifactId: stored!.id,
        artifactGeneratedAt: stored!.generated_at,
        qaStatus: 'blocked',
        qaCodes: blockedCodes,
        newsCount: prepared.qa.newsCount ?? null,
      }));
    }
    await postDailyBriefAlert(
      `${tag}BRIEF QA BLOCKED morning ${content.date_label}\ncodes: ${formatQaCodes(blockedCodes, renderCodes.isoDateSnippets)}` +
        (prepared.qa.blockMessages?.length ? `\n${prepared.qa.blockMessages.join('\n')}` : '')
    );
    return c.json(
      { success: false, error: 'brief qa blocked', skipped: true, held: true, codes: blockedCodes, blockMessages: prepared.qa.blockMessages ?? [] },
      409
    );
  }
  let outbound = content;
  if (outbound !== content) {
    outbound = guardMorningSend({
      content: outbound,
      weekday: priorCloseWeekday(outbound.date_label),
    }).content;
  }
  if (outbound !== content) {
    await postDailyBriefAlert(
      `${tag}BRIEF QA BLOCKED morning ${content.date_label}\nrepairs: ${guarded.repairs.join(', ') || 'none'}\ncodes: ${formatQaCodes(renderCodes, renderCodes.isoDateSnippets)}`
    );
  }
  const html =
    outbound === content
      ? previewHtml
      : renderDailyBriefEmail({
          content: outbound,
          preheader: buildPreheader(outbound),
          unsubscribeUrl: placeholderUnsub,
          calendar: guarded.calendar.length ? guarded.calendar : calendar,
          priorLevels: prepared.gradedLines,
          tapeCaption: guarded.tapeCaption,
        });
  if (storedContent.assembly === 'skeleton' && !SEND_SKELETON_ONLY) {
    const reasons = (storedContent.section_outcomes ?? [])
      .map((row) => `${row.section} ${row.outcome}`)
      .join(', ');
    if (!rehearsal) {
      await recordBlock(blankSend({
        asOf,
        status: 'blocked',
        trigger,
        forced: force,
        forceReason,
        clock,
        artifactId: stored!.id,
        artifactGeneratedAt: stored!.generated_at,
        qaStatus: 'blocked',
        qaCodes: ['skeleton'],
        newsCount: prepared.qa.newsCount ?? null,
      }));
    }
    await postDailyBriefAlert(`BRIEF SKELETON ONLY ${storedContent.date_label}: ${reasons}`);
    return c.json({ success: false, error: 'skeleton only', skipped: true, held: true }, 409);
  }
  const passLine = `${tag}${briefPassLine(storedContent)}`;
  const saveRun = () => saveBriefRun({
    asOf: content.date_label,
    edition: 'morning',
    payload: { content: outbound, qa: prepared.qa, render: renderCodes, repairs: guarded.repairs },
    alert: async (subject, body) => postDailyBriefAlert(`${subject}\n${body}`),
    write: sendHooks?.writeBriefRun,
  });

  // Rehearsals keep this order and never claim.
  if (rehearsal) {
    await postDailyBriefAlert(passLine);
    if (sendHooks?.writeBriefRun) await saveRun();

    if (dryRun || manualDry) {
      await mkdir(resolve(__dirname, '../../tmp'), { recursive: true });
      await writeFile(DRY_RUN_PATH, html, 'utf-8');
      console.log(`[daily-brief] Dry run HTML written to ${DRY_RUN_PATH}`);

      const body = {
        success: true as const,
        dryRun: true as const,
        html,
        htmlPath: DRY_RUN_PATH,
        subject: buildSubject(content),
        preheader: buildPreheader(content),
        qa: { ...prepared.qa, status: renderStatus, renderCodes },
      };
      if (manualDry) {
        await postDailyBriefAlert(
          `BRIEF SEND DRY morning ${content.date_label}: a manual run was treated as a dry run`
        );
        return c.json({ ...body, reason: 'manual_test_run' });
      }
      return c.json(body);
    }

    const sendTest = sendHooks?.sendTest ?? sendTestEmail;
    const result = await sendTest(outbound, testEmail!, calendar, prepared.gradedLines, guarded.tapeCaption);
    if (!result.ok) {
      await postDailyBriefAlert(`Test send failed to ${testEmail}: ${result.error}`);
      return c.json({ success: false, error: result.error }, 500);
    }

    return c.json({
      success: true,
      testEmail,
      subject: buildSubject(content),
      preheader: outbound.preheader || buildPreheader(outbound),
      slack: passLine,
      repairs: guarded.repairs,
      qa: { ...prepared.qa, status: renderStatus, renderCodes },
      content: inline.artifact ? outbound : undefined,
      messageId: (result as { messageId?: string }).messageId,
    });
  }

  // There is no resend override on this route. claimed, sending, sent, and
  // failed all lock the day. To send that date again on purpose, set that
  // brief_sends row's status to 'void' in Supabase by hand. void is outside
  // the unique index, so a later claim can insert.
  const claimedResult = await ledgerStep('claim', () => ledger.claim(blankSend({
    asOf,
    status: 'claimed',
    trigger,
    forced: force,
    forceReason,
    clock,
    artifactId: stored!.id,
    artifactGeneratedAt: stored!.generated_at,
    qaStatus: prepared.qa.status,
    qaCodes: blockedCodes,
    newsCount: prepared.qa.newsCount ?? null,
  })));
  if (claimedResult instanceof LedgerStop) return claimedResult.response;
  if (!claimedResult.ok) {
    await postDailyBriefAlert(alreadyAttemptedLine(asOf, claimedResult.existing));
    return c.json({ success: false, error: 'already_sent', skipped: true, asOf: claimedResult.existing.asOf }, 409);
  }
  const claimId = claimedResult.row.id;

  let published: PublishResult;
  let recipients: Awaited<ReturnType<typeof fetchRecipients>>;
  try {
    await postDailyBriefAlert(passLine);
    await saveRun();
    published = sendHooks?.publish
      ? await sendHooks.publish(outbound)
      : await publishGatedBrief(briefDb(), outbound);
    recipients = await (sendHooks?.fetchRecipients ?? fetchRecipients)(supabaseAdmin);
    if (recipients.length === 0) {
      const skippedWrite = await ledgerStep('skipped', () => ledger.update(claimId, { status: 'skipped' }));
      if (skippedWrite instanceof LedgerStop) return skippedWrite.response;
      await postDailyBriefAlert('Send skipped: no opted-in verified recipients');
      return c.json({ success: false, error: 'No recipients', skipped: true }, 409);
    }
    const sendingWrite = await ledgerStep('sending', () =>
      ledger.update(claimId, { status: 'sending', recipientCount: recipients.length })
    );
    if (sendingWrite instanceof LedgerStop) return sendingWrite.response;
  } catch (err) {
    const message = err instanceof Error ? err.message : String(err);
    const marked = await ledgerStep('mark failed', () => ledger.update(claimId, { status: 'failed' }));
    if (marked instanceof LedgerStop) return marked.response;
    await postDailyBriefAlert(
      `BRIEF SEND ERROR morning ${asOf}: ${message}. Nothing was emailed. The row is failed and locks the day; set it to void to send again.`
    );
    return c.json({ success: false, error: 'send_error', skipped: true }, 500);
  }

  await postDailyBriefAlert(
    `BRIEF SENT morning ${content.date_label}: ${recipients.length} recipients, trigger ${trigger}, forced ${force ? 'yes' : 'no'}, artifact generated ${formatGeneratedEt(stored!.generated_at)}, api build ${briefApiBuild()}, qa ${prepared.qa.status} (${prepared.qa.fixes ?? 0} fixes)`
  );

  const sendBatch = sendHooks?.sendBatch ?? sendBatchInBackground;
  const mailedCalendar = guarded.calendar.length ? guarded.calendar : calendar;

  async function recordDelivery(
    patch: { status: 'sent' | 'failed'; recipientCount: number; sentCount: number; failedCount: number },
    line: string,
    counts: { sent: number; failed: number; total: number },
  ): Promise<void> {
    try {
      await ledger.update(claimId, patch);
    } catch (err) {
      const message = err instanceof Error ? err.message : String(err);
      await postDailyBriefAlert(
        `BRIEF SEND LEDGER WRITE FAILED morning ${asOf}: emails went out (sent ${counts.sent}, failed ${counts.failed} of ${counts.total}) but the row could not be updated (${message}). The row still locks the day.`
      );
    }
    await postDailyBriefAlert(line);
  }

  const delivery = Promise.resolve(
    sendBatch(outbound, recipients, mailedCalendar, prepared.gradedLines, guarded.tapeCaption)
  ).then(async (raw) => {
    const counts = batchCounts(raw, recipients.length);
    if (counts.failed > 0) {
      await recordDelivery(
        {
          status: 'failed',
          recipientCount: counts.total,
          sentCount: counts.sent,
          failedCount: counts.failed,
        },
        `BRIEF SEND FAILED morning ${content.date_label}: sent ${counts.sent}, failed ${counts.failed} of ${counts.total}`,
        counts,
      );
      return;
    }
    await recordDelivery(
      {
        status: 'sent',
        recipientCount: counts.total,
        sentCount: counts.sent,
        failedCount: counts.failed,
      },
      `BRIEF DELIVERED morning ${content.date_label}: sent ${counts.sent}, failed ${counts.failed} of ${counts.total}`,
      counts,
    );
  }, async (err) => {
    const message = err instanceof Error ? err.message : String(err);
    console.error('[daily-brief] Background send failed:', err);
    try {
      await ledger.update(claimId, { status: 'failed' });
    } catch (writeErr) {
      const writeMessage = writeErr instanceof Error ? writeErr.message : String(writeErr);
      console.error('[daily-brief] failed-row write failed:', writeErr);
      await postDailyBriefAlert(
        `BRIEF SEND LEDGER WRITE FAILED morning ${asOf}: emails went out (counts unknown) but the row could not be updated (${writeMessage}). The row still locks the day.`
      );
    }
    await postDailyBriefAlert(`BRIEF SEND FAILED morning ${content.date_label}: ${message}`);
  });
  if (sendHooks) await delivery;
  else void delivery;

  return c.json({
    success: true,
    status: 'sending',
    recipientCount: recipients.length,
    date_label: content.date_label,
    qa: prepared.qa,
    push: published.status === 'stored' ? 'deferred' : 'disabled',
  });
});

internalDailyBriefRoute.post('/push', async (c) => {
  if (!checkCronSecret(c)) {
    return c.json({ success: false, error: 'Unauthorized' }, 401);
  }
  const asOf = easternDay(Date.now());
  const row = await briefDb().getMorning(asOf);
  if (!row) return c.json({ success: true, skipped: 'no_brief', asOf });
  try {
    const result = await sendDailyBriefPush(supabaseAdmin, { asOf, content: row.content });
    return c.json({ success: true, asOf, ...result });
  } catch (err) {
    const message = err instanceof Error ? err.message : String(err);
    await postDailyBriefAlert(`Brief push failed: ${message}`);
    return c.json({ success: false, error: message }, 500);
  }
});

internalDailyBriefRoute.post('/push-hold', async (c) => {
  if (!checkCronSecret(c)) {
    return c.json({ success: false, error: 'Unauthorized' }, 401);
  }
  const asOf = c.req.query('asOf') || easternDay(Date.now());
  const result = await holdMorningPush(supabaseAdmin, asOf);
  if ('skipped' in result && result.skipped === 'no_brief') {
    return c.json({ success: false, ...result }, 404);
  }
  if ('skipped' in result) return c.json({ success: false, ...result }, 409);
  return c.json({ success: true, ...result });
});

internalDailyBriefRoute.post('/push-check', async (c) => {
  if (!checkCronSecret(c)) {
    return c.json({ success: false, error: 'Unauthorized' }, 401);
  }
  const result = await accountForMorningPush(supabaseAdmin);
  return c.json({ success: true, ...result });
});

internalDailyBriefRoute.post('/push-test', async (c) => {
  if (!checkCronSecret(c)) {
    return c.json({ success: false, error: 'Unauthorized' }, 401);
  }
  const userId = c.req.query('userId') ?? '';
  if (!/^[0-9a-f-]{36}$/i.test(userId)) {
    return c.json({ success: false, error: 'userId is required' }, 400);
  }
  const row = await briefDb().getNewestPublished();
  if (!row) return c.json({ success: false, error: 'no_brief' }, 404);
  try {
    const result = await (sendHooks?.push
      ? sendHooks.push({ asOf: row.as_of, content: row.content, onlyUserId: userId })
      : sendDailyBriefPush(supabaseAdmin, {
          asOf: row.as_of,
          content: row.content,
          onlyUserId: userId,
        }));
    return c.json({ success: true, asOf: row.as_of, ...result });
  } catch (err) {
    const message = err instanceof Error ? err.message : String(err);
    await postDailyBriefAlert(`Brief push-test failed: ${message}`);
    return c.json({ success: false, error: message }, 500);
  }
});

internalDailyBriefRoute.post('/push-receipts', async (c) => {
  if (!checkCronSecret(c)) {
    return c.json({ success: false, error: 'Unauthorized' }, 401);
  }
  try {
    const result = await checkDailyBriefReceipts(supabaseAdmin);
    return c.json(result);
  } catch (err) {
    const message = err instanceof Error ? err.message : String(err);
    await postDailyBriefAlert(`Brief push receipts failed: ${message}`);
    return c.json({ success: false, error: message }, 500);
  }
});

/** FACTS + PRIOR CALLS + hard rules for Options Plunge / n8n. No reference-note text. */
internalDailyBriefRoute.get('/atlas-prompt', async (c) => {
  if (!checkCronSecret(c) && !checkIngestSecret(c)) {
    return c.json({ success: false, error: 'Unauthorized' }, 401);
  }
  const edition = c.req.query('edition') === 'close' ? 'close' : 'morning';
  const movers = (c.req.query('tickers') ?? '')
    .split(',')
    .map((ticker) => ticker.trim().toUpperCase())
    .filter((ticker) => /^[A-Z.]{1,6}$/.test(ticker))
    .slice(0, 12);
  try {
    const prompt = await buildLiveAtlasPrompt(edition, movers);
    return c.json({ success: true, edition, ...prompt });
  } catch (err) {
    const message = err instanceof Error ? err.message : String(err);
    return c.json({ success: false, error: message }, 503);
  }
});

/** Nightly FMP cache refresh. Never called from the 8:30 send path. */
internalDailyBriefRoute.post('/refresh-calendar', async (c) => {
  if (!checkCronSecret(c)) {
    return c.json({ success: false, error: 'Unauthorized' }, 401);
  }
  try {
    const result = await refreshEarningsCalendar();
    return c.json({ success: true, ...result });
  } catch (err) {
    const message = err instanceof Error ? err.message : String(err);
    console.error('[week-ahead] refresh-calendar failed:', message);
    await postDailyBriefAlert(`Earnings calendar refresh failed: ${message}`);
    return c.json({ success: false, error: message }, 500);
  }
});

/**
 * Structured calendar + Atlas THIS WEEK block for Options Plunge / n8n.
 * Reads the cache. Does not call FMP.
 */
internalDailyBriefRoute.get('/week-ahead', async (c) => {
  if (!checkCronSecret(c) && !checkIngestSecret(c)) {
    return c.json({ success: false, error: 'Unauthorized' }, 401);
  }
  const weekAhead = await loadWeekAhead();
  return c.json({
    success: true,
    rows: weekAhead.rows,
    promptBlock: buildThisWeekBlock(weekAhead.rows),
    hardRule: ATLAS_HARD_RULE,
    outputRules: ATLAS_CALENDAR_OUTPUT_RULES,
    log: weekAhead.log,
  });
});

publicDailyBriefRoute.get('/unsubscribe', async (c) => {
  const token = c.req.query('token');
  if (!token) {
    return c.html(
      '<html><body style="font-family:sans-serif;padding:40px;text-align:center;"><h1>Invalid link</h1><p>Missing unsubscribe token.</p></body></html>',
      400
    );
  }

  const { data, error } = await supabaseAdmin
    .from('profiles')
    .update({ daily_brief_opt_in: false })
    .eq('unsubscribe_token', token)
    .select('id')
    .maybeSingle();

  if (!error && data?.id) {
    await supabaseAdmin
      .from('newsletter_subscribers')
      .update({
        status: 'unsubscribed',
        unsubscribed_at: new Date().toISOString(),
        unsubscribe_reason: 'email_link',
      })
      .eq('user_id', data.id)
      .eq('status', 'subscribed');
  }

  if (error) {
    console.error('[daily-brief] Unsubscribe error:', error);
    return c.html(
      '<html><body style="font-family:sans-serif;padding:40px;text-align:center;"><h1>Something went wrong</h1><p>Please try again later or contact support@chartsignl.com.</p></body></html>',
      500
    );
  }

  if (!data) {
    const newsletter = await unsubscribeByToken(token, 'email_link');
    if (!newsletter.ok) {
      return c.html(
        '<html><body style="font-family:sans-serif;padding:40px;text-align:center;"><h1>Link not found</h1><p>This unsubscribe link is invalid or has already been used.</p></body></html>',
        404
      );
    }
  }

  return c.html(`<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Unsubscribed — ChartSignl</title>
</head>
<body style="margin:0;padding:40px 20px;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;background:#FAFAF9;color:#57534E;text-align:center;">
  <div style="max-width:480px;margin:0 auto;background:#fff;border-radius:12px;padding:40px 32px;box-shadow:0 1px 3px rgba(0,0,0,0.08);">
    <div style="font-size:11px;letter-spacing:0.18em;text-transform:uppercase;font-weight:700;color:#14B8A6;margin-bottom:12px;">ChartSignl</div>
    <h1 style="font-size:24px;color:#0b1220;margin:0 0 12px;">You're unsubscribed</h1>
    <p style="font-size:16px;line-height:1.6;margin:0 0 24px;">You won't receive ChartSignl Morning Brief emails anymore.</p>
    <a href="https://app.chartsignl.com" style="display:inline-block;padding:12px 24px;background:#3B82F6;color:#fff;text-decoration:none;border-radius:8px;font-weight:600;">Open ChartSignl</a>
  </div>
</body>
</html>`);
});

export { internalDailyBriefRoute, publicDailyBriefRoute };
