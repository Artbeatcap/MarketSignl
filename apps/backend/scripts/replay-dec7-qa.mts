/**
 * Offline Dec 7 morning brief QA replay.
 * Rebuilds the blocked prose from the saved artifact + the Slack false-positive
 * sentences. No Polygon calls, no production writes.
 */
import { readFileSync, writeFileSync, mkdirSync, copyFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { execFileSync } from 'node:child_process';
import { buildTickerFact, type BriefFacts } from '../src/lib/briefFacts.js';
import { runBriefQa, type BriefDraft, type QaIssue } from '../src/lib/briefQaGate.js';
import type { DailyContent } from '../src/services/dailyBrief/types.js';

const root = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const repo = resolve(root, '../..');
const row = JSON.parse(
  readFileSync(resolve(root, 'fixtures/2026-12-07-morning-artifact.json'), 'utf8')
) as { artifact: DailyContent };
const content = row.artifact;

function parsePct(raw: string | number | undefined): number {
  if (typeof raw === 'number') return raw;
  return Number(String(raw ?? '').replace(/[%+]/g, ''));
}

function parsePrice(raw: string | number | undefined): number {
  if (typeof raw === 'number') return raw;
  return Number(String(raw ?? '').replace(/[$,]/g, ''));
}

function factsFromArtifact(body: DailyContent): BriefFacts {
  const tickers: BriefFacts['tickers'] = {};
  const add = (
    symbol: string,
    close: number,
    changePct: number,
    premarketPct?: number
  ) => {
    const prevClose = close / (1 + changePct / 100);
    const premarketPrice =
      premarketPct == null ? undefined : round2(close * (1 + premarketPct / 100));
    tickers[symbol] = buildTickerFact({
      close,
      prevClose,
      high: close * 1.01,
      low: close * 0.99,
      open: prevClose,
      volume: 0,
      premarketPrice,
    });
  };
  const round2 = (n: number) => Math.round((n + Number.EPSILON) * 100) / 100;

  add('SPY', 726.73, -1.5, -0.16);
  add('QQQ', 649.81, -2.64, -0.65);
  add('IWM', 275.88, -0.33, 0.03);
  add('ORCL', 100, -9.44);
  add('CBRS', 100, -17.71);
  add('NVDA', 100, -7.81);
  add('TSLA', 100, 0, -8.73);
  add('IONQ', 100, 0, 6.2);
  add('BHF', 100, 0, -14.16);
  add('MU', 100, -4.47);
  add('ANT', 100, 4.1);
  add('MSFT', 100, -3.66);
  add('XLV', 100, 1.57);
  add('XLK', 100, -3.76);

  for (const row of body.tape ?? []) {
    const symbol = String(row.symbol).toUpperCase();
    if (tickers[symbol]) continue;
    const close = parsePrice(row.price);
    const pct = Number(row.pct);
    if (Number.isFinite(close) && Number.isFinite(pct)) add(symbol, close, 0, pct);
  }
  for (const mover of body.movers ?? []) {
    const symbol = String(mover.ticker).toUpperCase();
    if (tickers[symbol]) continue;
    const pct = parsePct(mover.pct) * (mover.dir === 'down' ? -1 : 1);
    if (mover.window === 'premarket') add(symbol, 100, 0, pct);
    else add(symbol, 100, pct);
  }

  return {
    asOf: '2026-12-07',
    edition: 'morning',
    generatedAt: '2026-12-07T12:33:31.000Z',
    tickers,
    priorLevels: [],
    calendar: [],
  };
}

/**
 * The stored artifact is the partial builder output. Reconstruct the prose the
 * Slack alert named: scaled macro dollars, orphan percents, Cerebras week move,
 * and the ungrounded chain sentence.
 */
function blockedDraft(body: DailyContent): BriefDraft {
  const h2 = body.headlines?.[1];
  const h3 = body.headlines?.[2];
  const h6 = body.headlines?.[5];
  return {
    fields: {
      opening_bias: [
        '$SPY fell 1.50% Friday, $QQQ fell 2.64% Friday and $IWM fell 0.33% Friday.',
        'OpenAI ended November with about $50 billion in annualized revenue, nearly 20% below its internal target [H2].',
        'The chain: lower revenue guidance → reduced AI capex expectations → chip and AI stock selloff.',
        'CBRS jumped 11.8% this week [H3].',
        'The deficit reached $2 trillion; spending rose 6% to $7.4 trillion [H6].',
        'Premarket as of 7:14 AM ET: $SPY -0.16%, $QQQ -0.65%, $IWM +0.03%.',
        'On the tape, the lead story is: Crypto Rally as OpenAI and Anthropic Calm Crypto Security Fears.',
      ].join('\n'),
      session_setup_html: body.sections.session_setup_html ?? '',
      key_level_note: body.sections.key_level_note ?? '',
      todays_watch_html: body.sections.todays_watch_html ?? '',
      biggest_risk: body.sections.biggest_risk ?? '',
    },
    headlines: (body.headlines ?? []).map((item, index) => ({
      headline: item.headline,
      summary: item.summary,
      url: item.url,
      // Model-written package text still present for narrative citation checks.
      sourceText:
        index === 1 || index === 2 || index === 5
          ? `${item.headline ?? ''} ${item.summary ?? ''}`.trim()
          : undefined,
    })),
  };
}

function summarize(label: string, issues: QaIssue[], dropped: string[], status: string) {
  console.log(`\n======== ${label} (${status}) ========`);
  console.log(`droppedFields: ${dropped.join(', ') || '(none)'}`);
  const byField = new Map<string, QaIssue[]>();
  for (const issue of issues) {
    const field = issue.field ?? '(none)';
    const list = byField.get(field) ?? [];
    list.push(issue);
    byField.set(field, list);
  }
  for (const [field, list] of [...byField.entries()].sort((a, b) => a[0].localeCompare(b[0]))) {
    console.log(`\n# ${field}`);
    for (const issue of list) {
      console.log(`- [${issue.severity}] ${issue.code}: ${(issue.message ?? '').slice(0, 280)}`);
    }
  }
  const unchecked = issues.filter((issue) => issue.code === 'macro_number_unchecked');
  console.log('\n=== macro_number_unchecked ===');
  if (!unchecked.length) console.log('(none)');
  for (const issue of unchecked) {
    console.log(`- ${issue.field}: ${(issue.message ?? '').slice(0, 300)}`);
  }
  return { byField, unchecked };
}

const label = process.argv[2] ?? 'after';
const facts = factsFromArtifact(content);
const draft = blockedDraft(content);
const result = runBriefQa(draft, facts);
summarize(label.toUpperCase(), result.issues, result.droppedFields, result.status);
console.log('\n=== opening_bias kept text ===');
console.log(result.draft.fields.opening_bias ?? '');

const outDir = resolve(root, 'tmp');
mkdirSync(outDir, { recursive: true });
writeFileSync(
  resolve(outDir, `dec7-qa-${label}.json`),
  JSON.stringify(
    {
      status: result.status,
      droppedFields: result.droppedFields,
      issues: result.issues,
      opening_bias: result.draft.fields.opening_bias,
    },
    null,
    2
  )
);

if (label === 'before') {
  // no-op helper path for the shell driver
  void execFileSync;
  void copyFileSync;
  void repo;
}
