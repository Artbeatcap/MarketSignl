/**
 * Subscriber-send guard: one send per day, weekday morning window, manual runs dry.
 * Run: npx tsx scripts/run-named-test.ts dailyBriefSendGuard
 */
import assert from 'node:assert/strict';

import { createMemorySendLedger, type BriefSendInsert, type BriefSendPatch, type BriefSendStatus } from '../../services/dailyBrief/sendGuard.js';

process.env.SUPABASE_URL ||= 'https://example.supabase.co';
process.env.SUPABASE_SERVICE_ROLE_KEY ||= 'test-service-role-key';
process.env.SENDGRID_API_KEY ||= 'SG.test-key';
process.env.CRON_SECRET = 'test-cron';
delete process.env.SLACK_BOT_TOKEN;
delete process.env.ALERT_WEBHOOK_URL;
delete process.env.BRIEF_API_BUILD_SHA;

const route = await import('../dailyBrief.js');

const THU = 'Thursday, December 10, 2026';
const THU_GEN = '2026-12-10T12:34:00.000Z';
const THU_845 = Date.parse('2026-12-10T13:45:00.000Z');
const THU_847 = Date.parse('2026-12-10T13:47:00.000Z');
const THU_900 = Date.parse('2026-12-10T14:00:00.000Z');
const THU_915 = Date.parse('2026-12-10T14:15:00.000Z');
const THU_930 = Date.parse('2026-12-10T14:30:00.000Z');
const WED = 'Wednesday, December 9, 2026';
const WED_GEN = '2026-12-09T12:34:00.000Z';
const WED_2025 = Date.parse('2026-12-10T01:25:00.000Z');
const SAT_0900 = Date.parse('2026-12-12T14:00:00.000Z');

let passed = 0;
async function test(name: string, fn: () => Promise<void>) {
  try {
    await fn();
    passed += 1;
    console.log(`  ✓ ${name}`);
  } catch (err) {
    console.error(`  ✗ ${name}`);
    throw err;
  }
}

function artifact(label: string, generatedAt: string) {
  return {
    id: 'art-1',
    date_label: label,
    generated_at: generatedAt,
    received_at: generatedAt,
    data_stale: false,
    artifact: {
      schema_version: 1,
      date_label: label,
      generated_at: generatedAt,
      data_stale: false,
      assembly: 'full' as const,
      section_outcomes: [{ section: 'opening', outcome: 'model' }],
      tape: [{ symbol: 'SPY', price: '$500.00', pct: 0.2 }],
      sectors: [],
      movers: [],
      levels: {},
      catalyst_bullets: [],
      headlines: [],
      sections: {
        opening_bias: 'The open is set.',
        session_setup_html: '<p>One.</p>',
        key_level_note: 'The line is set.',
        todays_watch_html: '<p>Housing starts today.</p>',
        biggest_risk: 'Support is close.',
        signoff: '',
      },
    },
  };
}

type Qa = {
  status: string;
  fixes: number;
  blocks: number;
  warns: number;
  blockCodes: string[];
  newsCount?: number;
};

const passQa = (): Qa => ({ status: 'pass', fixes: 0, blocks: 0, warns: 0, blockCodes: [], newsCount: 4 });
const blockQa = (): Qa => ({
  status: 'blocked',
  fixes: 0,
  blocks: 1,
  warns: 0,
  blockCodes: ['unknown_ticker'],
  newsCount: 2,
});

async function harness(options: {
  now: () => number;
  label?: string;
  generatedAt?: string;
  qa?: () => Qa;
  recipients?: number;
  batch?: () => Promise<{ sent: number; failed: number; total: number }> | { sent: number; failed: number; total: number };
  claimSend?: (row: BriefSendInsert) => ReturnType<ReturnType<typeof createMemorySendLedger>['claim']>;
  updateSend?: (id: string, patch: BriefSendPatch) => Promise<void>;
  latestSend?: (asOf: string, edition: string, status: BriefSendStatus) => Promise<null>;
  publish?: () => Promise<{ status: 'stored'; asOf: string; complete: boolean; missing: number }>;
}) {
  const ledger = createMemorySendLedger();
  const warnings: string[] = [];
  let batches = 0;
  let prepares = 0;
  let writes = 0;
  const label = options.label ?? THU;
  const generatedAt = options.generatedAt ?? THU_GEN;
  const recipientCount = options.recipients ?? 2;
  const original = console.warn;
  console.warn = (...args: unknown[]) => {
    warnings.push(args.map(String).join(' '));
  };
  route.setDailyBriefSendHooksForTests({
    now: options.now,
    loadArtifact: async () => artifact(label, generatedAt),
    prepare: async ({ content }) => {
      prepares += 1;
      return { content, gradedLines: [], qa: (options.qa ?? passQa)() };
    },
    loadWeekAhead: async () => ({ rows: [] }),
    publish: async () => {
      if (options.publish) return options.publish();
      return { status: 'stored' as const, asOf: '2026-12-10', complete: true, missing: 0 };
    },
    fetchRecipients: async () =>
      Array.from({ length: recipientCount }, (_, index) => ({
        id: `u${index}`,
        email: `u${index}@example.com`,
        unsubscribe_token: '00000000-0000-4000-8000-000000000001',
      })),
    sendBatch: async () => {
      batches += 1;
      if (options.batch) return options.batch();
      return { sent: recipientCount, failed: 0, total: recipientCount };
    },
    writeBriefRun: async () => {
      writes += 1;
    },
    claimSend: options.claimSend ?? ((row) => ledger.claim(row)),
    updateSend: options.updateSend ?? ((id, patch) => ledger.update(id, patch)),
    latestSend: options.latestSend ?? ((asOf, edition, status) => ledger.latest(asOf, edition, status)),
  });

  async function send(headers: Record<string, string> = {}, query = '') {
    const response = await route.internalDailyBriefRoute.request(`/send${query}`, {
      method: 'POST',
      headers: { 'x-cron-secret': 'test-cron', ...headers },
    });
    const body = (await response.json()) as {
      success?: boolean;
      error?: string;
      skipped?: boolean;
      dryRun?: boolean;
      reason?: string;
      asOf?: string;
      codes?: string[];
      status?: string;
      step?: string;
      held?: boolean;
    };
    return { status: response.status, body };
  }

  return {
    send,
    ledger,
    warnings,
    counts: () => ({ batches, prepares, writes }),
    restore: () => {
      console.warn = original;
      route.setDailyBriefSendHooksForTests(null);
    },
  };
}

await test('Thu 8:45 production pass sends once and posts sent then delivered', async () => {
  const h = await harness({ now: () => THU_845 });
  try {
    const result = await h.send({ 'x-brief-trigger': 'production' });
    assert.equal(result.status, 200);
    assert.equal(result.body.status, 'sending');
    assert.equal(h.counts().batches, 1);
    const row = h.ledger.rows().find((item) => item.status === 'sent');
    assert.ok(row);
    assert.equal(row?.sentCount, 2);
    assert.equal(row?.failedCount, 0);
    assert.equal(row?.newsCount, 4);
    assert.equal(row?.qaClock, new Date(THU_845).toISOString());
    const sentAt = h.warnings.findIndex((line) => line.includes('BRIEF SENT'));
    const deliveredAt = h.warnings.findIndex((line) => line.includes('BRIEF DELIVERED'));
    assert.ok(sentAt >= 0 && deliveredAt > sentAt, h.warnings.join('\n'));
    assert.match(h.warnings[sentAt], /trigger production/);
    assert.match(h.warnings[sentAt], /forced no/);
    assert.match(h.warnings[sentAt], /qa pass \(0 fixes\)/);
    assert.match(h.warnings[deliveredAt], /sent 2, failed 0 of 2/);
  } finally {
    h.restore();
  }
});

await test('a second call the same morning is already_sent and does not send', async () => {
  const clock = { ms: THU_845 };
  const h = await harness({ now: () => clock.ms });
  try {
    const first = await h.send({ 'x-brief-trigger': 'production' });
    assert.equal(first.status, 200);
    clock.ms = THU_847;
    const second = await h.send({ 'x-brief-trigger': 'production' });
    assert.equal(second.status, 409);
    assert.equal(second.body.error, 'already_sent');
    assert.equal(second.body.asOf, '2026-12-10');
    assert.equal(h.counts().batches, 1);
  } finally {
    h.restore();
  }
});

await test('two calls at once send exactly once', async () => {
  const h = await harness({ now: () => THU_845 });
  try {
    const [a, b] = await Promise.all([
      h.send({ 'x-brief-trigger': 'production' }),
      h.send({ 'x-brief-trigger': 'production' }),
    ]);
    assert.deepEqual([a.status, b.status].sort(), [200, 409]);
    const errors = [a.body.error, b.body.error].filter(Boolean);
    assert.deepEqual(errors, ['already_sent']);
    assert.equal(h.counts().batches, 1);
  } finally {
    h.restore();
  }
});

await test('Wed 8:25 PM production is outside the send window', async () => {
  const h = await harness({ now: () => WED_2025, label: WED, generatedAt: WED_GEN });
  try {
    const result = await h.send({ 'x-brief-trigger': 'production' });
    assert.equal(result.status, 409);
    assert.equal(result.body.error, 'outside_send_window');
    assert.equal(h.counts().batches, 0);
    assert.equal(h.ledger.rows().some((row) => row.status === 'skipped'), true);
    assert.equal(h.ledger.rows().some((row) => row.status === 'sent' || row.status === 'claimed'), false);
  } finally {
    h.restore();
  }
});

await test('a manual n8n run is a dry run and writes no claim', async () => {
  const h = await harness({ now: () => WED_2025, label: WED, generatedAt: WED_GEN });
  try {
    const result = await h.send({ 'x-brief-trigger': 'test' });
    assert.equal(result.status, 200);
    assert.equal(result.body.dryRun, true);
    assert.equal(result.body.reason, 'manual_test_run');
    assert.equal(h.counts().batches, 0);
    assert.equal(h.ledger.rows().length, 0);
    assert.ok(h.warnings.some((line) => line.includes('manual run was treated as a dry run')));
  } finally {
    h.restore();
  }
});

await test('a morning block holds the day and a later pass does not re-run QA', async () => {
  let qa = blockQa;
  const clock = { ms: THU_845 };
  const h = await harness({ now: () => clock.ms, qa: () => qa() });
  try {
    const blocked = await h.send({ 'x-brief-trigger': 'production' });
    assert.equal(blocked.status, 409);
    assert.equal(blocked.body.error, 'brief qa blocked');
    assert.ok(blocked.body.codes?.includes('unknown_ticker'));
    const preparesAfterBlock = h.counts().prepares;
    qa = passQa;
    clock.ms = THU_930;
    const later = await h.send({ 'x-brief-trigger': 'production' });
    assert.equal(later.status, 409);
    assert.equal(later.body.error, 'blocked_earlier_today');
    assert.deepEqual(later.body.codes, ['unknown_ticker']);
    assert.equal(h.counts().prepares, preparesAfterBlock);
    assert.equal(h.counts().batches, 0);
  } finally {
    h.restore();
  }
});

await test('force with a reason sends after a block, and force without a reason is 400', async () => {
  const clock = { ms: THU_845 };
  let qa = blockQa;
  const h = await harness({ now: () => clock.ms, qa: () => qa() });
  try {
    const missing = await h.send({ 'x-brief-trigger': 'production', 'x-brief-force-reason': '' }, '?force=1');
    assert.equal(missing.status, 400);
    assert.equal(missing.body.error, 'force_reason_required');
    const blocked = await h.send({ 'x-brief-trigger': 'production' });
    assert.equal(blocked.body.error, 'brief qa blocked');
    qa = passQa;
    clock.ms = THU_930;
    const forced = await h.send(
      { 'x-brief-trigger': 'production', 'x-brief-force-reason': 'morning block was wrong' },
      '?force=1'
    );
    assert.equal(forced.status, 200);
    assert.equal(h.counts().batches, 1);
    const sent = h.ledger.rows().find((row) => row.status === 'sent');
    assert.equal(sent?.forced, true);
    assert.equal(sent?.forceReason, 'morning block was wrong');
  } finally {
    h.restore();
  }
});

await test('force after a sent row is still already_sent', async () => {
  const h = await harness({ now: () => THU_845 });
  try {
    const first = await h.send({ 'x-brief-trigger': 'production' });
    assert.equal(first.status, 200);
    const forced = await h.send(
      { 'x-brief-trigger': 'production', 'x-brief-force-reason': 'try again' },
      '?force=1'
    );
    assert.equal(forced.status, 409);
    assert.equal(forced.body.error, 'already_sent');
    assert.equal(h.counts().batches, 1);
  } finally {
    h.restore();
  }
});

await test('Saturday morning is outside the send window', async () => {
  const h = await harness({ now: () => SAT_0900 });
  try {
    const result = await h.send({ 'x-brief-trigger': 'production' });
    assert.equal(result.status, 409);
    assert.equal(result.body.error, 'outside_send_window');
    assert.equal(h.counts().batches, 0);
  } finally {
    h.restore();
  }
});

await test('a missing trigger header still sends and the Slack line says trigger unknown', async () => {
  const h = await harness({ now: () => THU_845 });
  try {
    const result = await h.send();
    assert.equal(result.status, 200);
    assert.equal(h.counts().batches, 1);
    assert.ok(h.warnings.some((line) => line.includes('BRIEF SENT') && line.includes('trigger unknown')));
  } finally {
    h.restore();
  }
});

await test('two failures of 33 mark the row failed and alert the counts', async () => {
  const h = await harness({
    now: () => THU_845,
    recipients: 33,
    batch: () => ({ sent: 31, failed: 2, total: 33 }),
  });
  try {
    const result = await h.send({ 'x-brief-trigger': 'production' });
    assert.equal(result.status, 200);
    const row = h.ledger.rows().find((item) => item.status === 'failed');
    assert.ok(row);
    assert.equal(row?.sentCount, 31);
    assert.equal(row?.failedCount, 2);
    assert.ok(h.warnings.some((line) => line.includes('BRIEF SEND FAILED') && line.includes('sent 31, failed 2 of 33')));
  } finally {
    h.restore();
  }
});

await test('dryRun at 8:25 PM still renders and writes no ledger row', async () => {
  const h = await harness({ now: () => WED_2025, label: WED, generatedAt: WED_GEN });
  try {
    const result = await h.send({}, '?dryRun=1');
    assert.equal(result.status, 200);
    assert.equal(result.body.dryRun, true);
    assert.equal(h.counts().batches, 0);
    assert.equal(h.ledger.rows().length, 0);
  } finally {
    h.restore();
  }
});

await test('a failed batch keeps the day locked and the refusal names the counts', async () => {
  const clock = { ms: THU_845 };
  const h = await harness({
    now: () => clock.ms,
    recipients: 33,
    batch: () => ({ sent: 31, failed: 2, total: 33 }),
  });
  try {
    const first = await h.send({ 'x-brief-trigger': 'production' });
    assert.equal(first.status, 200);
    clock.ms = THU_900;
    const second = await h.send({ 'x-brief-trigger': 'production' });
    assert.equal(second.status, 409);
    assert.equal(second.body.error, 'already_sent');
    assert.equal(h.counts().batches, 1);
    assert.ok(h.warnings.some((line) => line.includes('status failed, sent 31 of 33')));
  } finally {
    h.restore();
  }
});

await test('a thrown batch keeps the day locked', async () => {
  const clock = { ms: THU_845 };
  const h = await harness({
    now: () => clock.ms,
    batch: () => Promise.reject(new Error('smtp down')),
  });
  try {
    const first = await h.send({ 'x-brief-trigger': 'production' });
    assert.equal(first.status, 200);
    clock.ms = THU_900;
    const second = await h.send({ 'x-brief-trigger': 'production' });
    assert.equal(second.status, 409);
    assert.equal(second.body.error, 'already_sent');
    assert.equal(h.counts().batches, 1);
  } finally {
    h.restore();
  }
});

await test('voiding a failed row allows one more send', async () => {
  const clock = { ms: THU_845 };
  let failNext = true;
  const h = await harness({
    now: () => clock.ms,
    recipients: 33,
    batch: () => {
      if (!failNext) return { sent: 33, failed: 0, total: 33 };
      return { sent: 31, failed: 2, total: 33 };
    },
  });
  try {
    const first = await h.send({ 'x-brief-trigger': 'production' });
    assert.equal(first.status, 200);
    const failed = h.ledger.rows().find((row) => row.status === 'failed');
    assert.ok(failed);
    await h.ledger.update(failed.id, { status: 'void' });
    failNext = false;
    clock.ms = THU_915;
    const again = await h.send({ 'x-brief-trigger': 'production' });
    assert.equal(again.status, 200);
    assert.equal(h.counts().batches, 2);
  } finally {
    h.restore();
  }
});

await test('force after a failed row is still already_sent', async () => {
  const clock = { ms: THU_845 };
  const h = await harness({
    now: () => clock.ms,
    recipients: 33,
    batch: () => ({ sent: 31, failed: 2, total: 33 }),
  });
  try {
    const first = await h.send({ 'x-brief-trigger': 'production' });
    assert.equal(first.status, 200);
    clock.ms = THU_900;
    const forced = await h.send(
      { 'x-brief-trigger': 'production', 'x-brief-force-reason': 'retry the failures' },
      '?force=1'
    );
    assert.equal(forced.status, 409);
    assert.equal(forced.body.error, 'already_sent');
    assert.equal(h.counts().batches, 1);
  } finally {
    h.restore();
  }
});

await test('a thrown blocked-earlier read is ledger_unavailable and sends nothing', async () => {
  const h = await harness({
    now: () => THU_845,
    latestSend: async () => {
      throw new Error('latest down');
    },
  });
  try {
    const result = await h.send({ 'x-brief-trigger': 'production' });
    assert.equal(result.status, 503);
    assert.equal(result.body.error, 'ledger_unavailable');
    assert.equal(result.body.step, 'blocked check');
    assert.equal(h.counts().batches, 0);
    const lines = h.warnings.filter((line) => line.includes('BRIEF SEND LEDGER UNAVAILABLE'));
    assert.equal(lines.length, 1);
    assert.match(lines[0], /blocked check/);
  } finally {
    h.restore();
  }
});

await test('a thrown claim sends nothing and skips the pass line and brief_runs', async () => {
  const h = await harness({
    now: () => THU_845,
    claimSend: async (row) => {
      if (row.status === 'claimed') throw new Error('claim down');
      return { ok: true, row: { ...row, id: 'x', createdAt: '', updatedAt: '', qaCodes: row.qaCodes ?? null } } as never;
    },
  });
  try {
    const result = await h.send({ 'x-brief-trigger': 'production' });
    assert.equal(result.status, 503);
    assert.equal(result.body.error, 'ledger_unavailable');
    assert.equal(h.counts().batches, 0);
    assert.equal(h.counts().writes, 0);
    assert.equal(h.warnings.some((line) => line.includes('BRIEF pass') || line.includes('BRIEF PARTIAL')), false);
  } finally {
    h.restore();
  }
});

await test('a thrown sending update sends nothing', async () => {
  const h = await harness({
    now: () => THU_845,
    updateSend: async (_id, patch) => {
      if (patch.status === 'sending') throw new Error('sending down');
    },
  });
  try {
    const result = await h.send({ 'x-brief-trigger': 'production' });
    assert.equal(result.status, 503);
    assert.equal(result.body.error, 'ledger_unavailable');
    assert.equal(h.counts().batches, 0);
  } finally {
    h.restore();
  }
});

await test('a thrown sent update still returns 200 and names the counts', async () => {
  const h = await harness({
    now: () => THU_845,
    updateSend: async (id, patch) => {
      if (patch.status === 'sent') throw new Error('sent down');
      return h.ledger.update(id, patch);
    },
  });
  try {
    const result = await h.send({ 'x-brief-trigger': 'production' });
    assert.equal(result.status, 200);
    const line = h.warnings.find((item) => item.includes('LEDGER WRITE FAILED'));
    assert.ok(line);
    assert.match(line, /sent 2, failed 0 of 2/);
    assert.ok(h.warnings.some((item) => item.includes('BRIEF DELIVERED')));
  } finally {
    h.restore();
  }
});

await test('a thrown blocked-row write still holds and posts the ledger line', async () => {
  const h = await harness({
    now: () => THU_845,
    qa: blockQa,
    claimSend: async (row) => {
      if (row.status === 'blocked') throw new Error('block write down');
      return h.ledger.claim(row);
    },
  });
  try {
    const result = await h.send({ 'x-brief-trigger': 'production' });
    assert.equal(result.status, 409);
    assert.equal(result.body.error, 'brief qa blocked');
    assert.equal(result.body.held, true);
    assert.ok(h.warnings.some((line) => line.includes('LEDGER WRITE FAILED') && line.includes('block write down')));
  } finally {
    h.restore();
  }
});

await test('a refused duplicate does not save brief_runs or post a second pass line', async () => {
  const clock = { ms: THU_845 };
  const h = await harness({ now: () => clock.ms });
  try {
    const first = await h.send({ 'x-brief-trigger': 'production' });
    assert.equal(first.status, 200);
    clock.ms = THU_847;
    const second = await h.send({ 'x-brief-trigger': 'production' });
    assert.equal(second.status, 409);
    assert.equal(second.body.error, 'already_sent');
    assert.equal(h.counts().writes, 1);
    const passLines = h.warnings.filter((line) => line.includes('BRIEF pass') || line.includes('BRIEF PARTIAL'));
    assert.equal(passLines.length, 1);
  } finally {
    h.restore();
  }
});

await test('a throw after the claim marks the row failed and a later call is already_sent', async () => {
  const clock = { ms: THU_845 };
  const h = await harness({
    now: () => clock.ms,
    publish: async () => {
      throw new Error('publish down');
    },
  });
  try {
    const first = await h.send({ 'x-brief-trigger': 'production' });
    assert.equal(first.status, 500);
    assert.equal(first.body.error, 'send_error');
    assert.equal(h.counts().batches, 0);
    assert.equal(h.ledger.rows().some((row) => row.status === 'failed'), true);
    const errors = h.warnings.filter((line) => line.includes('BRIEF SEND ERROR'));
    assert.equal(errors.length, 1);
    clock.ms = THU_900;
    const second = await h.send({ 'x-brief-trigger': 'production' });
    assert.equal(second.status, 409);
    assert.equal(second.body.error, 'already_sent');
    assert.equal(h.counts().batches, 0);
  } finally {
    h.restore();
  }
});

await test('dryRun and a manual n8n run still write no ledger row', async () => {
  const dry = await harness({ now: () => WED_2025, label: WED, generatedAt: WED_GEN });
  try {
    const result = await dry.send({}, '?dryRun=1');
    assert.equal(result.status, 200);
    assert.equal(result.body.dryRun, true);
    assert.equal(dry.ledger.rows().length, 0);
    assert.equal(dry.counts().batches, 0);
  } finally {
    dry.restore();
  }
  const manual = await harness({ now: () => THU_845 });
  try {
    const result = await manual.send({ 'x-brief-trigger': 'test' });
    assert.equal(result.status, 200);
    assert.equal(result.body.dryRun, true);
    assert.equal(result.body.reason, 'manual_test_run');
    assert.equal(manual.ledger.rows().length, 0);
    assert.equal(manual.counts().batches, 0);
  } finally {
    manual.restore();
  }
});

console.log(`\n${passed} send-guard tests passed`);
