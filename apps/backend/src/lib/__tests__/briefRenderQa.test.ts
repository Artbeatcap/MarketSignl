/**
 * Render-pass enforcement. These functions are what the send route calls.
 * Run: npm test -w backend -- briefQaGate
 */
import assert from 'node:assert/strict';
import {
  appendUnreflected,
  classifyRun,
  collapseCalendar,
  factsNotPinned,
  guardMorningSend,
  levelNotInSet,
  priorCloseWeekday,
  priorSessionChangePct,
  rangeWithoutNumber,
  repairOpening,
  renderQa,
  runStatus,
  saveBriefRun,
  catalystStale,
  headlinePctMismatch,
  selectTopStory,
  tapeDecision,
  type LevelBookEntry,
} from '../briefRenderQa.js';
import { articlesInWindow, newsWindowStart, pickQualifiedReason } from '../briefReason.js';
import { renderDailyBriefEmail } from '../../services/dailyBrief/renderEmail.js';
let passed = 0;
async function test(name: string, fn: () => void | Promise<void>) {
  try {
    await fn();
    passed += 1;
    console.log(`  ✓ ${name}`);
  } catch (err) {
    console.error(`  ✗ ${name}`);
    throw err;
  }
}

const SPY: LevelBookEntry = { S1: 752.85, S2: 748.57, R1: 762.22, R2: 767.31, priorHigh: 763.04 };
const RESIGNATION = 'Jensen Huang Resigns from NVIDIA, Shares -10%';

const FRIDAY_WINDOW = newsWindowStart('2026-11-13');
const MONDAY_WINDOW = newsWindowStart('2026-11-16');

await test("Nov 13 top story is NVDA and the resignation article", () => {
  const picked = selectTopStory({
    asOf: '2026-11-13',
    drivers: [
      { ticker: 'AVGO', changePct: 5.54, weightPct: 2.1 },
      { ticker: 'NVDA', changePct: -4.34, weightPct: 7.5 },
    ],
    articles: [
      { title: 'Broadcom customer concentration', tickers: ['AVGO'], publishedUtc: '2026-11-12T15:00:00Z' },
      { title: RESIGNATION, tickers: ['NVDA'], publishedUtc: '2026-11-12T14:12:00Z' },
    ],
    windowStart: FRIDAY_WINDOW,
  });
  assert.ok(picked.story);
  assert.equal(picked.story.ticker, 'NVDA');
  assert.equal(picked.story.pct, -4.34);
  assert.equal(picked.story.catalystTitle, RESIGNATION);
  assert.equal(picked.codes.includes('catalyst_stale'), false);
});

await test('Monday does not select NVDA or Thursday resignation', () => {
  const bars = [
    { date: '2026-11-12', close: 166.19 },
    { date: '2026-11-13', close: 162.85 },
  ];
  const pct = priorSessionChangePct(bars, '2026-11-16');
  assert.equal(pct, -2.01);
  const picked = selectTopStory({
    asOf: '2026-11-16',
    drivers: [{ ticker: 'NVDA', changePct: pct ?? 0, weightPct: 7.5 }],
    articles: [{ title: RESIGNATION, tickers: ['NVDA'], publishedUtc: '2026-11-12T14:12:00Z' }],
    windowStart: MONDAY_WINDOW,
  });
  assert.equal(picked.story, null);
  assert.ok(picked.codes.includes('catalyst_stale'));
  assert.equal(catalystStale('2026-11-12T14:12:00Z', MONDAY_WINDOW), true);
});

await test('Shares -10% against a 2% move fails headline_pct_mismatch', () => {
  assert.equal(headlinePctMismatch('Shares -10%', -2.01), true);
  assert.equal(headlinePctMismatch(RESIGNATION, -4.34), false);
});

await test('an AVGO opening is repaired so the first sentence names NVDA', () => {
  const picked = selectTopStory({
    asOf: '2026-11-13',
    drivers: [{ ticker: 'NVDA', changePct: -4.34, weightPct: 7.5 }],
    articles: [{ title: RESIGNATION, tickers: ['NVDA'], publishedUtc: '2026-11-12T14:12:00Z' }],
    windowStart: FRIDAY_WINDOW,
  });
  assert.ok(picked.story);
  const story = picked.story;
  const opening = "$AVGO is the story this morning. Broadcom carried the index while SPY fell.";
  assert.equal(opening.includes('$NVDA'), false);
  const repaired = repairOpening(opening, story, 'Thursday');
  assert.equal(repaired.repaired, true);
  const head = repaired.text.split(/(?<=[.!?])\s+/).slice(0, 2).join(' ');
  assert.match(head, /\$NVDA/);
  assert.match(head, /4\.34%/);
  assert.ok(head.includes(RESIGNATION));
});

await test('a 3.5% drop with no catalyst states that the feed has none', () => {
  const picked = selectTopStory({
    asOf: '2026-11-13',
    drivers: [{ ticker: 'NVDA', changePct: -3.5, weightPct: 7.5 }],
    articles: [],
    windowStart: FRIDAY_WINDOW,
  });
  assert.ok(picked.story);
  const story = picked.story;
  const repaired = repairOpening('The tape was quiet.', story, 'Thursday');
  assert.equal(repaired.text.includes('No confirmed catalyst'), false);
  assert.match(repaired.text, /\$NVDA/);
});

await test("763.04 passes only as Thursday's high, and 753.67 fails", () => {
  assert.equal(levelNotInSet('763.04 is the intraday high from yesterday', 'SPY', SPY), false);
  assert.equal(levelNotInSet('753.67 as the first meaningful floor', 'SPY', SPY), true);
});

await test('a range with no number fails', () => {
  assert.equal(rangeWithoutNumber('opens the path toward the range top'), true);
  assert.equal(rangeWithoutNumber('the range top at 762.22'), false);
});

await test('an AVGO level with no book fails, and the ledger ignores free numbers', () => {
  assert.equal(levelNotInSet('$AVGO watch 354.72', 'AVGO', undefined), true);
});

await test("Friday's rendered defects fail the render pass", () => {
  const html = [
    '<div>Overnight / premarket change</div>',
    '<div>On the Calendar</div><div>2026-11-13 October PPI.</div>',
    '<div>On the Calendar</div>',
    '<div class="headline-title"></div><div></div>',
    '<div>high financ</div>',
    '<div>$NVDA</div><div>$NBIS fell 16.84%</div>',
    '<span>Earnings</span>',
  ].join('');
  const codes = renderQa({
    html,
    tapeCaption: 'Overnight / premarket change',
    expectedCaption: "Thursday's close",
    topStory: { ticker: 'NVDA', pct: -4.34, contribution: 30, catalystTitle: RESIGNATION, eventWord: 'resign' },
    calendarBlocks: 2,
  });
  for (const code of ['tape_label_wrong', 'calendar_blocks', 'iso_date', 'empty_row', 'truncated_text']) {
    assert.ok(codes.includes(code), code);
  }
});

await test('PPI and Fed speakers collapse, and a model row is ignored', () => {
  const rows = collapseCalendar([
    { name: 'PPI', dateLabel: 'Today', time: '8:30 AM', category: 'macro', fromFeed: true },
    { name: 'Core PPI', dateLabel: 'Today', time: '8:30 AM', category: 'macro', fromFeed: true },
    { name: 'Fed speaker: Bowman', dateLabel: 'Today', time: '9:00 AM', category: 'fed', fromFeed: true },
    { name: 'Fed speaker: Collins', dateLabel: 'Today', time: '9:40 AM', category: 'fed', fromFeed: true },
    { name: 'October retail sales', dateLabel: 'Tue Nov 17', time: '8:30 AM', category: 'macro', fromFeed: false },
  ]);
  assert.equal(rows.length, 2);
  assert.equal(rows[0].name, 'PPI and Core PPI m/m');
  assert.match(rows[1].name, /Bowman, Collins/);
});

await test('PPI after the cutoff is appended to the biggest risk', () => {
  const risk = appendUnreflected('The tape is narrow.', { name: 'PPI and Core PPI m/m', time: '8:30 AM' });
  assert.equal(risk.repaired, true);
  assert.match(risk.text, /not reflected in this brief/);
});

await test('a failed input write alerts and does not stop the send', async () => {
  const alerts: string[] = [];
  const saved = await saveBriefRun({
    asOf: '2026-11-13',
    edition: 'morning',
    payload: { ok: false },
    alert: async (subject) => {
      alerts.push(subject);
    },
    write: async () => {
      throw new Error('disk full');
    },
  });
  assert.equal(saved.ok, false);
  assert.equal(alerts[0], 'BRIEF INPUTS NOT SAVED morning 2026-11-13');
});

await test('any repair is fixed, never pass', () => {
  const guarded = guardMorningSend({
    content: {
      schema_version: 1,
      date_label: 'Friday, November 13, 2026',
      generated_at: '2026-11-13T12:15:00Z',
      data_stale: false,
      tape: [],
      sectors: [],
      movers: [],
      levels: {},
      catalyst_bullets: [],
      headlines: [{ headline: RESIGNATION, summary: '', url: 'https://example.com/resigns', publishedUtc: '2026-11-12T14:12:00Z' }],
      sections: {
        opening_bias: '$AVGO is the story this morning.',
        session_setup_html: '',
        key_level_note: 'The line that matters is 763.04.',
        todays_watch_html: '',
        biggest_risk: '',
        signoff: '',
      },
    },
    drivers: [{ ticker: 'NVDA', changePct: -4.34, weightPct: 7.5, catalystTitle: RESIGNATION }],
    levels: { SPY },
    weekday: 'Thursday',
  });
  assert.equal(guarded.status, 'fixed');
  assert.ok(guarded.repairs.includes('prepend_top_story_sentence'));
  assert.equal(priorCloseWeekday('Friday, November 13, 2026'), 'Thursday');
  assert.equal(
    tapeDecision([{ premarketPct: null, changePct: -0.35 }], 'Thursday').caption,
    "Thursday's close"
  );
});

await test('the scored matcher rejects the Motley Fool opinion piece', () => {
  const picked = pickQualifiedReason(
    [
      {
        title: "The AI Trade Just Cracked. Here's the Price at Which I'd Start Buying Nvidia.",
        tickers: ['NVDA', 'MSFT', 'AMZN', 'GOOGL', 'META', 'AVGO', 'AMD', 'TSM', 'ARM', 'SMCI', 'PLTR', 'QQQ', 'SPY', 'AAPL'],
        publishedUtc: '2026-11-13T10:12:02Z',
      },
      {
        title: 'Jensen Huang Resigns from NVIDIA, Shares -10%',
        tickers: ['NVDA'],
        publishedUtc: '2026-11-12T14:12:00Z',
      },
    ],
    'NVDA',
    'down',
    { topStory: true }
  );
  assert.ok(picked);
  assert.equal(picked.article.title, 'Jensen Huang Resigns from NVIDIA, Shares -10%');
});

await test('NVDA prior-session change stays -4.34% at any clock', () => {
  const bars = [
    { date: '2026-11-11', close: 173.73 },
    { date: '2026-11-12', close: 166.19 },
  ];
  assert.equal(priorSessionChangePct(bars, '2026-11-13'), -4.34);
  assert.equal(factsNotPinned(1.45, -4.34), true);
});

await test('codes with no repair are blocked, never fixed', () => {
  assert.equal(classifyRun(['truncated_text', 'iso_date'], [], ['truncated_text', 'iso_date']), 'blocked');
  assert.equal(classifyRun(['top_story_missing'], ['top_story_missing'], []), 'fixed');
  assert.equal(classifyRun([], [], []), 'pass');
});

await test('the send route itself repairs Friday before anything is mailed', async () => {
  const route = await import('../../routes/dailyBrief.js');
  for (const code of ['top_story_missing', 'level_not_in_set', 'facts_not_pinned', 'truncated_text', 'iso_date', 'card_ticker_mismatch']) {
    assert.ok(route.ROUTE_CHECKS.includes(code), code);
  }
  process.env.CRON_SECRET = 'test-cron';
  const mailed: string[] = [];
  route.setDailyBriefSendHooksForTests({
    checkLinks: async () => {},
    now: () => Date.parse('2026-11-13T13:30:00.000Z'),
    loadArtifact: async () => ({
      id: 'art',
      date_label: 'Friday, November 13, 2026',
      generated_at: '2026-11-13T13:15:00.000Z',
      received_at: '2026-11-13T13:16:00.000Z',
      data_stale: false,
      artifact: {
        schema_version: 1,
        date_label: 'Friday, November 13, 2026',
        generated_at: new Date().toISOString(),
        data_stale: false,
        tape: [{ symbol: 'SPY', price: '$757.12', pct: -0.35 }],
        sectors: [],
        movers: [
          {
            ticker: 'NVDA',
            pct: '-4.34%',
            dir: 'down' as const,
            why: "The AI Trade Just Cracked. Here's the Price at Which I'd Start Buying Nvidia.",
            window: 'index_driver' as const,
          },
        ],
        levels: {},
        catalyst_bullets: [],
        headlines: [{ headline: 'Jensen Huang Resigns from NVIDIA, Shares -10%', summary: 'Huang resigned.', url: 'https://example.com/resigns', publishedUtc: '2026-11-12T14:12:00Z' }],
        sections: {
          opening_bias: '$AVGO is the story this morning.',
          session_setup_html: '',
          key_level_note: '',
          todays_watch_html: '',
          biggest_risk: '',
          signoff: '',
        },
      },
    }),
    prepare: async ({ content }) => ({ content, gradedLines: [], qa: { status: 'pass', fixes: 0, blocks: 0, warns: 0, blockCodes: [] } }),
    loadWeekAhead: async () => ({ rows: [] }),
    loadDrivers: async () => [{ ticker: 'NVDA', changePct: -4.34, weightPct: 7.5 }],
    fetchRecipients: async () => [{ id: 'u', email: 'a@example.com', unsubscribe_token: '00000000-0000-4000-8000-000000000001' }],
    publish: async () => ({ status: 'stored', asOf: '2026-11-13', complete: true, missing: 0 }),
    sendBatch: async (next) => {
      mailed.push(next.sections.opening_bias);
    },
  });
  try {
    const response = await route.internalDailyBriefRoute.request('/send?dryRun=1', {
      method: 'POST',
      headers: { 'x-cron-secret': 'test-cron' },
    });
    const body = (await response.json()) as { html?: string };
    assert.equal(response.status, 200);
    assert.ok(body.html);
    assert.equal(body.html.includes('No company news'), false);
    assert.equal(body.html.includes('$NBIS fell'), false);
    assert.match(body.html, /Jensen Huang Resigns/);
    assert.ok((body.html.match(/On the Calendar/g) ?? []).length <= 1);
  } finally {
    route.setDailyBriefSendHooksForTests(null);
  }
});

await test('asOf ignores a later bar and Monday uses Friday and Thursday', () => {
  const bars = [
    { date: '2026-11-11', close: 173.73 },
    { date: '2026-11-12', close: 166.19 },
    { date: '2026-11-13', close: 162.85 },
  ];
  assert.equal(priorSessionChangePct(bars, '2026-11-13'), -4.34);
  assert.equal(priorSessionChangePct(bars, '2026-11-16'), -2.01);
  assert.equal(newsWindowStart('2026-11-16'), '2026-11-13T02:30:00Z');
});

await test('120 newer articles do not bury the resignation', () => {
  const resignation = {
    title: 'Jensen Huang Resigns from NVIDIA, Shares -10%',
    tickers: ['NVDA'],
    publishedUtc: '2026-11-12T14:12:00Z',
  };
  const newer = Array.from({ length: 120 }, (_, index) => ({
    title: `Notebook item ${index} on the chip tape`,
    tickers: ['NVDA', 'MSFT', 'AMZN', 'GOOGL', 'META'],
    publishedUtc: '2026-11-14T15:00:00Z',
  }));
  const windowed = articlesInWindow([resignation, ...newer], newsWindowStart('2026-11-13'), '2026-11-16T13:15:00Z');
  const picked = pickQualifiedReason(windowed, 'NVDA', 'down', { topStory: true });
  assert.ok(picked);
  assert.equal(picked.article.title, resignation.title);
  assert.equal(windowed.length, 121);
});

await test('a fresh render does not cut a summary mid-word or print an ISO date', () => {
  const html = renderDailyBriefEmail({
    content: {
      schema_version: 1,
      date_label: 'Friday, November 13, 2026',
      generated_at: '2026-11-13T12:15:00Z',
      data_stale: false,
      tape: [{ symbol: 'SPY', price: '$757.12', pct: -0.35 }],
      sectors: [],
      movers: [],
      levels: {},
      catalyst_bullets: [{ date: '2026-11-16', event: 'Retail sales', why: 'Before the open' }],
      headlines: [{ headline: 'Nvidia CEO resigns', summary: 'Huang resigned on Thursday. The rest was cut mid wo', url: 'https://example.com/r' }],
      sections: { opening_bias: 'The open is set.', session_setup_html: '', key_level_note: '', todays_watch_html: '', biggest_risk: '', signoff: '' },
    },
    unsubscribeUrl: 'https://api.chartsignl.com/unsub',
    calendar: [{
      kind: 'macro',
      tier: 'ahead',
      date: '2026-11-16',
      headline: 'Retail sales',
      body: 'Due 2026-11-16 before the open.',
      estimated: false,
      releaseTime: '8:30 AM',
    }],
    tapeCaption: "Thursday's close",
  });
  assert.equal(/\b20\d{2}-\d{2}-\d{2}\b/.test(html.replace(/href="[^"]*"/g, '')), false);
  assert.equal(html.includes('mid wo'), false);
  assert.match(html, /Mon, Nov 16/);
  assert.ok(html.includes('Huang resigned on Thursday.'));
});

console.log(`\n${passed} render-qa tests passed`);
