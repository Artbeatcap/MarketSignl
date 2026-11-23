#!/usr/bin/env node
import { execFileSync } from 'node:child_process';
import { readdirSync, readFileSync } from 'node:fs';
import { argv, exit } from 'node:process';
import { fileURLToPath } from 'node:url';
import https from 'node:https';
import { vttToPlainText } from '../lib/vtt.js';
import {
  parseDiscoveryLines,
  publishInstantFromWatch,
  selectDiscoveredVideos,
} from '../lib/run.js';
import {
  PERSON_DESCRIPTION_LOOKUPS,
  PERSON_PLAYLIST_END,
  assemblePersonVideos,
  assertPersonSource,
  entryFromYtDlp,
  qualifyPersonVideo,
} from '../lib/person.js';

const command = argv[2];

function flag(name) {
  const index = argv.indexOf(name);
  return index === -1 ? '' : argv[index + 1] || '';
}

function sourcesPath() {
  return fileURLToPath(new URL('../sources.json', import.meta.url));
}

function loadSources() {
  return JSON.parse(readFileSync(sourcesPath(), 'utf8'));
}

function readSources() {
  process.stdout.write(readFileSync(sourcesPath(), 'utf8'));
}

function parseYtDlpJson(stdout) {
  const text = String(stdout || '').trim();
  const start = text.indexOf('{');
  const end = text.lastIndexOf('}');
  if (start === -1 || end <= start) throw new Error('yt-dlp returned no JSON');
  return JSON.parse(text.slice(start, end + 1));
}

function runYtDlp(args) {
  try {
    const stdout = execFileSync('yt-dlp', ['--no-update', '--no-warnings', ...args], {
      encoding: 'utf8',
      maxBuffer: 8 * 1024 * 1024,
      timeout: 90000,
    });
    return { ok: true, json: parseYtDlpJson(stdout) };
  } catch (error) {
    const stderr = error && error.stderr ? String(error.stderr) : '';
    const line = stderr.split(/\r?\n/).map((part) => part.trim()).find((part) => part.startsWith('ERROR:'))
      || (error && error.message)
      || 'yt-dlp failed';
    return { ok: false, error: line };
  }
}

function videoJson(videoId) {
  return runYtDlp(['--skip-download', '-J', `https://www.youtube.com/watch?v=${videoId}`]);
}

function listingEntries(json) {
  if (!json || typeof json !== 'object') return [];
  if (Array.isArray(json.entries)) return json.entries.filter(Boolean);
  if (json.id) return [json];
  return [];
}

function needsEnrichment(video, source) {
  const decision = qualifyPersonVideo(video, source);
  if (decision.keep) return false;
  if (decision.reason !== 'name' && decision.reason !== 'duration') return false;
  if (decision.reason === 'duration' && video.durationSeconds != null) return false;
  return true;
}

async function discoverPerson() {
  const slug = flag('--slug');
  const sources = loadSources();
  const source = sources.find((item) => item && item.slug === slug && item.type === 'youtube_person');
  if (!source) {
    process.stdout.write(JSON.stringify({ ok: false, videos: [], error: `no person source ${slug}` }));
    return;
  }
  assertPersonSource(source);
  const warnings = [];
  const found = [];
  const skip = new Set(source.skip_ids || []);
  const backfill = (source.backfill_ids || []).filter((id) => !skip.has(id));

  for (const channel of source.channels) {
    const url = `https://www.youtube.com/channel/${channel.channel_id}/videos`;
    const listed = runYtDlp(['--flat-playlist', '--playlist-end', String(PERSON_PLAYLIST_END), '-J', url]);
    if (!listed.ok) {
      warnings.push(`${channel.name || channel.channel_id}: ${listed.error}`);
      continue;
    }
    const pending = [];
    for (const entry of listingEntries(listed.json)) {
      const video = entryFromYtDlp(entry);
      if (!video || skip.has(video.itemId)) continue;
      if (!video.channelId) video.channelId = channel.channel_id;
      if (!video.channel) video.channel = channel.name || '';
      if (qualifyPersonVideo(video, source).keep) found.push(video);
      else if (needsEnrichment(video, source)) pending.push(video);
    }
    for (const video of pending.slice(0, PERSON_DESCRIPTION_LOOKUPS)) {
      const full = videoJson(video.itemId);
      if (!full.ok) {
        warnings.push(`${video.itemId}: ${full.error}`);
        continue;
      }
      const enriched = entryFromYtDlp(full.json);
      if (enriched) found.push({ ...video, ...enriched, channelId: enriched.channelId || video.channelId });
    }
  }

  const search = runYtDlp(['--flat-playlist', '--playlist-end', '20', '-J', source.search]);
  if (!search.ok) warnings.push(`search: ${search.error}`);
  else {
    let searchLookups = 0;
    for (const entry of listingEntries(search.json)) {
      const video = entryFromYtDlp(entry);
      if (!video || skip.has(video.itemId)) continue;
      if (qualifyPersonVideo(video, source).keep) found.push(video);
      else if (needsEnrichment(video, source) && searchLookups < PERSON_DESCRIPTION_LOOKUPS) {
        searchLookups += 1;
        const full = videoJson(video.itemId);
        if (!full.ok) {
          warnings.push(`${video.itemId}: ${full.error}`);
          continue;
        }
        const enriched = entryFromYtDlp(full.json);
        if (enriched) found.push(enriched);
      }
    }
  }

  for (const videoId of backfill) {
    const full = videoJson(videoId);
    if (!full.ok) {
      warnings.push(`backfill ${videoId}: ${full.error}`);
      continue;
    }
    const video = entryFromYtDlp(full.json);
    if (video) found.push(video);
  }

  const attempts = source.channels.length + 1 + backfill.length;
  if (!found.length && warnings.length >= attempts) {
    process.stdout.write(JSON.stringify({
      ok: false,
      videos: [],
      error: warnings[0] || 'discovery failed',
    }));
    return;
  }

  let videos = assemblePersonVideos(found, source);
  for (const video of videos) {
    if (video.publishedAt) continue;
    try {
      const html = await fetchText(`https://www.youtube.com/watch?v=${video.itemId}`);
      video.publishedAt = publishInstantFromWatch(html);
    } catch {
      video.publishedAt = null;
    }
  }
  videos = assemblePersonVideos(videos, source);
  process.stdout.write(JSON.stringify({ ok: true, videos, warnings }));
}

function ytdlpResult() {
  const dir = flag('--dir');
  const videoId = flag('--id');
  let names = [];
  try {
    names = readdirSync(dir);
  } catch (error) {
    process.stdout.write(JSON.stringify({
      ok: false,
      text: '',
      chars: 0,
      error: `yt-dlp output dir missing: ${error.message}`,
    }));
    return;
  }
  const vtts = names.filter((name) => name.endsWith('.vtt'));
  const preferred = vtts.find((name) => name.includes('.en.')) || vtts[0];
  let stderr = '';
  try {
    stderr = readFileSync(`${dir}/stderr.txt`, 'utf8');
  } catch {
    stderr = '';
  }
  if (!preferred) {
    process.stdout.write(JSON.stringify({
      ok: false,
      text: '',
      chars: 0,
      error: stderr.trim() || 'yt-dlp wrote no VTT',
    }));
    return;
  }
  const text = vttToPlainText(readFileSync(`${dir}/${preferred}`, 'utf8'));
  const ok = Boolean(text.trim());
  process.stdout.write(JSON.stringify({
    ok,
    text,
    chars: text.length,
    error: ok ? null : (stderr.trim() || 'empty transcript'),
    videoId,
    file: preferred,
  }));
}

function fetchText(url) {
  return new Promise((resolve, reject) => {
    const request = https.get(url, {
      headers: { 'User-Agent': 'chartsignl-transcripts', 'Accept-Language': 'en-US,en;q=0.9' },
    }, (res) => {
      const chunks = [];
      res.on('data', (chunk) => chunks.push(chunk));
      res.on('end', () => resolve(Buffer.concat(chunks).toString('utf8')));
    });
    request.setTimeout(20000, () => {
      request.destroy(new Error('watch page timeout'));
    });
    request.on('error', reject);
  });
}

async function discoverResult() {
  const dir = flag('--dir');
  let exitCode = 1;
  let stderr = '';
  let list = '';
  try {
    exitCode = Number(readFileSync(`${dir}/exit`, 'utf8').trim());
    if (!Number.isFinite(exitCode)) exitCode = 1;
  } catch {
    exitCode = 1;
  }
  try { stderr = readFileSync(`${dir}/err.txt`, 'utf8'); } catch { stderr = ''; }
  try { list = readFileSync(`${dir}/list.txt`, 'utf8'); } catch { list = ''; }
  const errorLine = stderr.split(/\r?\n/).map((line) => line.trim()).find((line) => line.startsWith('ERROR:')) || stderr.trim().split(/\r?\n/).find(Boolean) || '';
  if (exitCode !== 0) {
    process.stdout.write(JSON.stringify({ ok: false, videos: [], error: errorLine || `yt-dlp exited ${exitCode}` }));
    return;
  }
  const found = parseDiscoveryLines(list);
  if (!found.length) {
    process.stdout.write(JSON.stringify({ ok: false, videos: [], error: 'zero videos' }));
    return;
  }
  const videos = selectDiscoveredVideos(found);
  for (const video of videos) {
    try {
      const html = await fetchText(`https://www.youtube.com/watch?v=${video.itemId}`);
      video.publishedAt = publishInstantFromWatch(html);
    } catch {
      video.publishedAt = null;
    }
  }
  process.stdout.write(JSON.stringify({ ok: true, videos }));
}

if (command === 'read-sources') {
  readSources();
} else if (command === 'ytdlp-result') {
  ytdlpResult();
} else if (command === 'discover-result') {
  discoverResult().catch((error) => {
    process.stdout.write(JSON.stringify({ ok: false, videos: [], error: error.message }));
    exit(1);
  });
} else if (command === 'discover-person') {
  discoverPerson().catch((error) => {
    process.stdout.write(JSON.stringify({ ok: false, videos: [], error: error.message }));
    exit(1);
  });
} else {
  process.stderr.write('usage: cli.mjs read-sources | ytdlp-result --dir DIR --id VIDEO_ID | discover-result --dir DIR | discover-person --slug SLUG\n');
  exit(1);
}
