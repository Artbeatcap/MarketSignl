/**
 * A missing optional value must not reject the whole morning-brief upload.
 * Run: npm test -w backend -- briefQaGate
 */
import assert from 'node:assert/strict';
import { parseDailyContent } from '../validate.js';

function omitNulls(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(omitNulls);
  if (value && typeof value === 'object') {
    return Object.fromEntries(
      Object.entries(value)
        .filter(([, item]) => item != null)
        .map(([key, item]) => [key, omitNulls(item)]),
    );
  }
  return value;
}

function valid(): Record<string, unknown> {
  return {
    schema_version: 1,
    date_label: 'Tuesday, November 17, 2026',
    generated_at: '2026-11-17 07:30 ET',
    data_stale: false,
    preheader: 'Levels for the open',
    tape: [{ symbol: 'SPY', price: '$754.37', pct: -0.36 }],
    sectors: [{ name: 'Technology', etf: 'XLK', pct: 0.2 }],
    movers: [{ ticker: 'NVDA', pct: '-2.01%', dir: 'down', why: 'No confirmed catalyst in our feed', companyName: 'NVIDIA', reasonUrl: 'https://example.com', priorSessionPct: '-2.01%', premarketPct: '-0.4%', isEarnings: false, hasCatalyst: false }],
    levels: { SPY: { pivot: '757', support: '752.85', support2: '748.57', resistance: '762.22', resistance2: '767.31' } },
    catalyst_bullets: [{ date: '2026-11-17', event: 'CPI', why: 'Inflation' }],
    headlines: [{ headline: 'Markets steady', summary: 'Futures were quiet.', url: 'https://example.com/story' }],
    level_calls: [{ ticker: 'SPY', level: 752.85, condition: 'hold', horizonSessions: 1 }],
    scenarios: [{ name: 'Hold', condition: 'SPY holds 752.85' }],
    promptVersion: 'test',
    gate_block_codes: [],
    sections: {
      greeting: 'Good morning',
      opening_bias: 'SPY is the level that matters.',
      session_setup_html: '<p>The tape was quiet.</p>',
      key_level_note: '752.85',
      todays_watch_html: '<p>Watch the open.</p>',
      biggest_risk: 'A gap down.',
      signoff: 'That is the setup.',
    },
  };
}

const optionalEdits: Array<[string, (body: Record<string, any>) => void]> = [
  ['preheader', (body) => { body.preheader = null; }],
  ['tape.pct', (body) => { body.tape[0].pct = null; }],
  ['mover.companyName', (body) => { body.movers[0].companyName = null; }],
  ['mover.reasonUrl', (body) => { body.movers[0].reasonUrl = null; }],
  ['mover.priorSessionPct', (body) => { body.movers[0].priorSessionPct = null; }],
  ['mover.premarketPct', (body) => { body.movers[0].premarketPct = null; }],
  ['mover.isEarnings', (body) => { body.movers[0].isEarnings = null; }],
  ['mover.hasCatalyst', (body) => { body.movers[0].hasCatalyst = null; }],
  ['level.pivot', (body) => { body.levels.SPY.pivot = null; }],
  ['level.support2', (body) => { body.levels.SPY.support2 = null; }],
  ['level.resistance2', (body) => { body.levels.SPY.resistance2 = null; }],
  ['catalyst.why', (body) => { body.catalyst_bullets[0].why = null; }],
  ['headline.summary', (body) => { body.headlines[0].summary = null; }],
  ['headline.url', (body) => { body.headlines[0].url = null; }],
  ['level_calls', (body) => { body.level_calls = null; }],
  ['scenarios', (body) => { body.scenarios = null; }],
  ['promptVersion', (body) => { body.promptVersion = null; }],
  ['gate_block_codes', (body) => { body.gate_block_codes = null; }],
  ['section.greeting', (body) => { body.sections.greeting = null; }],
  ['section.session_setup_html', (body) => { body.sections.session_setup_html = null; }],
  ['section.key_level_note', (body) => { body.sections.key_level_note = null; }],
  ['section.todays_watch_html', (body) => { body.sections.todays_watch_html = null; }],
  ['section.biggest_risk', (body) => { body.sections.biggest_risk = null; }],
  ['section.signoff', (body) => { body.sections.signoff = null; }],
];

const requiredEdits: Array<[string, (body: Record<string, any>) => void]> = [
  ['date_label', (body) => { body.date_label = null; }],
  ['generated_at', (body) => { body.generated_at = null; }],
  ['opening_bias', (body) => { body.sections.opening_bias = null; }],
  ['sector.pct', (body) => { body.sectors[0].pct = null; }],
  ['mover.pct', (body) => { body.movers[0].pct = null; }],
  ['mover.why', (body) => { body.movers[0].why = null; }],
  ['level.support', (body) => { body.levels.SPY.support = null; }],
  ['level.resistance', (body) => { body.levels.SPY.resistance = null; }],
  ['tape.symbol', (body) => { body.tape[0].symbol = null; }],
  ['tape.price', (body) => { body.tape[0].price = null; }],
];

function rejects(edit: (body: Record<string, any>) => void): boolean {
  const body = valid();
  edit(body);
  try {
    parseDailyContent(omitNulls(body));
    return false;
  } catch {
    return true;
  }
}

const optionalRejects = optionalEdits.filter(([, edit]) => rejects(edit)).map(([name]) => name);
const requiredRejects = requiredEdits.filter(([, edit]) => rejects(edit)).map(([name]) => name);

assert.deepEqual(optionalRejects, [], `optional fields still reject the upload: ${optionalRejects.join(', ')}`);
assert.ok(requiredRejects.includes('sector.pct'));
assert.ok(requiredRejects.includes('opening_bias'));

for (const assembly of ['full', 'partial', 'skeleton'] as const) {
  const parsed = parseDailyContent({
    ...valid(),
    assembly,
    section_outcomes: [{ section: 'watch', outcome: 'skeleton: time_budget' }],
  });
  assert.equal(parsed.assembly, assembly);
  assert.equal(parsed.section_outcomes?.[0]?.section, 'watch');
  assert.equal(parsed.section_outcomes?.[0]?.outcome, 'skeleton: time_budget');
}

console.log(`ingest schema: ${optionalEdits.length} optional fields accepted when empty; required fields that still reject: ${requiredRejects.join(', ')}`);
