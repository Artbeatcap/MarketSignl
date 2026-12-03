/** Shared email text rules for the weekly and daily briefs. */

import { webUrl } from './webUrl.js';

const LEGAL_SUFFIX =
  /\b(?:incorporated|inc|corp|corporation|ltd|limited|plc|n\.v|s\.a|company|co|class\s+[a-z]|ordinary\s+shares|common\s+stock|american\s+depositary\s+shares|depositary\s+shares)\b\.?/gi;

export function clipPreheader(text: string, limit = 90): string {
  const cleaned = text.replace(/\s+/g, ' ').trim();
  if (cleaned.length <= limit) return cleaned;
  const cut = cleaned
    .slice(0, limit)
    .replace(/\s+\S*$/, '')
    .replace(/[.,;:]+$/, '')
    .trim();
  return cut || cleaned.slice(0, limit).trim();
}

export function displayCompanyName(name: string): string {
  let text = name || '';
  let previous = '';
  while (previous !== text) {
    previous = text;
    text = text.replace(LEGAL_SUFFIX, ' ');
    text = text.replace(/[,.\s]+/g, ' ').trim();
  }
  return text.replace(/\s+/g, ' ').trim();
}

export function analyzeHref(ticker: string): string {
  return webUrl('/analyze', { ticker: ticker.trim().toUpperCase() });
}
