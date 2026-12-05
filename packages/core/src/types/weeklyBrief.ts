export interface TapeItem {
  symbol: string;
  price: string;
  pct: number | null;
}

export interface SectorItem {
  name: string;
  etf: string;
  pct: number;
}

/**
 * Which session the headline percentage is measured over. `index_driver` rows
 * are ranked on a different axis entirely — basis points of index contribution
 * rather than percentage move — so they are never sorted against the others.
 */
export type MoverWindow = 'index_driver' | 'premarket' | 'prior_session';

export interface MoverItem {
  ticker: string;
  /** Percentage for this row's own window — read it with `window`. */
  pct: string;
  dir: 'up' | 'down';
  why: string;
  companyName?: string;
  reasonUrl?: string;
  /** "Week" for Mon–Fri, or a weekday when the figure is a single session. */
  windowLabel?: string;
  window?: MoverWindow;
  /** Set when a row also moved in the prior session. */
  priorSessionPct?: string;
  /** Set on a prior-session-headlined driver row that also moved premarket. */
  premarketPct?: string;
  isEarnings?: boolean;
  /**
   * False on a driver row rendered under the no-catalyst override, which is
   * styled muted rather than as an explanation.
   */
  hasCatalyst?: boolean;
  /** Set on the one card that carries every mover explained by the lead story. */
  groupTickers?: string[];
}

/**
 * `contributionBps` and `indexWeightPct` are deliberately absent from
 * `MoverItem`. Basis points rank drivers, steer the prose, and go in the logs;
 * they never render. The type boundary is what enforces that — do not add them
 * here "for completeness".
 */

export interface LevelSet {
  pivot?: string;
  support: string;
  support2?: string;
  resistance: string;
  resistance2?: string;
}

export interface WeekAheadBullet {
  date: string;
  event: string;
  why?: string;
}

export type BriefLevelCondition = 'hold' | 'reclaim' | 'break' | 'close_above' | 'close_below';

/** Ledger row the model returns. Not parsed out of the prose. */
export interface BriefLevelCall {
  ticker: string;
  level: number;
  condition: BriefLevelCondition;
  horizonSessions?: number;
}

export interface BriefScenario {
  name: string;
  condition: string;
}

export interface WeeklySections {
  major_driver: string;
  week_in_review_html: string;
  key_level_note: string;
  week_ahead_html: string;
  biggest_risk: string;
}

export interface WeeklyContent {
  schema_version: number;
  week_label: string;
  generated_at: string;
  data_stale: boolean;
  tape: TapeItem[];
  sectors: SectorItem[];
  movers: MoverItem[];
  levels: Record<string, LevelSet>;
  week_ahead_bullets: WeekAheadBullet[];
  /** Most anticipated earnings, grouped by day and session. Omitted on older artifacts. */
  earnings_bullets?: WeekAheadBullet[];
  /** Model-supplied level calls. The support/resistance card stays in `levels`. */
  level_calls?: BriefLevelCall[];
  scenarios?: BriefScenario[];
  /** Hash of the Atlas prompt Options Plunge used. Missing or old raises BRIEF PROMPT STALE. */
  promptVersion?: string;
  sections: WeeklySections;
}

export interface WeeklyBrand {
  name: string;
  appUrl: string;
  /** HTTPS URL that opens the native app when installed (Universal Links + scheme fallback). */
  chartsUrl: string;
  accent: string;
  accentLight: string;
  support: string;
  resistance: string;
  cta: string;
  headerGradientStart: string;
  headerGradientEnd: string;
}

export interface WeeklyBriefRecipient {
  id: string;
  email: string;
  unsubscribe_token: string;
}

export interface StoredWeeklyBrief {
  id: string;
  week_label: string;
  generated_at: string | null;
  data_stale: boolean;
  artifact: WeeklyContent;
  received_at: string;
}
