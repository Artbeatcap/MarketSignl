/** Guest appearances for one person. No I/O. */

import { dropAlreadySaved, isYouTubeShortLink } from './feeds.js';

export const PERSON_MIN_SECONDS = 8 * 60;
export const PERSON_MAX_SECONDS = 2 * 60 * 60;
export const PERSON_WEEKLY_CAP = 3;
export const PERSON_WINDOW_MS = 7 * 24 * 60 * 60 * 1000;
export const PERSON_PLAYLIST_END = 20;
export const PERSON_DESCRIPTION_LOOKUPS = 4;
export const PERSON_DEDUPE_DAYS = 3;

const CHANNEL_ID = /^UC[\w-]{22}$/;
const VIDEO_ID = /^[A-Za-z0-9_-]{11}$/;

export function etDay(iso) {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return '';
  return new Intl.DateTimeFormat('en-CA', {
    timeZone: 'America/New_York',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
  }).format(date);
}

function compactName(value) {
  return String(value || '').toLowerCase().replace(/[^a-z0-9]+/g, '');
}

function videoIdOk(value) {
  return VIDEO_ID.test(String(value || ''));
}

export function discoverPersonCommand(slug) {
  const safe = String(slug || '');
  if (!/^[a-z0-9-]{1,80}$/.test(safe)) {
    throw new Error('refusing to build a discovery command for an invalid slug');
  }
  return `node /opt/transcripts/bin/cli.mjs discover-person --slug ${safe}`;
}

export function assertPersonSource(source) {
  if (!source || source.type !== 'youtube_person') {
    throw new Error('not a person source');
  }
  if (!/^[a-z0-9-]{1,80}$/.test(String(source.slug || ''))) {
    throw new Error('invalid person slug');
  }
  const channels = Array.isArray(source.channels) ? source.channels : [];
  if (!channels.length) throw new Error('person source has no channels');
  for (const channel of channels) {
    if (!CHANNEL_ID.test(String(channel && channel.channel_id || ''))) {
      throw new Error('invalid channel id');
    }
  }
  if (!String(source.search || '').startsWith('ytsearchdate')) {
    throw new Error('person source is missing a yt-dlp search');
  }
  const reservedIds = (source.reserved || []).map((row) => row && row.id);
  for (const id of [...(source.backfill_ids || []), ...(source.skip_ids || []), ...reservedIds]) {
    if (!videoIdOk(id)) throw new Error('invalid video id');
  }
  return source;
}

export function entryFromYtDlp(entry) {
  if (!entry || typeof entry !== 'object') return null;
  const itemId = String(entry.id || '');
  if (!videoIdOk(itemId)) return null;
  const durationRaw = entry.duration == null || entry.duration === '' ? null : Number(entry.duration);
  const durationSeconds = durationRaw != null && Number.isFinite(durationRaw) && durationRaw > 0
    ? Math.round(durationRaw)
    : null;
  let publishedAt = null;
  const stamp = Number(entry.timestamp || entry.release_timestamp || 0);
  if (Number.isFinite(stamp) && stamp > 0) publishedAt = new Date(stamp * 1000).toISOString();
  const upload = String(entry.upload_date || '');
  if (!publishedAt && /^\d{8}$/.test(upload)) {
    publishedAt = `${upload.slice(0, 4)}-${upload.slice(4, 6)}-${upload.slice(6, 8)}T17:00:00.000Z`;
  }
  const webpage = entry.webpage_url || entry.url || '';
  const url = String(webpage).includes('watch?v=') || String(webpage).includes('/shorts/')
    ? String(webpage)
    : `https://www.youtube.com/watch?v=${itemId}`;
  const chapters = [];
  for (const chapter of Array.isArray(entry.chapters) ? entry.chapters : []) {
    const title = String((chapter && chapter.title) || chapter || '').trim();
    if (title) chapters.push(title);
  }
  return {
    itemId,
    title: String(entry.title || itemId),
    description: String(entry.description || ''),
    durationSeconds,
    channelId: String(entry.channel_id || entry.channelId || ''),
    channel: String(entry.channel || entry.uploader || entry.channel_name || ''),
    url,
    publishedAt,
    chapters,
  };
}

export function qualifyPersonVideo(video, source) {
  const rules = source || {};
  const minSeconds = Number(rules.min_seconds) || PERSON_MIN_SECONDS;
  const maxSeconds = Number(rules.max_seconds) || PERSON_MAX_SECONDS;
  const match = String(rules.match || 'Karsan').toLowerCase();
  const backfill = new Set(rules.backfill_ids || []);
  const skip = new Set(rules.skip_ids || []);
  if (!video || !videoIdOk(video.itemId)) return { keep: false, reason: 'invalid id' };
  if (skip.has(video.itemId)) return { keep: false, reason: 'already captured' };
  if (isYouTubeShortLink(video.url)) return { keep: false, reason: 'short' };
  const denied = (rules.deny_channel_names || []).map(compactName).filter(Boolean);
  const channelName = compactName(video.channel);
  if (channelName && denied.some((name) => channelName.includes(name))) {
    return { keep: false, reason: 'repost channel' };
  }
  if (/live trading/i.test(String(video.title || ''))) return { keep: false, reason: 'live trading' };
  const forced = backfill.has(video.itemId);
  const duration = video.durationSeconds == null ? null : Number(video.durationSeconds);
  if (!forced) {
    if (duration == null || !Number.isFinite(duration) || duration < minSeconds || duration > maxSeconds) {
      return { keep: false, reason: 'duration' };
    }
    const haystack = `${video.title || ''}\n${video.description || ''}`.toLowerCase();
    if (!haystack.includes(match)) return { keep: false, reason: 'name' };
  }
  return { keep: true, reason: forced ? 'backfill' : 'match' };
}

export function dedupeById(videos) {
  const map = new Map();
  for (const video of videos || []) {
    if (!video || !video.itemId) continue;
    const prev = map.get(video.itemId);
    if (!prev) {
      map.set(video.itemId, video);
      continue;
    }
    const chapters = [...(prev.chapters || [])];
    for (const title of video.chapters || []) {
      if (!chapters.includes(title)) chapters.push(title);
    }
    map.set(video.itemId, {
      itemId: video.itemId,
      title: video.title || prev.title,
      description: video.description || prev.description,
      durationSeconds: video.durationSeconds ?? prev.durationSeconds,
      channelId: video.channelId || prev.channelId,
      channel: video.channel || prev.channel,
      url: video.url || prev.url,
      publishedAt: video.publishedAt || prev.publishedAt,
      chapters,
    });
  }
  return [...map.values()];
}

function etDayIndex(iso) {
  const day = etDay(iso);
  if (!day) return null;
  const [year, month, date] = day.split('-').map(Number);
  return Math.floor(Date.UTC(year, month - 1, date) / 86400000);
}

function chapterKey(title) {
  return String(title || '').toLowerCase().replace(/[^a-z0-9]+/g, ' ').trim();
}

function chapterKeys(video) {
  const keys = [];
  for (const title of (video && video.chapters) || []) {
    const key = chapterKey(title);
    if (key.length >= 12) keys.push(key);
  }
  return keys;
}

function sameTastyliveAppearance(a, b) {
  const dayA = etDayIndex(a && a.publishedAt);
  const dayB = etDayIndex(b && b.publishedAt);
  if (dayA != null && dayB != null && Math.abs(dayA - dayB) <= PERSON_DEDUPE_DAYS) return true;
  const keys = new Set(chapterKeys(a));
  if (!keys.size) return false;
  return chapterKeys(b).some((key) => keys.has(key));
}

export function keepLongerSameAppearance(videos, channelId) {
  const target = String(channelId || '');
  const pool = [];
  const kept = [];
  for (const video of videos || []) {
    if (!video || video.channelId !== target) kept.push(video);
    else pool.push(video);
  }
  const parent = pool.map((_, index) => index);
  const find = (index) => {
    let cursor = index;
    while (parent[cursor] !== cursor) {
      parent[cursor] = parent[parent[cursor]];
      cursor = parent[cursor];
    }
    return cursor;
  };
  for (let i = 0; i < pool.length; i += 1) {
    for (let j = i + 1; j < pool.length; j += 1) {
      if (!sameTastyliveAppearance(pool[i], pool[j])) continue;
      const left = find(i);
      const right = find(j);
      if (left !== right) parent[right] = left;
    }
  }
  const groups = new Map();
  for (let i = 0; i < pool.length; i += 1) {
    const root = find(i);
    const list = groups.get(root) || [];
    list.push(pool[i]);
    groups.set(root, list);
  }
  for (const list of groups.values()) {
    list.sort((a, b) => Number(b.durationSeconds || 0) - Number(a.durationSeconds || 0));
    kept.push(list[0]);
  }
  return kept;
}

export function assemblePersonVideos(videos, source) {
  const qualified = [];
  for (const video of videos || []) {
    if (qualifyPersonVideo(video, source).keep) qualified.push(video);
  }
  const unique = dedupeById(qualified);
  return keepLongerSameAppearance(unique, source && source.dedupe_channel_id);
}

export function applyPersonCap(videos, { recentSaved = 0, cap = PERSON_WEEKLY_CAP, backfillIds = [], now = new Date() } = {}) {
  const backfill = new Set(backfillIds || []);
  const windowStart = (now instanceof Date ? now.getTime() : Date.parse(now)) - PERSON_WINDOW_MS;
  const backfillTake = [];
  const inWindow = [];
  for (const video of videos || []) {
    if (backfill.has(video.itemId)) {
      backfillTake.push(video);
      continue;
    }
    const published = Date.parse(video && video.publishedAt || '');
    if (!video?.publishedAt || Number.isNaN(published)) continue;
    if (published >= windowStart) inWindow.push(video);
  }
  inWindow.sort((a, b) => Date.parse(b.publishedAt || 0) - Date.parse(a.publishedAt || 0));
  const slots = Math.max(0, (Number(cap) || PERSON_WEEKLY_CAP) - (Number(recentSaved) || 0));
  return {
    take: [...backfillTake, ...inWindow.slice(0, slots)],
    skipped: inWindow.slice(slots),
  };
}

export function reservedInWindow(source, savedIds, now = new Date()) {
  const saved = new Set(savedIds || []);
  const windowStart = (now instanceof Date ? now.getTime() : Date.parse(now)) - PERSON_WINDOW_MS;
  let extra = 0;
  for (const row of (source && source.reserved) || []) {
    if (!row || saved.has(row.id)) continue;
    const published = Date.parse(row.published_at || '');
    if (!Number.isNaN(published) && published >= windowStart) extra += 1;
  }
  return extra;
}

export function collectPersonCandidates(context, videos, savedIds, recentSaved, now = new Date()) {
  const source = (context && context.source) || {};
  const fresh = dropAlreadySaved(videos, savedIds);
  const capped = applyPersonCap(fresh, {
    recentSaved: (Number(recentSaved) || 0) + reservedInWindow(source, savedIds, now),
    cap: Number(source.weekly_cap) || PERSON_WEEKLY_CAP,
    backfillIds: source.backfill_ids || [],
    now,
  });
  const base = (video) => ({
    ...video,
    slug: source.slug,
    type: 'youtube_person',
    nativeOnly: true,
    runId: context && context.runId,
    primary: context && context.primary,
    secondary: context && context.secondary,
    attempts: [],
    credits: 0,
  });
  return {
    items: [
      ...capped.take.map((video) => ({ ...base(video), decided: false })),
      ...capped.skipped.map((video) => ({
        ...base(video),
        decided: true,
        persist: true,
        status: 'skipped_cap',
        error: 'skipped_cap',
      })),
    ],
    failures: (context && context.failures) || [],
  };
}
