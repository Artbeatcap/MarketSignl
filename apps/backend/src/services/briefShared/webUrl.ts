const DEFAULT_WEB_BASE_URL = 'https://www.chartsignl.com';

/** Origin used for every ChartSignl page link in the brief emails. */
export function chartsignlWebBaseUrl(): string {
  const raw = process.env.CHARTSIGNL_WEB_BASE_URL;
  const trimmed = raw === undefined ? DEFAULT_WEB_BASE_URL : raw.trim();
  const candidate = trimmed === '' ? DEFAULT_WEB_BASE_URL : trimmed.replace(/\/+$/, '');

  let parsed: URL;
  try {
    parsed = new URL(candidate);
  } catch {
    throw new Error(`CHARTSIGNL_WEB_BASE_URL must be an absolute https URL, got "${raw}"`);
  }

  const pathless = parsed.pathname === '' || parsed.pathname === '/';
  if (
    parsed.protocol !== 'https:' ||
    !parsed.hostname ||
    parsed.username ||
    parsed.password ||
    parsed.search ||
    parsed.hash ||
    !pathless
  ) {
    throw new Error(`CHARTSIGNL_WEB_BASE_URL must be an absolute https URL, got "${raw ?? candidate}"`);
  }

  return `${parsed.protocol}//${parsed.host}`;
}

/** Throws at process startup when the configured origin is not an absolute https URL. */
export function assertChartsignlWebBaseUrl(): string {
  return chartsignlWebBaseUrl();
}

export function webUrl(path: string, params?: Record<string, string | number | undefined>): string {
  const base = chartsignlWebBaseUrl();
  const normalized = path.startsWith('/') ? path : `/${path}`;
  const url = new URL(normalized, `${base}/`);
  if (params) {
    for (const [key, value] of Object.entries(params)) {
      if (value === undefined) continue;
      url.searchParams.set(key, String(value));
    }
  }
  return url.toString();
}
