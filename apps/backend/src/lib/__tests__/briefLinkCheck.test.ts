/**
 * Live link gate for morning and weekly brief sends.
 * Run: npm test briefLinkCheck
 */
import assert from 'node:assert/strict';
import { readFileSync } from 'fs';
import { resolve, dirname } from 'path';
import { fileURLToPath } from 'url';
import { parseDailyContent } from '../../services/dailyBrief/validate.js';
import { renderDailyBriefEmail } from '../../services/dailyBrief/renderEmail.js';
import { parseWeeklyContent } from '../../services/weeklyBrief/validate.js';
import { renderWeeklyBriefEmail } from '../../services/weeklyBrief/renderEmail.js';
import { CHARTSIGNL_BRAND } from '../../services/weeklyBrief/brand.js';
import { BriefLinkCheckError, extractHrefs, releaseBriefSend } from '../../services/briefShared/linkCheck.js';
import { webUrl } from '../../services/briefShared/webUrl.js';

const __dirname = dirname(fileURLToPath(import.meta.url));

let passed = 0;
async function test(name: string, fn: () => Promise<void> | void) {
  try {
    await fn();
    passed += 1;
    console.log(`  ✓ ${name}`);
  } catch (err) {
    console.error(`  ✗ ${name}`);
    throw err;
  }
}

function restoreWebBase(): void {
  delete process.env.CHARTSIGNL_WEB_BASE_URL;
}

function stubFetch(statusFor: (url: string) => number | 'throw'): typeof fetch {
  return (async (input: RequestInfo | URL, init?: RequestInit) => {
    assert.equal(init?.method, 'GET');
    assert.equal(init?.redirect, 'follow');
    const url = String(input);
    const status = statusFor(url);
    if (status === 'throw') throw new Error(`network ${url}`);
    return new Response('body', { status });
  }) as typeof fetch;
}

await test('blocks the send when a chartsignl.com link returns 404', async () => {
  restoreWebBase();
  const alerts: string[] = [];
  let sent = false;
  const html = '<a href="https://www.chartsignl.com/open-app">Open</a><a href="https://www.chartsignl.com/analyze?ticker=SPY">SPY</a>';
  await assert.rejects(
    () => releaseBriefSend({
      html,
      fetchImpl: stubFetch((url) => (url.includes('/open-app') ? 404 : 200)),
      alert: async (message) => {
        alerts.push(message);
      },
      send: async () => {
        sent = true;
      },
    }),
    (err: unknown) => err instanceof BriefLinkCheckError
  );
  assert.equal(sent, false);
  assert.ok(alerts.some((line) => line === 'BRIEF LINK CHECK FAILED https://www.chartsignl.com/open-app 404'));
});

await test('allows the send when every chartsignl.com link returns 200', async () => {
  restoreWebBase();
  let sent = false;
  const html = [
    '<a href="https://www.chartsignl.com/open-app">Open</a>',
    '<a href="https://www.chartsignl.com/brief?src=email">Brief</a>',
    '<a href="https://news.example/story">Wire</a>',
    '<a href="https://api.chartsignl.com/api/daily-brief/unsubscribe?token=preview">Unsubscribe</a>',
  ].join('');
  const requested: string[] = [];
  await releaseBriefSend({
    html,
    fetchImpl: (async (input: RequestInfo | URL, init?: RequestInit) => {
      assert.equal(init?.method, 'GET');
      requested.push(String(input));
      const url = String(input);
      if (url.includes('news.example')) return new Response('no', { status: 404 });
      return new Response('ok', { status: 200 });
    }) as typeof fetch,
    alert: async () => {
      throw new Error('alert should not fire');
    },
    send: async () => {
      sent = true;
    },
  });
  assert.equal(sent, true);
  assert.equal(requested.some((url) => url.includes('unsubscribe')), false);
  assert.ok(requested.some((url) => url.includes('news.example')));
});

await test('retries a thrown chartsignl request once and still blocks the send', async () => {
  restoreWebBase();
  let calls = 0;
  let sent = false;
  await assert.rejects(
    () => releaseBriefSend({
      html: '<a href="https://www.chartsignl.com/open-app">Open</a>',
      fetchImpl: (async () => {
        calls += 1;
        throw new Error('timeout');
      }) as typeof fetch,
      alert: async () => {},
      send: async () => {
        sent = true;
      },
    }),
    (err: unknown) => err instanceof BriefLinkCheckError && err.message.includes('error')
  );
  assert.equal(calls, 2);
  assert.equal(sent, false);
});

await test('CHARTSIGNL_WEB_BASE_URL must be an absolute https origin', () => {
  const previous = process.env.CHARTSIGNL_WEB_BASE_URL;
  try {
    process.env.CHARTSIGNL_WEB_BASE_URL = 'http://staging.example.com';
    assert.throws(() => webUrl('/open-app'), /absolute https URL/);
    process.env.CHARTSIGNL_WEB_BASE_URL = 'https://staging.example.com';
    assert.equal(webUrl('/open-app'), 'https://staging.example.com/open-app');
    assert.equal(webUrl('/brief', { src: 'email' }), 'https://staging.example.com/brief?src=email');
  } finally {
    if (previous === undefined) delete process.env.CHARTSIGNL_WEB_BASE_URL;
    else process.env.CHARTSIGNL_WEB_BASE_URL = previous;
  }
});

function allowedHref(href: string, extras: string[]): boolean {
  if (extras.includes(href)) return true;
  if (href === webUrl('/open-app')) return true;
  if (href === webUrl('/brief', { src: 'email' })) return true;
  if (href.startsWith(`${webUrl('/analyze')}?`)) return true;
  if (href === CHARTSIGNL_BRAND.appUrl) return true;
  return false;
}

await test('rendered brief hrefs come only from webUrl, preferences, unsubscribe, or a feed headline', () => {
  restoreWebBase();
  const dailyRaw = JSON.parse(readFileSync(resolve(__dirname, '../../../fixtures/daily_content_sample.json'), 'utf-8'));
  const daily = parseDailyContent(dailyRaw);
  daily.sections.opening_bias += ' Read https://evil.example/bias';
  daily.sections.session_setup_html += '<p>See <a href="https://evil.example/phish">this desk</a> and https://evil.example/plain.</p>';
  daily.headlines.push({
    headline: 'Fed speakers on deck',
    summary: 'Tone risk into the afternoon.',
    url: 'https://news.example/fed-speakers',
  });
  const unsubscribeUrl = 'https://api.chartsignl.com/api/daily-brief/unsubscribe?token=preview';
  const dailyHtml = renderDailyBriefEmail({ content: daily, unsubscribeUrl });
  assert.equal(dailyHtml.includes('evil.example'), false);
  assert.ok(dailyHtml.includes('https://news.example/fed-speakers'));
  for (const href of extractHrefs(dailyHtml)) {
    assert.ok(
      allowedHref(href, [unsubscribeUrl, 'https://news.example/fed-speakers']),
      `unexpected daily href ${href}`
    );
  }

  const weeklyRaw = JSON.parse(readFileSync(resolve(__dirname, '../../../fixtures/weekly_content_sample.json'), 'utf-8'));
  const weekly = parseWeeklyContent(weeklyRaw);
  weekly.sections.major_driver += ' https://evil.example/week';
  weekly.sections.week_in_review_html += '<p><a href="https://evil.example/review">Outside note</a></p>';
  const weeklyUnsub = 'https://api.chartsignl.com/api/weekly-brief/unsubscribe?token=preview';
  const weeklyHtml = renderWeeklyBriefEmail({ content: weekly, unsubscribeUrl: weeklyUnsub });
  assert.equal(weeklyHtml.includes('evil.example'), false);
  assert.ok(weeklyHtml.includes(webUrl('/open-app')));
  for (const href of extractHrefs(weeklyHtml)) {
    assert.ok(allowedHref(href, [weeklyUnsub]), `unexpected weekly href ${href}`);
  }
});

console.log(`\n${passed} link check tests passed`);
