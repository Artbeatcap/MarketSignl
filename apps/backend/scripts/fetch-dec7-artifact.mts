/**
 * SELECT-only: pull the 2026-12-07 morning daily_brief_content row into a local fixture.
 */
import { config } from 'dotenv';
import { createClient } from '@supabase/supabase-js';
import { mkdirSync, writeFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = resolve(dirname(fileURLToPath(import.meta.url)), '..');
config({ path: resolve(root, '.env') });

const url = process.env.SUPABASE_URL;
const key = process.env.SUPABASE_SERVICE_ROLE_KEY;
if (!url || !key) {
  console.error('Missing SUPABASE_URL or SUPABASE_SERVICE_ROLE_KEY in apps/backend/.env');
  process.exit(1);
}

const sb = createClient(url, key, { auth: { persistSession: false } });
const { data, error } = await sb
  .from('daily_brief_content')
  .select('id, date_label, generated_at, data_stale, artifact, received_at')
  .order('received_at', { ascending: false })
  .limit(30);

if (error) {
  console.error(error);
  process.exit(1);
}

for (const row of data ?? []) {
  console.log(`${row.received_at} | ${row.date_label} | ${row.id}`);
}

const morning = (data ?? []).find((row) =>
  /monday,?\s+december\s+7,?\s+2026/i.test(String(row.date_label))
    || /december\s+7,?\s+2026/i.test(String(row.date_label))
);

if (!morning) {
  console.error('No December 7, 2026 morning artifact found in the last 30 rows');
  process.exit(2);
}

const out = resolve(root, 'fixtures/2026-12-07-morning-artifact.json');
mkdirSync(dirname(out), { recursive: true });
writeFileSync(out, JSON.stringify(morning, null, 2));
console.log(`wrote ${out}`);
