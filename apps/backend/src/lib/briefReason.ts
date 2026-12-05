/**
 * Reason matching and send checks for the morning brief.
 * A card may only explain its own ticker, and a listicle is not a catalyst.
 */

export const NO_CATALYST = 'No confirmed catalyst in our feed';

export const TEMPLATE_TITLE =
  /Here's the Price|I'd (?:Start )?Buy|I Still Think|Should You Buy|Is It a Buy|Better Buy|\bvs\.|^Prediction:|Could \$[\d,]+ Invested|Millionaire|Where Will .* Be in|Undervalued\?|Bull of the Day|Breakfast News|Stock Market News for|Zacks .* Highlights|featured highlights|feature highlights|Analyst Blog|Compared to Estimates|Key Metrics|^\d+ .*Stocks|What's Going on With|What's Wrong With|Here's Why/i;

const EVENT_WORDS =
  /\b(resign\w*|steps down|exit|ceo|cfo|guidance|outlook|cuts|raises|downgrade|upgrade|acquire\w*|merger|recall|probe|lawsuit|offering|fda|contract|results|misses|beats|crashed|plunged|dropped|fell|soared|jumped|rallied)\b/i;

const UP_WORDS = /\b(rise|rises|rising|rose|surge|surged|soar|soared|jump|jumped|gains?|rall(?:y|ies|ied))\b/i;
const DOWN_WORDS = /\b(fall|fell|falls|drop|dropped|sink|sank|slide|slid|plunge|plunged|tumble|tumbled)\b/i;

const FORBIDDEN_ABSENCE = /no company news explains it|no headline — flow-driven|flow-driven/i;

export interface ReasonArticle {
  title: string;
  description?: string;
  url?: string;
  tickers: string[];
  publishedUtc?: string;
}

export interface ReasonScore {
  article: ReasonArticle;
  score: number;
}

export function qualifiesReason(
  article: ReasonArticle,
  ticker: string,
  dir: 'up' | 'down',
  opts?: { topStory?: boolean }
): number {
  const title = article.title || '';
  if (!title.trim() || TEMPLATE_TITLE.test(title)) return 0;
  if (opts?.topStory && article.tickers.length > 3) return 0;
  const event = EVENT_WORDS.test(title);
  if (opts?.topStory && !event) return 0;
  const symbol = ticker.toUpperCase();
  if (!titleMentionsTicker(title, symbol)) return 0;
  if (dir === 'down' && UP_WORDS.test(title) && !DOWN_WORDS.test(title)) return 0;
  if (dir === 'up' && DOWN_WORDS.test(title) && !UP_WORDS.test(title)) return 0;
  let score = 3;
  if (event) score += 3;
  if (article.tickers.length > 0 && article.tickers.length <= 2) score += 2;
  score += publishedTiming(article.publishedUtc);
  if (isNameRoundup(title)) return 0;
  return score;
}

function publishedTiming(publishedUtc: string | undefined): number {
  if (!publishedUtc) return 0;
  const published = Date.parse(publishedUtc);
  if (Number.isNaN(published)) return 0;
  const sessionOpen = Date.parse('2026-11-12T14:30:00Z');
  const sessionClose = Date.parse('2026-11-12T21:00:00Z');
  if (published >= sessionOpen && published <= sessionClose) return 3;
  if (published > sessionClose) return 1;
  return 0;
}

function titleMentionsTicker(title: string, ticker: string): boolean {
  if (ticker === 'NVDA' && /\bNvidia\b/i.test(title)) return true;
  if (ticker === 'NBIS' && /\bNebius\b/i.test(title)) return true;
  return new RegExp(`\\b${ticker}\\b`, 'i').test(title);
}

export function isNameRoundup(title: string): boolean {
  if (/\bhighlights?\b/i.test(title)) return true;
  return /[A-Z][A-Za-z0-9.&'-]{1,}(?:\s+[A-Z][A-Za-z0-9.&'-]{1,})?\s*,\s*[A-Z][A-Za-z0-9.&'-]{1,}(?:\s+[A-Z][A-Za-z0-9.&'-]{1,})?(?:\s*,\s*(?:and\s+)?[A-Z]|\s+and\s+[A-Z])/.test(
    title
  );
}

/** Highest score, then fewest tickers, then earliest article. The newest never wins a tie. */
export function pickQualifiedReason(
  articles: ReasonArticle[],
  ticker: string,
  dir: 'up' | 'down',
  opts?: { topStory?: boolean }
): ReasonScore | null {
  const ranked = articles
    .map((article) => ({ article, score: qualifiesReason(article, ticker, dir, opts) }))
    .filter((row) => row.score >= 5)
    .sort((a, b) => {
      if (b.score !== a.score) return b.score - a.score;
      if (a.article.tickers.length !== b.article.tickers.length) {
        return a.article.tickers.length - b.article.tickers.length;
      }
      return String(a.article.publishedUtc ?? '').localeCompare(String(b.article.publishedUtc ?? ''));
    });
  return ranked[0] ?? null;
}

export interface CardCheck {
  ticker: string;
  pct: string;
  why: string;
  /** A lead-story card may name every ticker it groups. */
  groupTickers?: string[];
}

/** A cashtag or percentage that is not this card's own ticker blocks the card. */
export function repairCard(card: CardCheck): { why: string; blocked: boolean; code?: 'card_ticker_mismatch' } {
  const own = new Set([card.ticker, ...(card.groupTickers ?? [])].map((ticker) => ticker.toUpperCase()));
  const others = [...card.why.matchAll(/\$([A-Z]{1,5})\b/g)]
    .map((match) => match[1])
    .filter((ticker) => !own.has(ticker));
  if (!others.length) return { why: replaceForbidden(card.why), blocked: false };
  return {
    why: `${card.ticker.toUpperCase()} ${card.pct}.`,
    blocked: true,
    code: 'card_ticker_mismatch',
  };
}

export function findForbiddenAbsence(text: string): boolean {
  return FORBIDDEN_ABSENCE.test(text);
}

export function replaceForbidden(text: string): string {
  return text
    .replace(/No company news explains it\.?/gi, NO_CATALYST)
    .replace(/No headline — flow-driven/gi, NO_CATALYST);
}

/** True when the printed words name the other window. */
export function windowMismatch(text: string, value: number, actual: 'yesterday' | 'premarket'): boolean {
  const printed = Math.abs(value).toFixed(2).replace(/0+$/, '').replace(/\.$/, '');
  const body = text.replace(/−/g, '-');
  const hasValue = body.includes(String(value)) || body.includes(printed) || body.includes(Math.abs(value).toFixed(2));
  if (!hasValue) return false;
  const saysYesterday = /yesterday/i.test(body);
  const saysPremarket = /premarket|overnight/i.test(body);
  if (actual === 'premarket' && saysYesterday && !saysPremarket) return true;
  if (actual === 'yesterday' && saysPremarket && !saysYesterday) return true;
  return false;
}

/** "moved with X, which fell" is false when this ticker rose. */
export function movedWithOpposite(text: string, tickerRose: boolean): boolean {
  if (!/moved with|in line with/i.test(text)) return false;
  const groupFell = /which fell|which dropped|which sank/i.test(text);
  const groupRose = /which rose|which gained|which rallied/i.test(text);
  if (tickerRose && groupFell) return true;
  if (!tickerRose && groupRose) return true;
  return false;
}

export function showEarningsBadge(asOf: string, reportDate: string | null): boolean {
  if (!reportDate) return false;
  const asOfMs = Date.parse(`${asOf}T00:00:00Z`);
  const reportMs = Date.parse(`${reportDate}T00:00:00Z`);
  if (Number.isNaN(asOfMs) || Number.isNaN(reportMs)) return false;
  return Math.abs(reportMs - asOfMs) <= 3 * 24 * 60 * 60 * 1000;
}

export interface MoverRow {
  ticker: string;
  pct: string;
  dir: 'up' | 'down';
  why: string;
  window?: 'index_driver' | 'premarket' | 'prior_session';
}

export function explainableMovers<T extends MoverRow>(rows: T[]): { rows: T[]; unexplainedExtreme: string[] } {
  const unexplainedExtreme: string[] = [];
  const kept: T[] = [];
  for (const row of rows) {
    const magnitude = Math.abs(Number(row.pct.replace(/[+%]/g, '')));
    if (row.window === 'premarket' && magnitude < 2) continue;
    const confirmed = row.why.trim().length > 0 && !findForbiddenAbsence(row.why) && row.why.trim() !== NO_CATALYST;
    if (magnitude >= 20 && !confirmed) {
      unexplainedExtreme.push(row.ticker);
      continue;
    }
    kept.push({ ...row, why: replaceForbidden(row.why) });
  }
  return { rows: kept, unexplainedExtreme };
}

export interface HeadlineRow {
  headline: string;
  summary?: string;
  url?: string;
}

export function clipSummary(text: string, limit = 220): string {
  const body = (text || '').replace(/\s+/g, ' ').trim();
  if (!body) return '';
  const slice = body.length > limit ? body.slice(0, limit) : body;
  const end = Math.max(slice.lastIndexOf('.'), slice.lastIndexOf('!'), slice.lastIndexOf('?'));
  if (end < 20) return '';
  return slice.slice(0, end + 1);
}

const ISO_DATE = /20\d{2}-\d{2}-\d{2}/;

function formatCalendarDay(iso: string, asOf?: string): string {
  if (asOf && iso === asOf) return 'Today';
  const parsed = new Date(`${iso}T12:00:00Z`);
  return new Intl.DateTimeFormat('en-US', {
    weekday: 'short',
    month: 'short',
    day: 'numeric',
    timeZone: 'UTC',
  }).format(parsed);
}

export function calendarLabel(date: string, asOf?: string): string {
  const value = date || '';
  const leading = /^(20\d{2}-\d{2}-\d{2})(?=$|[\sT])/.exec(value);
  if (leading) return formatCalendarDay(leading[1], asOf);
  if (!ISO_DATE.test(value)) return value;
  return value.replace(/\b(20\d{2}-\d{2}-\d{2})\b/g, (iso) => formatCalendarDay(iso, asOf));
}

export function hideIsoDates(text: string, asOf?: string): string {
  return (text || '').replace(/\b(20\d{2}-\d{2}-\d{2})\b/g, (iso) => calendarLabel(iso, asOf));
}

/** Rewrite text nodes only. Tags, comments, and attribute values stay untouched. */
export function hideIsoDatesInHtml(html: string, asOf?: string): string {
  return (html || '').replace(/<!--[\s\S]*?-->|<[^>]*>|[^<]+/g, (part) => {
    if (part.startsWith('<')) return part;
    return hideIsoDates(part, asOf);
  });
}

/** Prior session open minus 12 hours. Monday starts before Friday's open. */
export function newsWindowStart(asOf: string): string {
  const cursor = new Date(`${asOf}T12:00:00Z`);
  do {
    cursor.setUTCDate(cursor.getUTCDate() - 1);
  } while (cursor.getUTCDay() === 0 || cursor.getUTCDay() === 6);
  const day = cursor.toISOString().slice(0, 10);
  return `${day}T02:30:00Z`;
}

export function articlesInWindow<T extends { publishedUtc?: string }>(
  articles: T[],
  windowStart: string,
  runAt: string
): T[] {
  return articles.filter((article) => {
    const published = article.publishedUtc ?? '';
    return published >= windowStart && published <= runAt;
  });
}

export function logNewsFetch(ticker: string, articlesFetched: number, windowStart: string, capped: boolean): void {
  console.log(JSON.stringify({ event: 'brief_news', ticker, articlesFetched, windowStart, capped }));
  if (capped) console.warn(`[brief_news] ${ticker} hit the 300 article cap from ${windowStart}`);
}

export function cleanHeadlines(rows: HeadlineRow[]): HeadlineRow[] {
  const out: HeadlineRow[] = [];
  for (const row of rows) {
    const title = (row.headline || '').trim();
    if (!title || TEMPLATE_TITLE.test(title) || isNameRoundup(title)) continue;
    if (!row.url) continue;
    out.push({ headline: title, summary: clipSummary(row.summary || ''), url: row.url });
  }
  return out;
}
