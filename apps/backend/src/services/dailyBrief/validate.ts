import { z } from 'zod';

const tapeItemSchema = z.object({
  symbol: z.string(),
  price: z.string(),
  pct: z.preprocess((value) => (value === undefined ? null : value), z.number().nullable()),
});

const sectorItemSchema = z.object({
  name: z.string(),
  etf: z.string(),
  pct: z.number(),
});

const optionalStr = z.preprocess(
  (v) => (v == null ? undefined : v),
  z.string().optional()
);

const blankable = z.string().nullish().transform((value) => value ?? '');

const moverItemSchema = z.object({
  ticker: z.string(),
  pct: z.string(),
  dir: z.enum(['up', 'down']),
  why: z.string(),
  companyName: optionalStr,
  reasonUrl: optionalStr,
  window: z
    .enum(['index_driver', 'premarket', 'prior_session'])
    .optional()
    .default('prior_session'),
  priorSessionPct: optionalStr,
  premarketPct: optionalStr,
  isEarnings: z.preprocess((value) => (value == null ? undefined : value), z.boolean().optional().default(false)),
  hasCatalyst: z.preprocess((value) => (value == null ? undefined : value), z.boolean().optional().default(true)),
  groupTickers: z.array(z.string()).optional(),
});

const levelSetSchema = z.object({
  pivot: optionalStr,
  support: z.string(),
  support2: optionalStr,
  resistance: z.string(),
  resistance2: optionalStr,
});

const catalystBulletSchema = z.object({
  date: z.string(),
  event: z.string(),
  why: optionalStr,
});

const levelCallSchema = z.object({
  ticker: z.string().min(1),
  level: z.number(),
  condition: z.enum(['hold', 'reclaim', 'break', 'close_above', 'close_below']),
  horizonSessions: z.number().int().positive().optional().default(1),
});

const scenarioSchema = z.object({
  name: z.string().min(1),
  condition: z.string().min(1),
});

const headlineItemSchema = z.object({
  headline: z.string(),
  summary: z.preprocess((value) => (value == null ? undefined : value), z.string().optional().default('')),
  url: optionalStr,
});

const sectionsSchema = z.object({
  greeting: blankable,
  opening_bias: z.string().min(1),
  session_setup_html: blankable,
  context_html: blankable.optional().default(''),
  key_level_note: blankable,
  todays_watch_html: blankable,
  biggest_risk: blankable,
  signoff: blankable,
});

export const dailyContentSchema = z.object({
  schema_version: z.literal(1),
  date_label: z.string().min(1),
  generated_at: z.string().min(1),
  data_stale: z.boolean(),
  preheader: optionalStr,
  tape: z.array(tapeItemSchema).min(1),
  sectors: z.array(sectorItemSchema).default([]),
  movers: z.array(moverItemSchema).default([]),
  levels: z.record(levelSetSchema).default({}),
  catalyst_bullets: z.array(catalystBulletSchema).default([]),
  headlines: z.array(headlineItemSchema).default([]),
  level_calls: z.preprocess((value) => (value == null ? undefined : value), z.array(levelCallSchema).optional().default([])),
  scenarios: z.preprocess((value) => (value == null ? undefined : value), z.array(scenarioSchema).optional().default([])),
  promptVersion: z.preprocess((value) => (value == null ? undefined : value), z.string().optional()),
  gate_block_codes: z.preprocess((value) => (value == null ? undefined : value), z.array(z.string()).optional()),
  assembly: z.enum(['full', 'partial', 'skeleton']).optional(),
  section_outcomes: z.array(z.object({ section: z.string(), outcome: z.string() })).optional(),
  brief_sources: z.record(z.unknown()).optional(),
  sections: sectionsSchema,
});

export type ParsedDailyContent = z.infer<typeof dailyContentSchema>;

export function parseDailyContent(body: unknown): ParsedDailyContent {
  return dailyContentSchema.parse(body);
}
