/**
 * reason_contradicts_move and the lead-story check at the send route.
 * Run: npx tsx src/lib/__tests__/briefMoveWords.test.ts
 */
import assert from 'node:assert/strict';
import { findMoveIssues, openingHasLead, placeLead, repairMoveWords, type LeadStory } from '../briefMoveWords.js';
import { guardMorningSend } from '../briefRenderQa.js';
import { renderDailyBriefEmail } from '../../services/dailyBrief/renderEmail.js';
import type { DailyContent } from '../../services/dailyBrief/types.js';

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

const LEAD: LeadStory = {
  sentence:
    'Lead story Thursday: One Government Warning Sent Cybersecurity Stocks Surging and Bitcoin Plunging More Than 10%; $IBIT fell 12.01% and $IONQ rose 20.32%.',
  headline: 'One Government Warning Sent Cybersecurity Stocks Surging and Bitcoin Plunging More Than 10%',
  article_title: 'One Government Warning Sent Cybersecurity Stocks Surging and Bitcoin Plunging More Than 10%',
  url: 'https://example.com/warning',
  named: ['IBIT', 'IONQ'],
  moves: { IBIT: -12.01, IONQ: 20.32 },
  group: ['IBIT', 'IONQ'],
  core: ['bitcoin', 'quantum computing', 'encryption'],
};

function content(overrides: Partial<DailyContent> = {}): DailyContent {
  return {
    schema_version: 1,
    date_label: 'Friday, December 4, 2026',
    generated_at: '2026-12-04T12:30:00Z',
    data_stale: false,
    preheader: '$SPY rose −1.50% Thursday.',
    tape: [],
    sectors: [],
    movers: [],
    levels: {},
    catalyst_bullets: [],
    headlines: [],
    sections: {
      opening_bias: '$SPY rose −1.50% Thursday, $QQQ rose 0.10%.',
      session_setup_html: '<p>Breadth was mixed.</p>',
      key_level_note: '',
      todays_watch_html: '',
      biggest_risk: '',
      signoff: '',
    },
    ...overrides,
  };
}

await test('"rose" beside -1.50% is blocked, then repaired to "fell"', () => {
  const moves = { SPY: -1.5 };
  assert.equal(findMoveIssues('$SPY rose 1.50% Friday.', moves)[0]?.code, 'reason_contradicts_move');
  const fixed = repairMoveWords('$SPY rose −1.50% Friday.', moves);
  assert.equal(fixed.text, '$SPY fell 1.50% Friday.');
  assert.equal(fixed.verbs, 1);
  assert.deepEqual(findMoveIssues(fixed.text, moves), []);
});

await test('a percent that is off the bars is pinned back', () => {
  const fixed = repairMoveWords('$SPY fell 1.50% Thursday.', { SPY: 0.04 });
  assert.equal(fixed.text, '$SPY rose 0.04% Thursday.');
  assert.equal(fixed.pins, 1);
});

await test('premarket sentences are a different window and stay as written', () => {
  const text = '$NVDA rose 2.00% premarket.';
  assert.equal(repairMoveWords(text, { NVDA: -4.34 }).text, text);
});

await test('each pair takes the nearest cashtag before it', () => {
  const fixed = repairMoveWords('$IBIT rose 12.01% and $IONQ fell 20.32%.', { IBIT: -12.01, IONQ: 20.32 });
  assert.equal(fixed.text, '$IBIT fell 12.01% and $IONQ rose 20.32%.');
});

await test('the guard repairs the preheader, the Opening and a card from pinned moves', () => {
  const guarded = guardMorningSend({
    content: content({
      movers: [{ ticker: 'MDB', pct: '-4.01%', dir: 'down', why: 'Rose 4.01% Thursday after earnings.' }],
    }),
    weekday: 'Thursday',
    moves: { SPY: 0.04, QQQ: 0.1, MDB: -4.01 },
  });
  assert.equal(guarded.content.preheader, '$SPY rose 0.04% Thursday.');
  assert.ok(guarded.content.sections.opening_bias.startsWith('$SPY rose 0.04% Thursday'));
  assert.equal(guarded.content.movers[0].why, 'Fell 4.01% Thursday after earnings.');
  assert.ok(guarded.repairs.includes('reason_contradicts_move'));
  assert.deepEqual(guarded.blockCodes, []);
});

await test('a missing lead story is placed second, after the index sentence, and leads the Headlines', () => {
  const guarded = guardMorningSend({
    content: content({
      brief_sources: { lead_story: LEAD },
      headlines: [{ headline: 'Warren Buffett Says This', summary: '', url: 'https://example.com/b' }],
    }),
    weekday: 'Thursday',
    moves: { SPY: 0.04, QQQ: 0.1 },
  });
  const opening = guarded.content.sections.opening_bias;
  assert.ok(opening.startsWith('$SPY rose 0.04% Thursday, $QQQ rose 0.10%. Lead story Thursday:'), opening);
  assert.ok(openingHasLead(opening, LEAD));
  assert.equal(guarded.content.headlines[0].headline, LEAD.article_title);
  assert.ok(guarded.repairs.includes('lead_story_missing'));
  assert.deepEqual(guarded.blockCodes, []);
});

await test('placeLead keeps the index sentence first', () => {
  const text = placeLead('$SPY rose 0.04% Thursday. Tech led. $IBIT fell 12.01%.', LEAD);
  assert.ok(text.startsWith(`$SPY rose 0.04% Thursday. ${LEAD.sentence}`));
  assert.ok(text.endsWith('Tech led.'));
});

await test('Dec 7: a model Opening that leads with the story gets the builder head back in order', () => {
  const index = '$SPY fell 1.50% Friday, $QQQ fell 2.64% Friday and $IWM fell 0.33% Friday.';
  const lead: LeadStory = {
    ...LEAD,
    sentence: 'Lead story Friday: Why Nvidia, Oracle, AMD All Getting Clobbered Today; $ORCL fell 9.44% and $CRWV fell 12.23%.',
    headline: 'Why Nvidia, Oracle, AMD All Getting Clobbered Today',
    article_title: 'Why Nvidia, Oracle, AMD All Getting Clobbered Today',
    named: ['ORCL', 'CRWV'],
    moves: { ORCL: -9.44, CRWV: -12.23 },
    core: ['openai'],
  };
  const premarket = 'Premarket quotes: not yet available.';
  const guarded = guardMorningSend({
    content: content({
      date_label: 'Monday, December 7, 2026',
      brief_sources: { lead_story: lead, opening_head: [index, lead.sentence, premarket] },
      headlines: [{ headline: lead.article_title, summary: '', url: 'https://example.com/lead' }],
      sections: {
        ...content().sections,
        opening_bias: `${lead.sentence} SPY fell 1.50%, QQQ fell 2.64%, and IWM fell 0.33%. Contrast: chips led the losses.`,
      },
    }),
    weekday: 'Friday',
    moves: { SPY: -1.5, QQQ: -2.64, IWM: -0.33 },
  });
  assert.equal(guarded.content.sections.opening_bias, `${index} ${lead.sentence} ${premarket} Contrast: chips led the losses.`);
  assert.ok(guarded.content.preheader?.startsWith('$SPY fell 1.50% Friday'));
  assert.ok(guarded.repairs.includes('opening_head_order'));
  assert.deepEqual(guarded.blockCodes, []);
});

await test('a lead-story card may name the tickers it groups', () => {
  const html = renderDailyBriefEmail({
    content: content({
      movers: [{
        ticker: 'IBIT',
        pct: '-12.01%',
        dir: 'down',
        why: 'One Government Warning Sent Bitcoin Plunging. $IBIT fell 12.01% and $IONQ rose 20.32%.',
        groupTickers: ['IBIT', 'IONQ'],
      }],
    }),
    unsubscribeUrl: 'https://api.chartsignl.com/unsub',
  });
  assert.ok(html.includes('$IONQ rose 20.32%'));
});

console.log(`\nbriefMoveWords: ${passed} passed`);
