export class BriefLinkCheckError extends Error {
  readonly failures: Array<{ url: string; status: string }>;

  constructor(failures: Array<{ url: string; status: string }>) {
    super(failures.map((failure) => `BRIEF LINK CHECK FAILED ${failure.url} ${failure.status}`).join('\n'));
    this.name = 'BriefLinkCheckError';
    this.failures = failures;
  }
}

export interface LinkCheckDeps {
  alert?: (message: string) => Promise<void>;
  fetchImpl?: typeof fetch;
}

const HREF_RE = /href\s*=\s*(?:"([^"]*)"|'([^']*)')/gi;

export function extractHrefs(html: string): string[] {
  const hrefs: string[] = [];
  for (const match of html.matchAll(HREF_RE)) {
    const raw = match[1] ?? match[2] ?? '';
    const href = decodeHref(raw).trim();
    if (href) hrefs.push(href);
  }
  return hrefs;
}

function decodeHref(value: string): string {
  return value
    .replace(/&amp;/g, '&')
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'")
    .replace(/&lt;/g, '<')
    .replace(/&gt;/g, '>');
}

function isChartsignlHost(hostname: string): boolean {
  const host = hostname.toLowerCase();
  return host === 'chartsignl.com' || host.endsWith('.chartsignl.com');
}

/** A GET to these links opts the reader out, so the gate must not request them. */
function isUnsubscribe(url: URL): boolean {
  return url.pathname.toLowerCase().includes('unsubscribe');
}

async function finalStatus(url: string, fetchImpl: typeof fetch): Promise<number | 'error'> {
  let lastStatus: number | null = null;
  for (let attempt = 0; attempt < 2; attempt += 1) {
    try {
      const response = await fetchImpl(url, {
        method: 'GET',
        redirect: 'follow',
        signal: AbortSignal.timeout(10_000),
      });
      lastStatus = response.status;
      if (response.status === 200) return 200;
    } catch {
      // One retry. A thrown request is a failed check when no status comes back.
    }
  }
  return lastStatus ?? 'error';
}

/**
 * GETs every chartsignl.com href. Any final status other than 200 throws and
 * does not continue. Third-party links are checked and only warned.
 */
export async function assertBriefLinksLive(html: string, deps: LinkCheckDeps = {}): Promise<void> {
  const fetchImpl = deps.fetchImpl ?? fetch;
  const alert = deps.alert ?? (async () => {});
  const seen = new Set<string>();
  const chartsignl: string[] = [];
  const thirdParty: string[] = [];

  for (const href of extractHrefs(html)) {
    if (seen.has(href)) continue;
    seen.add(href);
    let url: URL;
    try {
      url = new URL(href);
    } catch {
      continue;
    }
    if (url.protocol !== 'http:' && url.protocol !== 'https:') continue;
    if (isUnsubscribe(url)) continue;
    if (isChartsignlHost(url.hostname)) chartsignl.push(url.toString());
    else thirdParty.push(url.toString());
  }

  const failures: Array<{ url: string; status: string }> = [];

  await Promise.all([
    ...chartsignl.map(async (url) => {
      const status = await finalStatus(url, fetchImpl);
      if (status === 200) return;
      const line = `BRIEF LINK CHECK FAILED ${url} ${status}`;
      console.error(line);
      failures.push({ url, status: String(status) });
    }),
    ...thirdParty.map(async (url) => {
      const status = await finalStatus(url, fetchImpl);
      if (status === 200) return;
      console.warn(`BRIEF LINK CHECK WARN ${url} ${status}`);
    }),
  ]);

  if (failures.length === 0) return;

  for (const failure of failures) {
    await alert(`BRIEF LINK CHECK FAILED ${failure.url} ${failure.status}`);
  }
  throw new BriefLinkCheckError(failures);
}

/** Runs the live link gate, then the send. A failed gate never calls send. */
export async function releaseBriefSend(input: LinkCheckDeps & {
  html: string;
  send: () => Promise<void>;
}): Promise<void> {
  await assertBriefLinksLive(input.html, input);
  await input.send();
}
