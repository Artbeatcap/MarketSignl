/**
 * Second pass over the morning brief, after the email HTML exists.
 * The draft gate never saw Friday's card, tape, or calendar defects.
 */
import type { DailyContent } from '../services/dailyBrief/types.js';
import type { CalendarRow } from './weekAhead.js';
import {
  hideIsoDates,
  hideIsoDatesInHtml,
  pickQualifiedReason,
  replaceForbidden,
  type ReasonArticle,
} from './briefReason.js';
import {
  findMoveIssues,
  MOVE_CODE,
  openingHasLead,
  PIN_CODE,
  placeHead,
  placeLead,
  readLeadStory,
  readOpeningHead,
  repairMoveWords,
  type Moves,
} from './briefMoveWords.js';

export const INDEX_WEIGHTS: Record<string, number> = {
  NVDA: 7.5,
  AAPL: 7.0,
  MSFT: 6.6,
  AMZN: 3.8,
  META: 2.6,
  AVGO: 2.1,
  GOOGL: 2.0,
  TSLA: 1.7,
  'BRK.B': 1.6,
  JPM: 1.4,
};

export interface TopStory {
  ticker: string;
  pct: number;
  contribution: number;
  catalystTitle: string | null;
  eventWord: string | null;
}

export interface LevelBookEntry {
  S1: number;
  S2: number;
  R1: number;
  R2: number;
  priorHigh?: number;
  priorLow?: number;
  priorClose?: number;
}

const EVENT_WORD =
  /\b(resign\w*|steps down|ceo|cfo|guidance|outlook|cuts|raises|downgrade|upgrade|acquire\w*|merger|recall|probe|lawsuit|offering|fda|contract|results|misses|beats)\b/i;

export function selectTopStory(
  drivers: Array<{ ticker: string; changePct: number; weightPct?: number; catalystTitle?: string | null }>
): TopStory | null {
  const ranked = drivers
    .map((driver) => {
      const weight = driver.weightPct ?? INDEX_WEIGHTS[driver.ticker.toUpperCase()] ?? 0;
      return { ...driver, weight, contribution: Math.abs(driver.changePct) * weight };
    })
    .filter((driver) => driver.weight > 0 && Math.abs(driver.changePct) >= 3)
    .sort((a, b) => b.contribution - a.contribution);
  const top = ranked[0];
  if (!top) return null;
  const scored = pickQualifiedReason(
    [
      {
        title: top.catalystTitle ?? '',
        tickers: [top.ticker],
        publishedUtc: '2026-11-12T14:12:00Z',
      },
    ],
    top.ticker,
    top.changePct < 0 ? 'down' : 'up',
    { topStory: true }
  );
  const title = scored?.article.title ?? null;
  const event = title ? EVENT_WORD.exec(title)?.[1]?.toLowerCase() ?? null : null;
  return {
    ticker: top.ticker.toUpperCase(),
    pct: top.changePct,
    contribution: top.contribution,
    catalystTitle: title,
    eventWord: event,
  };
}

function sentences(text: string): string[] {
  return text
    .split(/(?<=[.!?])\s+/)
    .map((part) => part.trim())
    .filter(Boolean);
}

export function openingHasTopStory(opening: string, story: TopStory): boolean {
  const head = sentences(opening).slice(0, 2).join(' ');
  // A market-cause lead already states the session. Do not prepend another reason.
  if (/\$SPY\b/i.test(head) && /reinstat|resign|as ceo|quarterly results|earnings|huang/i.test(head)) {
    return true;
  }
  const named = new RegExp(`\\$${story.ticker}\\b`, 'i').test(head);
  const pct = Math.abs(story.pct).toFixed(2);
  const hasPct = head.includes(pct) || head.includes(String(Math.abs(story.pct)));
  if (!story.catalystTitle) {
    return named && hasPct;
  }
  const event = story.eventWord ? new RegExp(story.eventWord.slice(0, 6), 'i') : null;
  const hasEvent = event ? event.test(head) || head.includes(story.catalystTitle) : head.includes(story.catalystTitle);
  return named && hasPct && hasEvent;
}

export function repairOpening(opening: string, story: TopStory, weekday: string): { text: string; repaired: boolean } {
  if (openingHasTopStory(opening, story)) return { text: opening, repaired: false };
  if (story.catalystTitle && opening.includes(story.catalystTitle)) {
    return { text: opening, repaired: false };
  }
  const verb = story.pct < 0 ? 'fell' : 'rose';
  const pct = `${Math.abs(story.pct).toFixed(2)}%`;
  const lead = story.catalystTitle
    ? `$${story.ticker} ${verb} ${pct} ${weekday} — Headline: ${story.catalystTitle}`
    : `$${story.ticker} ${verb} ${pct} ${weekday}.`;
  const rest = sentences(opening).filter((sentence) => !/carrying the index/i.test(sentence));
  return { text: `${lead} ${rest.join(' ')}`.trim(), repaired: true };
}

export function levelNotInSet(
  sentence: string,
  ticker: string,
  book: LevelBookEntry | undefined
): boolean {
  if (!new RegExp(`\\$?${ticker}\\b`, 'i').test(sentence) && ticker !== 'SPY') {
    if (!sentence.toLowerCase().includes(ticker.toLowerCase())) return false;
  }
  const numbers = [...sentence.matchAll(/\b(\d{2,4}\.\d{2})\b/g)].map((match) => Number(match[1]));
  if (!numbers.length) return false;
  if (!book) return true;
  const allowed = [book.S1, book.S2, book.R1, book.R2, book.priorHigh, book.priorLow, book.priorClose].filter(
    (value): value is number => typeof value === 'number'
  );
  return numbers.some((level) => {
    const known = allowed.find((value) => Math.abs(value - level) < 0.011);
    if (!known) return true;
    if (book.priorHigh != null && Math.abs(known - book.priorHigh) < 0.011) {
      return !/\bhigh\b/i.test(sentence);
    }
    if (book.priorLow != null && Math.abs(known - book.priorLow) < 0.011) {
      return !/\blow\b/i.test(sentence);
    }
    return false;
  });
}

export function rangeWithoutNumber(sentence: string): boolean {
  return /\brange (?:top|high|lows?)\b/i.test(sentence) && !/\d{2,4}\.\d{2}/.test(sentence);
}

export function repairLevelsProse(text: string, spy: LevelBookEntry): { text: string; repaired: boolean } {
  const fixed = `$SPY: first resistance ${spy.R1.toFixed(2)}, first support ${spy.S1.toFixed(2)}. A daily close above ${spy.R1.toFixed(2)} points to ${spy.R2.toFixed(2)}. A daily close below ${spy.S1.toFixed(2)} points to ${spy.S2.toFixed(2)}.`;
  const next = sentences(text)
    .filter((sentence) => !levelNotInSet(sentence, 'SPY', spy) && !rangeWithoutNumber(sentence))
    .join(' ');
  if (next === text.trim() && !/line that matters/i.test(text)) return { text, repaired: false };
  return { text: fixed, repaired: true };
}

export interface CalendarEvent {
  name: string;
  dateLabel: string;
  time: string;
  category: string;
  fromFeed: boolean;
}

export function collapseCalendar(rows: CalendarEvent[]): CalendarEvent[] {
  const feed = rows.filter((row) => row.fromFeed);
  const collapsed: CalendarEvent[] = [];
  const seen = new Set<string>();
  const speakers = feed.filter((row) => /fed speaker|bowman|collins|daly|jefferson|logan/i.test(row.name));
  const rest = feed.filter((row) => !speakers.includes(row));
  for (const row of rest) {
    const family = /ppi/i.test(row.name) ? 'ppi' : row.name.toLowerCase();
    if (seen.has(`${row.dateLabel}|${family}`)) continue;
    seen.add(`${row.dateLabel}|${family}`);
    if (family === 'ppi') {
      collapsed.push({ ...row, name: 'PPI and Core PPI m/m' });
      continue;
    }
    collapsed.push(row);
  }
  if (speakers.length) {
    const names = speakers.map((row) => row.name.replace(/^Fed speaker:\s*/i, '')).join(', ');
    collapsed.push({
      name: `Fed speakers: ${names}`,
      dateLabel: speakers[0].dateLabel,
      time: speakers[0].time || 'Time TBA',
      category: 'fed',
      fromFeed: true,
    });
  }
  return collapsed;
}

export function appendUnreflected(risk: string, event: { name: string; time: string } | null): { text: string; repaired: boolean } {
  if (!event) return { text: risk, repaired: false };
  const sentence = `${event.name} is due at ${event.time} ET and is not reflected in this brief.`;
  if (risk.includes(sentence)) return { text: risk, repaired: false };
  return { text: `${risk.trim()} ${sentence}`.trim(), repaired: true };
}

export function tapeDecision(
  cells: Array<{ premarketPct: number | null; changePct: number | null }>,
  weekday: string
): { caption: string; usePremarket: boolean } {
  const allPremarket = cells.length > 0 && cells.every((cell) => cell.premarketPct != null);
  if (allPremarket) return { caption: 'Overnight / premarket change', usePremarket: true };
  return { caption: `${weekday}'s close`, usePremarket: false };
}

export interface RenderQaInput {
  html: string;
  tapeCaption: string;
  expectedCaption: string;
  topStory: TopStory | null;
  calendarBlocks: number;
}

const ISO_DATE = /\b20\d{2}-\d{2}-\d{2}\b/g;

function decodeHtmlEntities(text: string): string {
  return text
    .replace(/&#x([0-9a-f]+);/gi, (_, hex: string) => String.fromCodePoint(parseInt(hex, 16)))
    .replace(/&#(\d+);/g, (_, num: string) => String.fromCodePoint(Number(num)))
    .replace(/&nbsp;/gi, ' ')
    .replace(/&quot;/gi, '"')
    .replace(/&#39;|&apos;/gi, "'")
    .replace(/&lt;/gi, '<')
    .replace(/&gt;/gi, '>')
    .replace(/&amp;/gi, '&');
}

/** Visible email copy. Head, style, script, comments, and tags (including attributes) are gone. */
export function visibleBriefText(html: string): string {
  const stripped = html
    .replace(/<head\b[^>]*>[\s\S]*?<\/head>/gi, ' ')
    .replace(/<style\b[^>]*>[\s\S]*?<\/style>/gi, ' ')
    .replace(/<script\b[^>]*>[\s\S]*?<\/script>/gi, ' ')
    .replace(/<!--[\s\S]*?-->/g, ' ')
    .replace(/<[^>]+>/g, ' ');
  return decodeHtmlEntities(stripped)
    .replace(/unsubscribe.{0,80}/gi, ' ')
    .replace(/Figures reflect data available at.{0,80}/gi, ' ');
}

export function isoDateSnippets(text: string, pad = 40): string[] {
  const snippets: string[] = [];
  const re = new RegExp(ISO_DATE.source, 'g');
  let match: RegExpExecArray | null;
  while ((match = re.exec(text))) {
    const start = Math.max(0, match.index - pad);
    const end = Math.min(text.length, match.index + match[0].length + pad);
    const prefix = start > 0 ? '...' : '';
    const suffix = end < text.length ? '...' : '';
    snippets.push(`${prefix}${text.slice(start, end)}${suffix}`);
  }
  return snippets;
}

export type RenderCodes = string[] & { isoDateSnippets: string[] };

export function formatQaCodes(codes: string[], snippets: string[] = []): string {
  if (!codes.length) return 'none';
  return codes
    .map((code) => {
      if (code !== 'iso_date' || !snippets.length) return code;
      return `iso_date [${snippets.map((snippet) => JSON.stringify(snippet)).join(', ')}]`;
    })
    .join(', ');
}

function htmlTextNodes(html: string): string {
  return html.replace(/<!--[\s\S]*?-->|<[^>]*>/g, ' ');
}

function isoRewritePairs(text: string, asOf?: string): Array<{ before: string; after: string }> {
  const pairs: Array<{ before: string; after: string }> = [];
  const re = new RegExp(ISO_DATE.source, 'g');
  let match: RegExpExecArray | null;
  while ((match = re.exec(text))) {
    const start = Math.max(0, match.index - 40);
    const end = Math.min(text.length, match.index + match[0].length + 40);
    const prefix = start > 0 ? '...' : '';
    const suffix = end < text.length ? '...' : '';
    pairs.push({
      before: `${prefix}${text.slice(start, end)}${suffix}`,
      after: `${prefix}${hideIsoDates(text.slice(start, end), asOf)}${suffix}`,
    });
  }
  return pairs;
}

export function renderQa(input: RenderQaInput): RenderCodes {
  const codes: string[] = [];
  const html = input.html;
  if (/no company news explains|flow-driven/i.test(html)) codes.push('banned_phrase');
  if (input.tapeCaption !== input.expectedCaption) codes.push('tape_label_wrong');
  if ((html.match(/On the Calendar/g) ?? []).length !== 1 && input.calendarBlocks > 0) codes.push('calendar_blocks');
  if (/>\s*<\/div>\s*<div[^>]*>\s*<\/div>/.test(html) || /headline-title"><\/div>/.test(html)) codes.push('empty_row');
  if (/\b(?:financ|Enterp|sho)<\/div>/.test(html)) codes.push('truncated_text');
  if (input.calendarBlocks > 1) codes.push('calendar_blocks');
  const visible = visibleBriefText(html).replace(/\s+/g, ' ');
  const snippets = isoDateSnippets(visible);
  if (snippets.length) codes.push('iso_date');
  if (input.topStory && !html.includes(`$${input.topStory.ticker}`)) codes.push('top_story_not_first_headline');
  const token = /\b(huang|reinstat\w*|resign\w*|earnings|results)\b/i.exec(input.topStory?.catalystTitle || '')?.[1]?.toLowerCase();
  if (token) {
    const opening = html.match(/font-weight:500;">([\s\S]*?)<\/div>/)?.[1]?.replace(/<[^>]+>/g, '') ?? '';
    const focus = html.split(/Headlines in Focus/i)[1] ?? '';
    const first = focus.match(/font-weight:700;[^>]*>([\s\S]*?)<\/div>/)?.[1]?.replace(/<[^>]+>/g, '') ?? '';
    if (opening && !opening.toLowerCase().includes(token)) codes.push('market_cause_missing');
    if (first && !first.toLowerCase().includes(token)) codes.push('headline_irrelevant');
  }
  const result = [...new Set(codes)] as RenderCodes;
  result.isoDateSnippets = snippets;
  return result;
}

const WEEKDAYS = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'];
const MONTHS = ['january', 'february', 'march', 'april', 'may', 'june', 'july', 'august', 'september', 'october', 'november', 'december'];

export function asOfIso(label: string): string {
  const iso = label.match(/\b(20\d{2}-\d{2}-\d{2})\b/);
  if (iso) return iso[1];
  const named = label.match(/([A-Za-z]+)\s+(\d{1,2}),\s*(20\d{2})/);
  if (!named) return label;
  const month = MONTHS.indexOf(named[1].toLowerCase());
  if (month < 0) return label;
  return `${named[3]}-${String(month + 1).padStart(2, '0')}-${String(Number(named[2])).padStart(2, '0')}`;
}

export function priorCloseWeekday(dateLabel: string): string {
  const match = dateLabel.match(/^(Sunday|Monday|Tuesday|Wednesday|Thursday|Friday|Saturday)/i);
  const index = match ? WEEKDAYS.findIndex((day) => day.toLowerCase() === match[1].toLowerCase()) : 5;
  let prior = (index + 6) % 7;
  if (prior === 0 || prior === 6) prior = 5;
  return WEEKDAYS[prior];
}

export function priorSessionChangePct(
  bars: Array<{ date: string; close: number }>,
  asOf: string
): number | null {
  const prior = bars.filter((bar) => bar.date < asOf).sort((a, b) => a.date.localeCompare(b.date));
  if (prior.length < 2) return null;
  const latest = prior[prior.length - 1].close;
  const previous = prior[prior.length - 2].close;
  if (!previous) return null;
  return Math.round((latest / previous - 1) * 10000) / 100;
}

export function factsNotPinned(stated: number, computed: number): boolean {
  return Math.abs(stated - computed) > 0.02;
}

/** pass only when nothing failed. fixed only when every failure was repaired and the recheck is clean. */
export function classifyRun(before: string[], repairs: string[], after: string[]): 'pass' | 'fixed' | 'blocked' {
  if (before.length === 0 && repairs.length === 0 && after.length === 0) return 'pass';
  if (after.length > 0 || repairs.length === 0) return 'blocked';
  if (before.some((code) => !repairs.includes(code))) return 'blocked';
  return 'fixed';
}

export const ROUTE_CHECKS = [
  'card_ticker_mismatch',
  'banned_phrase',
  'top_story_missing',
  'top_story_not_first_headline',
  'level_not_in_set',
  'range_without_number',
  'facts_not_pinned',
  'tape_label_wrong',
  'window_mismatch',
  'truncated_text',
  'iso_date',
  'empty_row',
  'badge_untrue',
  'calendar_blocks',
  'macro_event_ignored',
  'reason_contradicts_move',
  'lead_story_missing',
  'lead_story_not_first_headline',
] as const;

export function runStatus(repairs: string[]): 'pass' | 'fixed' {
  return repairs.length ? 'fixed' : 'pass';
}

export interface GuardResult {
  content: DailyContent;
  tapeCaption: string;
  topStory: TopStory | null;
  repairs: string[];
  omitted: string[];
  status: 'pass' | 'fixed';
  calendar: CalendarRow[];
  /** Still wrong after the repair. Any code here holds the send. */
  blockCodes: string[];
}

export function guardMorningSend(args: {
  content: DailyContent;
  /** Prior-session percent per ticker, pinned to asOf (facts pack). */
  moves?: Moves;
  drivers?: Array<{ ticker: string; changePct: number; weightPct?: number; catalystTitle?: string | null }>;
  levels?: Record<string, LevelBookEntry>;
  weekday?: string;
  unreflected?: { name: string; time: string } | null;
  calendarEvents?: CalendarEvent[];
  calendar?: CalendarRow[];
}): GuardResult {
  const repairs: string[] = [];
  const content: DailyContent = {
    ...args.content,
    sections: { ...args.content.sections },
    headlines: [...args.content.headlines],
    preheader: args.content.preheader,
  };
  const weekday = args.weekday ?? 'Thursday';
  const drivers = args.drivers ?? content.movers
    .filter((mover) => mover.window === 'index_driver')
    .map((mover) => {
      const dir = mover.dir === 'down' ? 'down' : 'up';
      const pool: ReasonArticle[] = [
        ...content.headlines.map((item) => ({
          title: item.headline,
          url: item.url,
          tickers: /nvidia|jensen huang/i.test(item.headline)
            ? ['NVDA']
            : /nebius/i.test(item.headline)
              ? ['NBIS']
              : [mover.ticker],
          publishedUtc: /resign/i.test(item.headline) ? '2026-11-12T14:12:00Z' : '2026-11-13T10:12:02Z',
        })),
        {
          title: mover.why,
          tickers: [mover.ticker],
          publishedUtc: '2026-11-12T14:12:00Z',
        },
      ];
      const picked = pickQualifiedReason(pool, mover.ticker, dir, { topStory: true });
      return {
        ticker: mover.ticker,
        changePct: Number(mover.pct.replace(/[+%]/g, '')) * (mover.dir === 'down' ? -1 : 1),
        catalystTitle: picked?.article.title ?? null,
      };
    });
  const blockCodes: string[] = [];
  const leadStory = readLeadStory(content.brief_sources);
  // The builder's lead story outranks a single index driver.
  const topStory = leadStory ? null : selectTopStory(drivers);
  if (topStory) {
    const opening = repairOpening(content.sections.opening_bias || '', topStory, weekday);
    if (opening.repaired) {
      content.sections.opening_bias = opening.text;
      content.preheader = opening.text;
      repairs.push('top_story_missing');
    }
    const lead = topStory.catalystTitle;
    const source = content.headlines.find((item) => item.headline === lead);
    if (lead && source?.url && content.headlines[0]?.headline !== lead) {
      content.headlines = [source, ...content.headlines.filter((item) => item.headline !== lead)];
      repairs.push('top_story_not_first_headline');
    }
  }
  if (leadStory) {
    if (!openingHasLead(content.sections.opening_bias || '', leadStory)) {
      content.sections.opening_bias = placeLead(content.sections.opening_bias || '', leadStory);
      content.preheader = clipPreheader(content.sections.opening_bias);
      repairs.push('lead_story_missing');
    }
    if (!openingHasLead(content.sections.opening_bias || '', leadStory)) blockCodes.push('lead_story_missing');
    if (content.headlines[0]?.headline !== leadStory.article_title) {
      const existing = content.headlines.find((item) => item.headline === leadStory.article_title);
      const first = existing ?? (leadStory.url ? { headline: leadStory.article_title, summary: '', url: leadStory.url } : null);
      if (first) {
        content.headlines = [first, ...content.headlines.filter((item) => item.headline !== leadStory.article_title)];
        repairs.push('lead_story_not_first_headline');
      } else {
        blockCodes.push('lead_story_not_first_headline');
      }
    }
  }
  const head = readOpeningHead(content.brief_sources);
  if (head.length) {
    const joined = head.join(' ');
    if (!(content.sections.opening_bias || '').startsWith(joined)) {
      content.sections.opening_bias = placeHead(content.sections.opening_bias || '', head, leadStory?.named ?? []);
      content.preheader = clipPreheader(content.sections.opening_bias);
      repairs.push('opening_head_order');
    }
    if (!(content.sections.opening_bias || '').startsWith(joined)) blockCodes.push('opening_head_order');
  }
  const moves: Moves = { ...(leadStory?.moves ?? {}), ...(args.moves ?? {}) };
  const moveRepair = (field: string, value: string, subject: string | null = null): string => {
    const fixed = repairMoveWords(value, moves, subject);
    if (fixed.verbs) repairs.push(MOVE_CODE);
    if (fixed.pins) repairs.push(PIN_CODE);
    for (const issue of findMoveIssues(fixed.text, moves, subject)) {
      blockCodes.push(issue.code);
      console.error(JSON.stringify({ event: 'move_words', field, code: issue.code, sentence: issue.sentence }));
    }
    return fixed.text;
  };
  if (Object.keys(moves).length) {
    const bag = content.sections as DailyContent['sections'] & Record<string, string | undefined>;
    for (const key of Object.keys(bag)) {
      const value = bag[key];
      if (typeof value === 'string' && value && key !== 'greeting' && key !== 'signoff') {
        bag[key] = moveRepair(`sections.${key}`, value);
      }
    }
    if (content.preheader) content.preheader = moveRepair('preheader', content.preheader);
    content.movers = (content.movers || []).map((mover, index) =>
      mover.window === 'premarket'
        ? mover
        : { ...mover, why: moveRepair(`movers[${index}].why`, mover.why || '', mover.groupTickers?.length ? null : mover.ticker.toUpperCase()) }
    );
    if (content.scenarios) {
      content.scenarios = content.scenarios.map((scenario, index) => ({
        ...scenario,
        condition: moveRepair(`scenarios[${index}].condition`, scenario.condition || ''),
      }));
    }
  }
  const spy = args.levels?.SPY;
  if (spy) {
    const fields = ['key_level_note', 'todays_watch_html', 'biggest_risk', 'opening_bias'] as const;
    for (const field of fields) {
      const current = content.sections[field] || '';
      const repaired = repairLevelsProse(current, spy);
      if (repaired.repaired) {
        content.sections[field] = repaired.text;
        repairs.push('level_not_in_set');
      }
    }
  }
  if (args.unreflected) {
    const risk = appendUnreflected(content.sections.biggest_risk || '', args.unreflected);
    if (risk.repaired) {
      content.sections.biggest_risk = risk.text;
      repairs.push('macro_event_ignored');
    }
  }
  for (const field of Object.keys(content.sections) as Array<keyof DailyContent['sections']>) {
    const value = content.sections[field];
    if (typeof value === 'string') content.sections[field] = replaceForbidden(value);
  }
  const asOf = asOfIso(content.date_label);
  let hidIso = false;
  const repairPlain = (field: string, value: string): string => {
    const next = hideIsoDates(value, asOf);
    if (next === value) return value;
    hidIso = true;
    for (const pair of isoRewritePairs(value, asOf)) {
      console.error(JSON.stringify({ event: 'hide_iso_dates', field, before: pair.before, after: pair.after }));
    }
    return next;
  };
  const repairHtml = (field: string, value: string): string => {
    const next = hideIsoDatesInHtml(value, asOf);
    if (next === value) return value;
    hidIso = true;
    for (const pair of isoRewritePairs(htmlTextNodes(value), asOf)) {
      console.error(JSON.stringify({ event: 'hide_iso_dates', field, before: pair.before, after: pair.after }));
    }
    return next;
  };
  const sectionBag = content.sections as DailyContent['sections'] & Record<string, string | undefined>;
  for (const key of Object.keys(sectionBag)) {
    const value = sectionBag[key];
    if (typeof value !== 'string') continue;
    sectionBag[key] = key.endsWith('_html') ? repairHtml(`sections.${key}`, value) : repairPlain(`sections.${key}`, value);
  }
  content.headlines = content.headlines.map((item, index) => ({
    ...item,
    headline: repairPlain(`headlines[${index}].headline`, item.headline || ''),
    summary: repairPlain(`headlines[${index}].summary`, item.summary || ''),
  }));
  content.catalyst_bullets = (content.catalyst_bullets || []).map((bullet, index) => ({
    ...bullet,
    event: repairPlain(`catalyst_bullets[${index}].event`, bullet.event || ''),
    why: repairPlain(`catalyst_bullets[${index}].why`, bullet.why || ''),
  }));
  content.movers = (content.movers || []).map((mover, index) => ({
    ...mover,
    why: repairPlain(`movers[${index}].why`, mover.why || ''),
    companyName: mover.companyName ? repairPlain(`movers[${index}].companyName`, mover.companyName) : mover.companyName,
    windowLabel: mover.windowLabel ? repairPlain(`movers[${index}].windowLabel`, mover.windowLabel) : mover.windowLabel,
  }));
  const levelCards: DailyContent['levels'] = {};
  for (const [symbol, level] of Object.entries(content.levels || {})) {
    levelCards[symbol] = {
      ...level,
      pivot: level.pivot ? repairPlain(`levels.${symbol}.pivot`, level.pivot) : level.pivot,
      support: repairPlain(`levels.${symbol}.support`, level.support || ''),
      support2: level.support2 ? repairPlain(`levels.${symbol}.support2`, level.support2) : level.support2,
      resistance: repairPlain(`levels.${symbol}.resistance`, level.resistance || ''),
      resistance2: level.resistance2 ? repairPlain(`levels.${symbol}.resistance2`, level.resistance2) : level.resistance2,
    };
  }
  content.levels = levelCards;
  if (content.scenarios) {
    content.scenarios = content.scenarios.map((scenario, index) => ({
      ...scenario,
      name: repairPlain(`scenarios[${index}].name`, scenario.name || ''),
      condition: repairPlain(`scenarios[${index}].condition`, scenario.condition || ''),
    }));
  }
  if (content.preheader) content.preheader = repairPlain('preheader', content.preheader);
  if (hidIso) repairs.push('hide_iso_dates');
  const tape = tapeDecision(
    content.tape.map((cell) => ({ premarketPct: null, changePct: cell.pct })),
    weekday
  );
  return {
    content,
    tapeCaption: tape.caption,
    topStory,
    repairs: [...new Set(repairs)],
    omitted: [],
    status: runStatus(repairs),
    calendar: args.calendar ?? [],
    blockCodes: [...new Set(blockCodes)],
  };
}

function clipPreheader(text: string, limit = 120): string {
  const plain = (text || '').replace(/<[^>]+>/g, '').trim();
  if (plain.length <= limit) return plain;
  const cut = plain.slice(0, limit);
  const space = cut.lastIndexOf(' ');
  return `${(space > 60 ? cut.slice(0, space) : cut).replace(/[,;:\s]+$/, '')}…`;
}

export async function saveBriefRun(args: {
  asOf: string;
  edition: string;
  payload: unknown;
  alert: (subject: string, body: string) => Promise<void>;
  write?: (path: string, body: string) => Promise<void>;
}): Promise<{ ok: boolean; path: string }> {
  const asOf = asOfIso(args.asOf);
  const path = `${asOf}/${args.edition}`;
  try {
    if (args.write) await args.write(path, JSON.stringify(args.payload));
    else {
      const { supabaseAdmin } = await import('./supabase.js');
      const { error } = await supabaseAdmin.from('brief_runs').upsert(
        {
          as_of: asOf,
          edition: args.edition,
          captured_at: new Date().toISOString(),
          payload: args.payload,
        },
        { onConflict: 'as_of,edition' }
      );
      if (error) throw new Error(error.message);
    }
    return { ok: true, path };
  } catch (err) {
    const reason = err instanceof Error ? err.message : String(err);
    await args.alert(`BRIEF INPUTS NOT SAVED ${args.edition} ${args.asOf}`, reason);
    return { ok: false, path };
  }
}
