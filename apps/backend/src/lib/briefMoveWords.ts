/**
 * reason_contradicts_move: a direction word that disagrees with the sign of its move.
 *
 * "$SPY rose −1.50%" went out on Dec 4. Every "$T verb X%" in the preheader,
 * sections and cards is checked against the prior-session moves pinned to
 * asOf; the repair rebuilds the verb from the sign and the number from the bars.
 * Same rules as trading-analysis/move_words.py.
 */

export const MOVE_CODE = 'reason_contradicts_move';
export const PIN_CODE = 'facts_not_pinned';
const PIN_TOLERANCE = 0.02;

const UP_WORDS = [
  'rose', 'rises', 'gained', 'gains', 'jumped', 'jumps', 'climbed', 'climbs',
  'rallied', 'rallies', 'surged', 'surges', 'soared', 'soars', 'advanced', 'advances',
];
const DOWN_WORDS = [
  'fell', 'falls', 'slid', 'slides', 'dropped', 'drops', 'declined', 'declines',
  'sank', 'sinks', 'slipped', 'slips', 'tumbled', 'tumbles', 'plunged', 'plunges',
  'lost', 'loses',
];
const PRESENT = new Set([...UP_WORDS, ...DOWN_WORDS].filter((word) => word.endsWith('s') && word !== 'lost'));
const PAIR = new RegExp(
  `\\b(${[...UP_WORDS, ...DOWN_WORDS].join('|')})\\b(\\s+(?:by\\s+|about\\s+|nearly\\s+|roughly\\s+|almost\\s+)?)([+\\-\\u2212]?)(\\d+(?:\\.\\d+)?)%`,
  'gi'
);
const TICKER = /\$([A-Z]{1,6})\b/g;
const OTHER_WINDOW = /premarket|pre-market|overnight|after[- ]hours|year to date|this year|since\b|week\b/i;
const SENTENCE = /(?<=[.!?])\s+(?=[$A-Z"'(])/;

export type Moves = Record<string, number>;

export interface MoveIssue {
  code: typeof MOVE_CODE | typeof PIN_CODE;
  sentence: string;
  verb: string;
  ticker: string | null;
}

export function splitSentences(text: string): string[] {
  return (text || '').split(SENTENCE).filter((part) => part.trim());
}

interface Pair {
  index: number;
  length: number;
  verb: string;
  gap: string;
  sign: string;
  num: number;
  subject: string | null;
}

function pairs(sentence: string, defaultSubject: string | null): Pair[] {
  const out: Pair[] = [];
  let floor = 0;
  const hasTag = /\$[A-Z]{1,6}\b/.test(sentence);
  for (const match of sentence.matchAll(PAIR)) {
    const index = match.index ?? 0;
    let subject: string | null = null;
    for (const tag of sentence.slice(floor, index).matchAll(TICKER)) subject = tag[1];
    if (subject === null && floor === 0 && !hasTag) subject = defaultSubject;
    out.push({ index, length: match[0].length, verb: match[1], gap: match[2], sign: match[3], num: Number(match[4]), subject });
    floor = index + match[0].length;
  }
  return out;
}

function valueOf(pair: Pair, moves: Moves): number | null {
  if (pair.subject && pair.subject in moves) return moves[pair.subject];
  if (pair.sign === '-' || pair.sign === '\u2212') return -pair.num;
  if (pair.sign === '+') return pair.num;
  return null;
}

function check(pair: Pair, moves: Moves): { verb: boolean; pin: boolean; value: number | null } {
  const value = valueOf(pair, moves);
  const up = UP_WORDS.includes(pair.verb.toLowerCase());
  const verb = value != null && value !== 0 && up !== value > 0;
  const pin = !!pair.subject && pair.subject in moves && Math.abs(pair.num - Math.abs(moves[pair.subject])) > PIN_TOLERANCE;
  return { verb, pin, value };
}

export function findMoveIssues(text: string, moves: Moves, defaultSubject: string | null = null): MoveIssue[] {
  const issues: MoveIssue[] = [];
  for (const sentence of splitSentences(text)) {
    if (OTHER_WINDOW.test(sentence)) continue;
    for (const pair of pairs(sentence, defaultSubject)) {
      const result = check(pair, moves);
      if (result.verb) issues.push({ code: MOVE_CODE, sentence, verb: pair.verb, ticker: pair.subject });
      if (result.pin) issues.push({ code: PIN_CODE, sentence, verb: pair.verb, ticker: pair.subject });
    }
  }
  return issues;
}

function verbFor(value: number, original: string): string {
  const present = PRESENT.has(original.toLowerCase());
  const word = value > 0 ? (present ? 'rises' : 'rose') : present ? 'falls' : 'fell';
  return /^[A-Z]/.test(original) ? word[0].toUpperCase() + word.slice(1) : word;
}

export function repairMoveWords(
  text: string,
  moves: Moves,
  defaultSubject: string | null = null
): { text: string; verbs: number; pins: number } {
  let verbs = 0;
  let pins = 0;
  const out: string[] = [];
  for (const sentence of splitSentences(text)) {
    if (OTHER_WINDOW.test(sentence)) {
      out.push(sentence);
      continue;
    }
    let last = 0;
    let next = '';
    for (const pair of pairs(sentence, defaultSubject)) {
      const result = check(pair, moves);
      const explicit = pair.sign !== '';
      if (!(result.verb || result.pin || (explicit && result.value != null))) continue;
      verbs += Number(result.verb);
      pins += Number(result.pin);
      const value = result.value as number;
      const number = pair.subject && pair.subject in moves ? Math.abs(moves[pair.subject]) : Math.abs(value);
      const verb = value ? verbFor(value, pair.verb) : pair.verb;
      next += sentence.slice(last, pair.index) + `${verb}${pair.gap}${number.toFixed(2)}%`;
      last = pair.index + pair.length;
    }
    out.push(next + sentence.slice(last));
  }
  if (!verbs && !pins) return { text, verbs, pins };
  return { text: out.join(' '), verbs, pins };
}

const ASSET_WORDS: Record<string, string[]> = {
  IBIT: ['bitcoin'],
  ETHA: ['ether', 'ethereum'],
  GLD: ['gold'],
  USO: ['oil', 'crude', 'opec'],
  TLT: ['treasury', 'treasuries', 'bond yields'],
  UUP: ['dollar'],
};

export interface LeadStory {
  sentence: string;
  headline: string;
  article_title: string;
  url?: string;
  named: string[];
  moves: Moves;
  group?: string[];
  core?: string[];
}

export function readLeadStory(sources: Record<string, unknown> | undefined): LeadStory | null {
  const raw = sources?.lead_story as Partial<LeadStory> | null | undefined;
  if (!raw || typeof raw.sentence !== 'string' || !Array.isArray(raw.named)) return null;
  return {
    sentence: raw.sentence,
    headline: String(raw.headline ?? ''),
    article_title: String(raw.article_title ?? raw.headline ?? ''),
    url: typeof raw.url === 'string' ? raw.url : undefined,
    named: raw.named.map(String),
    moves: (raw.moves ?? {}) as Moves,
    group: Array.isArray(raw.group) ? raw.group.map(String) : [],
    core: Array.isArray(raw.core) ? raw.core.map(String) : [],
  };
}

/** Every named ticker and the event inside the Opening's first two sentences. */
export function openingHasLead(opening: string, lead: LeadStory): boolean {
  const head = splitSentences(opening).slice(0, 2).join(' ');
  if (!lead.named.every((ticker) => head.includes(`$${ticker}`))) return false;
  const lower = head.toLowerCase();
  const words = [...(lead.core ?? []), ...lead.named.flatMap((t) => ASSET_WORDS[t] ?? [])];
  return words.some((word) => lower.includes(word.toLowerCase())) || lower.includes(lead.headline.toLowerCase().slice(0, 40));
}

/** The builder's fixed first sentences: index moves, lead story, premarket line. */
export function readOpeningHead(sources: Record<string, unknown> | undefined): string[] {
  const raw = sources?.opening_head;
  return Array.isArray(raw) ? raw.map((part) => String(part).trim()).filter(Boolean) : [];
}

const RESTATES_INDEX = /\bSPY\b.*\b(QQQ|IWM)\b/i;

/** Head first, then the rest minus anything that restates it. */
export function placeHead(opening: string, head: string[], named: string[] = []): string {
  const rest = splitSentences(opening)
    .map((part) => part.trim())
    .filter((part) => !head.includes(part) && !/^(Lead story|Premarket)/.test(part))
    .filter((part) => !(RESTATES_INDEX.test(part) && /\d+(?:\.\d+)?%/.test(part)))
    .filter((part) => !named.some((ticker) => part.includes(`$${ticker}`)));
  return [...head, ...rest].join(' ').trim();
}

/** Index sentence first (if the Opening has one), lead story second, then the rest. */
export function placeLead(opening: string, lead: LeadStory): string {
  const parts = splitSentences(opening);
  const index = parts.length && parts[0].startsWith('$SPY') ? parts[0] : '';
  const rest = parts.filter((part) => part !== index && part !== lead.sentence && !lead.named.some((t) => part.includes(`$${t}`)));
  return [index, lead.sentence, ...rest].filter(Boolean).join(' ');
}
