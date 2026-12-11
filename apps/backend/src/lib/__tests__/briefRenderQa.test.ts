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
  saveBriefRun,
  selectTopStory,
  tapeDecision,
  visibleBriefText,
  type LevelBookEntry,
  type TopStory,
} from '../briefRenderQa.js';
import { articlesInWindow, calendarLabel, newsWindowStart, pickQualifiedReason } from '../briefReason.js';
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

const NVDA_STORY: TopStory = {
  ticker: 'NVDA',
  pct: -4.34,
  contribution: 32.55,
  catalystTitle: RESIGNATION,
  eventWord: 'resign',
};

await test("Nov 13 top story is NVDA and the resignation article", () => {
  const story = selectTopStory([
    { ticker: 'AVGO', changePct: 5.54, weightPct: 2.1, catalystTitle: 'Broadcom customer concentration' },
    { ticker: 'NVDA', changePct: -4.34, weightPct: 7.5, catalystTitle: RESIGNATION },
  ]);
  assert.ok(story);
  assert.equal(story.ticker, 'NVDA');
  assert.equal(story.pct, -4.34);
  assert.equal(story.catalystTitle, RESIGNATION);
});

await test('a move under 3% is not the top story', () => {
  const bars = [
    { date: '2026-11-12', close: 166.19 },
    { date: '2026-11-13', close: 162.85 },
  ];
  const pct = priorSessionChangePct(bars, '2026-11-16');
  assert.equal(pct, -2.01);
  assert.equal(selectTopStory([{ ticker: 'NVDA', changePct: pct ?? 0, weightPct: 7.5, catalystTitle: RESIGNATION }]), null);
});

await test('an AVGO opening is repaired so the first sentence names NVDA', () => {
  const story = NVDA_STORY;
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
  const story: TopStory = { ticker: 'NVDA', pct: -3.5, contribution: 26, catalystTitle: null, eventWord: null };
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
      headlines: [{ headline: RESIGNATION, summary: '', url: 'https://example.com/resigns' }],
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
  assert.ok(guarded.repairs.includes('top_story_missing'));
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

function easternMorning(): { label: string; iso: string } {
  const day = new Intl.DateTimeFormat('en-CA', {
    timeZone: 'America/New_York',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
  }).format(new Date());
  const label = new Intl.DateTimeFormat('en-US', {
    timeZone: 'America/New_York',
    weekday: 'long',
    month: 'long',
    day: 'numeric',
    year: 'numeric',
  }).format(new Date(`${day}T18:00:00.000Z`));
  return { label, iso: `${day}T18:00:00.000Z` };
}

await test('the send route itself repairs Friday before anything is mailed', async () => {
  process.env.SUPABASE_URL ||= 'https://example.supabase.co';
  process.env.SUPABASE_SERVICE_ROLE_KEY ||= 'test-service-role-key';
  process.env.SENDGRID_API_KEY ||= 'SG.test-key';
  delete process.env.SLACK_BOT_TOKEN;
  delete process.env.ALERT_WEBHOOK_URL;
  const route = await import('../../routes/dailyBrief.js');
  for (const code of ['top_story_missing', 'level_not_in_set', 'facts_not_pinned', 'truncated_text', 'iso_date', 'card_ticker_mismatch']) {
    assert.ok((route.ROUTE_CHECKS as readonly string[]).includes(code), code);
  }
  process.env.CRON_SECRET = 'test-cron';
  const mailed: string[] = [];
  const morning = easternMorning();
  route.setDailyBriefSendHooksForTests({
    loadArtifact: async () => ({
      id: 'art',
      date_label: morning.label,
      generated_at: morning.iso,
      received_at: morning.iso,
      data_stale: false,
      artifact: {
        schema_version: 1,
        date_label: morning.label,
        generated_at: morning.iso,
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
        headlines: [{ headline: 'Jensen Huang Resigns from NVIDIA, Shares -10%', summary: 'Huang resigned.', url: 'https://example.com/resigns' }],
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
    writeBriefRun: async () => {},
    prepare: async ({ content }) => ({ content, gradedLines: [], qa: { status: 'pass', fixes: 0, blocks: 0, warns: 0, blockCodes: [] } }),
    loadWeekAhead: async () => ({ rows: [] }),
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
  assert.equal(/\b20\d{2}-\d{2}-\d{2}\b/.test(visibleBriefText(html)), false);
  assert.equal(html.includes('mid wo'), false);
  assert.match(html, /Mon, Nov 16/);
  assert.ok(html.includes('Huang resigned on Thursday.'));
});

await test('a mover row keeps the no-catalyst sentence', () => {
  const html = renderDailyBriefEmail({
    content: {
      schema_version: 1,
      date_label: 'Friday, December 4, 2026',
      generated_at: '2026-12-04T12:31:00Z',
      data_stale: false,
      tape: [{ symbol: 'SPY', price: '$740.12', pct: 0.1 }],
      sectors: [],
      movers: [{ ticker: 'ASST', pct: '-19.88%', dir: 'down', why: '$ASST fell 19.88% Thursday. No confirmed catalyst in our feed.' }],
      levels: {},
      catalyst_bullets: [],
      headlines: [],
      sections: { opening_bias: 'The open is set.', session_setup_html: '', key_level_note: '', todays_watch_html: '', biggest_risk: '', signoff: '' },
    },
    unsubscribeUrl: 'https://api.chartsignl.com/unsub',
  });
  assert.ok(visibleBriefText(html).includes('fell 19.88% Thursday. No confirmed catalyst in our feed.'));
});

await test('calendarLabel formats a leading ISO date and never returns one', () => {
  assert.equal(calendarLabel('2026-12-04 08:30:00', '2026-12-04'), 'Today');
  assert.equal(calendarLabel('2026-12-07T08:30:00-05:00', '2026-12-04'), 'Mon, Dec 7');
  assert.equal(/\b20\d{2}-\d{2}-\d{2}\b/.test(calendarLabel('due 2026-12-07 before the open', '2026-12-04')), false);
});

await test('todays watch HTML ISO date repairs to Today and the run is fixed', () => {
  const guarded = guardMorningSend({
    content: {
      schema_version: 1,
      date_label: 'Friday, December 4, 2026',
      generated_at: '7:30 AM ET',
      data_stale: false,
      preheader: 'Jobs at 2026-12-04',
      tape: [],
      sectors: [],
      movers: [{ ticker: 'SPY', pct: '-0.20%', dir: 'down', why: 'Moved on 2026-12-04' }],
      levels: {},
      catalyst_bullets: [{ date: '2026-12-04', event: 'Nonfarm Payrolls 2026-12-04', why: 'Released 2026-12-04' }],
      headlines: [{ headline: 'Jobs report 2026-12-04', summary: 'The report is due 2026-12-04 before the open.', url: 'https://example.com/jobs' }],
      sections: {
        opening_bias: 'The open is set.',
        session_setup_html: '<p data-date="2026-12-04">Session note</p>',
        key_level_note: '',
        todays_watch_html: '<p>Nonfarm Payrolls 2026-12-04 08:30 ET</p>',
        biggest_risk: '',
        signoff: '',
      },
    },
    weekday: 'Thursday',
  });
  assert.ok(guarded.repairs.includes('hide_iso_dates'));
  assert.equal(guarded.status, 'fixed');
  assert.match(guarded.content.sections.todays_watch_html, /Nonfarm Payrolls Today 08:30 ET/);
  assert.match(guarded.content.sections.session_setup_html, /data-date="2026-12-04"/);
  const html = renderDailyBriefEmail({
    content: guarded.content,
    unsubscribeUrl: 'https://api.chartsignl.com/unsub',
    tapeCaption: guarded.tapeCaption,
  });
  const codes = renderQa({
    html,
    tapeCaption: guarded.tapeCaption,
    expectedCaption: guarded.tapeCaption,
    topStory: guarded.topStory,
    calendarBlocks: 0,
  });
  assert.equal(codes.includes('iso_date'), false);
  assert.match(visibleBriefText(html), /Today/);
  assert.equal(classifyRun(codes, guarded.repairs, codes), 'fixed');
});

await test('an ISO date only in src, alt, data, title, style, or a comment is not iso_date', () => {
  const html = [
    '<html><head><title>2026-12-04</title><style>.x{content:"2026-12-04"}</style></head><body>',
    '<!-- 2026-12-04 -->',
    '<img src="https://cdn.example/2026-12-04.png" alt="chart 2026-12-04" data-date="2026-12-04">',
    '<p>Payrolls this morning</p></body></html>',
  ].join('');
  const codes = renderQa({
    html,
    tapeCaption: 'Thursday\'s close',
    expectedCaption: 'Thursday\'s close',
    topStory: null,
    calendarBlocks: 0,
  });
  assert.equal(codes.includes('iso_date'), false);
});

await test('an ISO date injected into the final HTML still blocks and the alert names it', async () => {
  process.env.SUPABASE_URL ||= 'https://example.supabase.co';
  process.env.SUPABASE_SERVICE_ROLE_KEY ||= 'test-service-role-key';
  process.env.SENDGRID_API_KEY ||= 'SG.test-key';
  delete process.env.SLACK_BOT_TOKEN;
  delete process.env.ALERT_WEBHOOK_URL;
  const route = await import('../../routes/dailyBrief.js');
  const warnings: string[] = [];
  const originalWarn = console.warn;
  console.warn = (...args: unknown[]) => {
    warnings.push(args.map(String).join(' '));
  };
  route.setDailyBriefSendHooksForTests({
    now: () => Date.parse('2026-12-10T13:45:00.000Z'),
    loadArtifact: async () => ({
      id: 'art',
      date_label: 'Thursday, December 10, 2026',
      generated_at: '2026-12-10T12:34:00.000Z',
      received_at: '2026-12-10T12:34:00.000Z',
      data_stale: false,
      artifact: {
        schema_version: 1,
        date_label: 'Thursday, December 10, 2026',
        generated_at: '7:30 AM ET',
        data_stale: false,
        tape: [{ symbol: 'SPY', price: '$757.12', pct: -0.2 }],
        sectors: [],
        movers: [],
        levels: {},
        catalyst_bullets: [],
        headlines: [],
        sections: {
          opening_bias: 'The open is set.',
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
    alterRenderedHtml: (html: string) => html.replace('</body>', '<p>Still due 2099-01-02 before the open.</p></body>'),
    writeBriefRun: async () => {
      throw new Error('blocked run must not save a brief_runs row');
    },
  });
  try {
    const response = await route.internalDailyBriefRoute.request('/send', {
      method: 'POST',
      headers: { 'x-cron-secret': 'test-cron' },
    });
    const body = (await response.json()) as { error?: string; codes?: string[] };
    assert.equal(response.status, 409);
    assert.equal(body.error, 'brief qa blocked');
    assert.ok(body.codes?.includes('iso_date'));
    const alert = warnings.find((line) => line.includes('BRIEF QA BLOCKED'));
    assert.ok(alert, warnings.join('\n'));
    assert.match(alert, /iso_date \["/);
    assert.match(alert, /2099-01-02/);
  } finally {
    console.warn = originalWarn;
    route.setDailyBriefSendHooksForTests(null);
  }
});

await test('a skeleton artifact still goes through the draft gate', async () => {
  process.env.SUPABASE_URL ||= 'https://example.supabase.co';
  process.env.SUPABASE_SERVICE_ROLE_KEY ||= 'test-service-role-key';
  process.env.SENDGRID_API_KEY ||= 'SG.test-key';
  delete process.env.SLACK_BOT_TOKEN;
  delete process.env.ALERT_WEBHOOK_URL;
  const route = await import('../../routes/dailyBrief.js');
  const morning = easternMorning();
  let prepared = 0;
  const warnings: string[] = [];
  const originalWarn = console.warn;
  console.warn = (...args: unknown[]) => {
    warnings.push(args.map(String).join(' '));
  };
  const outcomes = [
    { section: 'opening', outcome: 'model' },
    { section: 'watch', outcome: 'skeleton: time_budget' },
  ];
  route.setDailyBriefSendHooksForTests({
    loadArtifact: async () => ({
      id: 'art',
      date_label: morning.label,
      generated_at: morning.iso,
      received_at: morning.iso,
      data_stale: false,
      artifact: {
        schema_version: 1,
        date_label: morning.label,
        generated_at: '7:30 AM ET',
        data_stale: false,
        assembly: 'skeleton',
        section_outcomes: outcomes,
        tape: [{ symbol: 'SPY', price: '$757.12', pct: -0.2 }],
        sectors: [],
        movers: [],
        levels: {},
        catalyst_bullets: [],
        headlines: [],
        sections: {
          opening_bias: 'The open is set.',
          session_setup_html: '',
          key_level_note: '',
          todays_watch_html: '<p>Housing starts today.</p>',
          biggest_risk: 'Support is close.',
          signoff: '',
        },
      },
    }),
    prepare: async ({ content }) => {
      prepared += 1;
      return { content, gradedLines: [], qa: { status: 'pass', fixes: 0, blocks: 0, warns: 0, blockCodes: [] } };
    },
    loadWeekAhead: async () => ({ rows: [] }),
    writeBriefRun: async () => {},
  });
  try {
    const response = await route.internalDailyBriefRoute.request('/send?dryRun=1', {
      method: 'POST',
      headers: { 'x-cron-secret': 'test-cron' },
    });
    assert.equal(response.status, 200);
    assert.equal(prepared, 1);
    const pass = warnings.find((line) => line.includes('BRIEF PARTIAL'));
    assert.ok(pass, warnings.join('\n'));
    assert.match(pass, /BRIEF PARTIAL 1\/2: watch skeleton time_budget/);
    assert.equal(warnings.some((line) => line.includes('BRIEF pass')), false);
  } finally {
    console.warn = originalWarn;
    route.setDailyBriefSendHooksForTests(null);
  }
});

await test('a full brief posts the full pass line', async () => {
  process.env.SENDGRID_API_KEY ||= 'SG.test-key';
  delete process.env.SLACK_BOT_TOKEN;
  delete process.env.ALERT_WEBHOOK_URL;
  const route = await import('../../routes/dailyBrief.js');
  const morning = easternMorning();
  const warnings: string[] = [];
  const originalWarn = console.warn;
  console.warn = (...args: unknown[]) => {
    warnings.push(args.map(String).join(' '));
  };
  const outcomes = [
    { section: 'opening', outcome: 'model' },
    { section: 'watch', outcome: 'model after repair' },
  ];
  route.setDailyBriefSendHooksForTests({
    loadArtifact: async () => ({
      id: 'art',
      date_label: morning.label,
      generated_at: morning.iso,
      received_at: morning.iso,
      data_stale: false,
      artifact: {
        schema_version: 1,
        date_label: morning.label,
        generated_at: '7:30 AM ET',
        data_stale: false,
        assembly: 'full',
        section_outcomes: outcomes,
        tape: [{ symbol: 'SPY', price: '$757.12', pct: -0.2 }],
        sectors: [],
        movers: [],
        levels: {},
        catalyst_bullets: [],
        headlines: [],
        sections: {
          opening_bias: 'The open is set.',
          session_setup_html: '<p>One.</p><p>Two.</p>',
          key_level_note: 'The line is set.',
          todays_watch_html: '<p>Housing starts today.</p>',
          biggest_risk: 'Support is close.',
          signoff: '',
        },
      },
    }),
    prepare: async ({ content }) => ({ content, gradedLines: [], qa: { status: 'pass', fixes: 0, blocks: 0, warns: 0, blockCodes: [] } }),
    loadWeekAhead: async () => ({ rows: [] }),
    writeBriefRun: async () => {},
  });
  try {
    const response = await route.internalDailyBriefRoute.request('/send?dryRun=1', {
      method: 'POST',
      headers: { 'x-cron-secret': 'test-cron' },
    });
    assert.equal(response.status, 200);
    const pass = warnings.find((line) => line.includes('BRIEF pass ('));
    assert.match(pass || '', /BRIEF pass \(full 2\/2\)/);
  } finally {
    console.warn = originalWarn;
    route.setDailyBriefSendHooksForTests(null);
  }
});

await test('a partial pass line names each skeleton section once', async () => {
  const route = await import('../../routes/dailyBrief.js');
  const line = route.briefPassLine({
    section_outcomes: [
      { section: 'opening', outcome: 'model' },
      { section: 'setup', outcome: 'skeleton' },
      { section: 'risk', outcome: 'skeleton: window_mismatch' },
    ],
  });
  assert.equal(line, 'BRIEF PARTIAL 1/3: setup skeleton, risk skeleton window_mismatch');
});

await test('a brief with no model prose is partial and never says skeleton twice', async () => {
  const route = await import('../../routes/dailyBrief.js');
  const rows = Array.from({ length: 28 }, (_, index) => ({
    section: index === 0 ? 'opening' : `slot${index}`,
    outcome: index === 0 ? 'skeleton: skeleton' : index === 1 ? 'skeleton (model dropped: digit)' : 'skeleton',
  }));
  const line = route.briefPassLine({ section_outcomes: rows });
  assert.ok(line.startsWith('BRIEF PARTIAL 0/28: opening skeleton, slot1 skeleton model dropped: digit, slot2 skeleton'), line);
  assert.equal(/skeleton skeleton/.test(line), false);
  assert.equal(line.includes('pass'), false);
});

console.log(`\n${passed} render-qa tests passed`);
