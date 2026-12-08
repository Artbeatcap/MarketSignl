/**
 * Dec 7, 2026 morning-brief QA false positives: scaled macro dollars,
 * orphan percents, and week moves in the morning edition.
 * Run: npm test -w backend -- briefQaGate.dec7
 */
import assert from 'node:assert/strict';
import { buildTickerFact, type BriefFacts } from '../briefFacts.js';
import { runBriefQa, type BriefDraft, type BriefHeadline } from '../briefQaGate.js';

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

function morningFacts(tickers: BriefFacts['tickers']): BriefFacts {
  return {
    asOf: '2026-12-07',
    edition: 'morning',
    generatedAt: '2026-12-07T13:30:00.000Z',
    tickers,
    priorLevels: [],
    calendar: [],
  };
}

function emptyMorning(): BriefFacts {
  return morningFacts({
    SPY: buildTickerFact({
      close: 680,
      prevClose: 678,
      high: 681,
      low: 677,
      open: 678.5,
      volume: 0,
    }),
  });
}

await test('scaled $50 billion in a headline is not unknown_ticker', () => {
  const source =
    'OpenAI ended November with about $50 billion in annualized revenue, nearly 20% below its internal target';
  const draft: BriefDraft = {
    fields: {},
    headlines: [
      {
        headline: 'Revenue hit about $50 billion.',
        summary: source,
        sourceText: source,
      },
    ],
  };
  const result = runBriefQa(draft, emptyMorning());
  assert.equal(
    result.issues.some((issue) => issue.code === 'unknown_ticker'),
    false,
    JSON.stringify(result.issues)
  );
  assert.equal(result.issues.some((issue) => issue.code === 'field_unsaved'), false);
  assert.equal(result.draft.headlines[0].headline, 'Revenue hit about $50 billion.');
});

await test('opening_bias keeps a cited scaled amount and orphan percent from H2', () => {
  const h2: BriefHeadline = {
    headline: 'OpenAI revenue miss',
    summary:
      'OpenAI ended November with about $50 billion in annualized revenue, nearly 20% below its internal target',
  };
  const draft: BriefDraft = {
    fields: {
      opening_bias: [
        'SPY rose 0.29%.',
        'Revenue hit about $50 billion [H2].',
        'It was nearly 20% below its internal target [H2].',
        'Breadth stayed mixed.',
        'SPY needs a daily close above 682.',
      ].join('\n'),
    },
    headlines: [{ headline: 'Other story', summary: 'Nothing macro here.' }, h2],
  };
  const facts = emptyMorning();
  facts.tickers.SPY = buildTickerFact({
    close: 680,
    prevClose: 678,
    high: 681,
    low: 677,
    open: 678.5,
    volume: 0,
  });
  const result = runBriefQa(draft, facts);
  assert.match(result.draft.fields.opening_bias, /\$50 billion/);
  assert.match(result.draft.fields.opening_bias, /nearly 20%/);
  assert.equal(result.issues.some((issue) => issue.code === 'unknown_ticker'), false);
});

await test('opening_bias blocks a scaled amount that is not in the cited headline', () => {
  const h2: BriefHeadline = {
    headline: 'OpenAI revenue miss',
    summary: 'OpenAI ended November with about $50 billion in annualized revenue.',
  };
  const draft: BriefDraft = {
    fields: {
      opening_bias: 'Revenue reached $90 billion [H2].',
    },
    headlines: [{ headline: 'Other', summary: '' }, h2],
  };
  const result = runBriefQa(draft, emptyMorning());
  assert.equal(result.status, 'blocked');
  assert.ok(result.issues.some((issue) => issue.code === 'not_in_facts'));
  assert.equal(result.issues.some((issue) => issue.code === 'unknown_ticker'), false);
  assert.ok(
    result.issues.some((issue) => (issue.message ?? '').includes('$90 billion → macroAmount')),
    JSON.stringify(result.issues)
  );
});

await test('deficit headline summary keeps scaled amounts and the orphan percent', () => {
  const source =
    'The federal budget deficit reached $2 trillion in fiscal 2026; spending rose 6% to $7.4 trillion.';
  const draft: BriefDraft = {
    fields: {},
    headlines: [
      {
        headline: 'Economy Hits a $2 Trillion Milestone',
        summary: 'The deficit reached $2 trillion; spending rose 6% to $7.4 trillion.',
        sourceText: source,
      },
    ],
  };
  const result = runBriefQa(draft, emptyMorning());
  assert.equal(result.issues.some((issue) => issue.code === 'unknown_ticker'), false);
  assert.equal(result.issues.some((issue) => issue.code === 'field_unsaved'), false);
  assert.match(result.draft.headlines[0].summary ?? '', /\$2 trillion/);
  assert.match(result.draft.headlines[0].summary ?? '', /\$7\.4 trillion/);
});

await test('NVDA day move still passes, and a wrong close is still repaired', () => {
  const facts = morningFacts({
    NVDA: buildTickerFact({
      close: 100,
      prevClose: 108.47,
      high: 105,
      low: 99.5,
      open: 104,
      volume: 0,
    }),
  });
  assert.equal(facts.tickers.NVDA.changePct, -7.81);
  const ok = runBriefQa(
    { fields: { opening_bias: 'NVDA fell 7.81% to $100.00.' } },
    facts
  );
  assert.equal(ok.status === 'pass' || ok.status === 'fixed', true, JSON.stringify(ok));
  assert.equal(ok.draft.fields.opening_bias.includes('7.81%'), true);
  assert.equal(ok.issues.some((issue) => issue.code === 'unknown_ticker'), false);

  const wrongClose = runBriefQa(
    { fields: { opening_bias: 'NVDA fell 7.81% to $100.00.' } },
    morningFacts({
      NVDA: buildTickerFact({
        close: 90,
        prevClose: 97.62,
        high: 95,
        low: 89,
        open: 94,
        volume: 0,
      }),
    })
  );
  // Same as today: auto-correct the close when the percent matches, or block if ambiguous.
  const repaired = wrongClose.status === 'fixed' && wrongClose.draft.fields.opening_bias.includes('$90.00');
  const blocked = wrongClose.status === 'blocked';
  assert.ok(repaired || blocked, JSON.stringify(wrongClose));
});

await test('unknown ticker percent stays not_in_facts', () => {
  const result = runBriefQa(
    { fields: { opening_bias: 'XYZW rose 5%.' } },
    emptyMorning()
  );
  assert.equal(result.status, 'blocked');
  assert.ok(result.issues.some((issue) => issue.code === 'not_in_facts'));
  assert.equal(result.issues.some((issue) => issue.code === 'unknown_ticker'), false);
});

await test('morning week move is not duplicate_metric; H-text keeps it', () => {
  const facts = morningFacts({
    CBRS: buildTickerFact({
      close: 22,
      prevClose: 21.5,
      high: 22.2,
      low: 21.4,
      open: 21.6,
      volume: 0,
    }),
  });
  const withSource: BriefDraft = {
    fields: {},
    headlines: [
      {
        headline: 'Cerebras systems demand',
        summary: 'CBRS jumped 11.8% this week on chip orders.',
        sourceText: 'Cerebras shares jumped 11.8% this week after a systems order.',
      },
    ],
  };
  const kept = runBriefQa(withSource, facts);
  assert.equal(kept.issues.some((issue) => issue.code === 'duplicate_metric'), false);
  assert.equal(kept.issues.some((issue) => issue.code === 'field_unsaved'), false);
  assert.match(kept.draft.headlines[0].summary ?? '', /11\.8%/);

  const missing: BriefDraft = {
    fields: {},
    headlines: [
      {
        headline: 'Cerebras systems demand',
        summary: 'CBRS jumped 11.8% this week on chip orders.',
        sourceText: 'Cerebras booked a systems order. No percent was reported.',
      },
    ],
  };
  const blocked = runBriefQa(missing, facts);
  assert.equal(blocked.issues.some((issue) => issue.code === 'duplicate_metric'), false);
  assert.ok(blocked.issues.some((issue) => issue.code === 'not_in_facts'), JSON.stringify(blocked.issues));
});

console.log(`\n${passed} dec7 tests passed`);
