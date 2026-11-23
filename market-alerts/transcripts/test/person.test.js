import { readFileSync } from 'node:fs';
import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import {
  applyPersonCap,
  assemblePersonVideos,
  assertPersonSource,
  collectPersonCandidates,
  discoverPersonCommand,
  qualifyPersonVideo,
} from '../lib/person.js';
import {
  applyProviderResult,
  isNoNativeCaptions,
  personLedgerQuery,
  prepareSave,
  providerRequestUrl,
  summarizeRun,
} from '../lib/run.js';

const source = JSON.parse(readFileSync(new URL('../sources.json', import.meta.url), 'utf8'))
  .find((item) => item.slug === 'cem-karsan');

function video(overrides) {
  return {
    itemId: 'aaaaaaaaaaa',
    title: 'Cem Karsan on volatility',
    description: '',
    durationSeconds: 22 * 60,
    channelId: 'UCeyqw1Ns_cnhSJh5XvXPWgw',
    channel: 'Monetary Matters',
    url: 'https://www.youtube.com/watch?v=aaaaaaaaaaa',
    publishedAt: '2026-11-20T17:00:00.000Z',
    ...overrides,
  };
}

describe('cem-karsan person source', () => {
  it('watches the appearance channels and the search backstop', () => {
    assertPersonSource(source);
    assert.equal(source.type, 'youtube_person');
    assert.deepEqual(source.channels.map((channel) => channel.channel_id), [
      'UCLJiSMXJ9K-1AOTqIqdXJgQ',
      'UCt-_RaV_mFlyXDmhYnIm0Ug',
      'UCGXWKlq1Oxr3ddEtmKhAkPg',
      'UCjqe6xtZYTfvA4pHs0HgJsQ',
      'UCeyqw1Ns_cnhSJh5XvXPWgw',
      'UChrx0LQWgRhTuVqUXEbM6Cg',
      'UC7dVLI5HxFZ6CEKA7rHhzoQ',
      'UCkrwgzhIBKccuDsi_SvZtnQ',
    ]);
    assert.equal(source.search, 'ytsearchdate20:Cem Karsan');
    assert.deepEqual(source.backfill_ids, ['ytXZBUIrd2Q', 'VUIv4gAsYqA', 'jOX1pz6Cvh8']);
    assert.deepEqual(source.skip_ids, ['xFBNhDRkC6M']);
    assert.equal(discoverPersonCommand('cem-karsan'), 'node /opt/transcripts/bin/cli.mjs discover-person --slug cem-karsan');
    assert.throws(() => discoverPersonCommand('cem karsan'), /invalid slug/);
  });

  it('keeps a video only when the name, duration, and title all qualify', () => {
    assert.equal(qualifyPersonVideo(video(), source).keep, true);
    assert.equal(qualifyPersonVideo(video({
      title: 'Weekly rundown',
      description: 'This week with Cem Karsan.',
    }), source).keep, true);
    assert.equal(qualifyPersonVideo(video({ title: 'No guest here', description: '' }), source).reason, 'name');
    assert.equal(qualifyPersonVideo(video({ durationSeconds: 7 * 60 }), source).reason, 'duration');
    assert.equal(qualifyPersonVideo(video({ durationSeconds: 2 * 60 * 60 + 1 }), source).reason, 'duration');
    assert.equal(qualifyPersonVideo(video({ durationSeconds: 8 * 60 }), source).keep, true);
    assert.equal(qualifyPersonVideo(video({ durationSeconds: 2 * 60 * 60 }), source).keep, true);
    assert.equal(qualifyPersonVideo(video({ title: 'Cem Karsan Live Trading' }), source).reason, 'live trading');
    assert.equal(qualifyPersonVideo(video({
      url: 'https://www.youtube.com/shorts/aaaaaaaaaaa',
    }), source).reason, 'short');
    assert.equal(qualifyPersonVideo(video({ channel: 'Link Zag Clips' }), source).reason, 'repost channel');
    assert.equal(qualifyPersonVideo(video({ itemId: 'xFBNhDRkC6M' }), source).reason, 'already captured');
    assert.equal(qualifyPersonVideo(video({
      itemId: 'ytXZBUIrd2Q',
      title: 'Why It May Take a Crisis to Change the System',
      description: '',
      durationSeconds: 64 * 60,
    }), source).reason, 'backfill');
  });

  it('keeps the longer tastylive video when a cut lands within 3 days or shares a chapter', () => {
    const tastylive = 'UCLJiSMXJ9K-1AOTqIqdXJgQ';
    const kept = assemblePersonVideos([
      video({
        itemId: 'cutcutcut11',
        channelId: tastylive,
        channel: 'tastylive',
        durationSeconds: 12 * 60,
        publishedAt: '2026-11-18T15:00:00.000Z',
      }),
      video({
        itemId: 'fullfull111',
        channelId: tastylive,
        channel: 'tastylive',
        title: 'Cem Karsan full show',
        durationSeconds: 48 * 60,
        publishedAt: '2026-11-18T18:00:00.000Z',
      }),
      video({
        itemId: 'latercut111',
        channelId: tastylive,
        channel: 'tastylive',
        durationSeconds: 20 * 60,
        publishedAt: '2026-11-20T15:00:00.000Z',
      }),
      video({
        itemId: 'otherweek11',
        channelId: tastylive,
        channel: 'tastylive',
        durationSeconds: 22 * 60,
        publishedAt: '2026-11-25T15:00:00.000Z',
      }),
      video({
        itemId: 'chapterlong',
        channelId: tastylive,
        channel: 'tastylive',
        durationSeconds: 55 * 60,
        publishedAt: '2026-11-02T15:00:00.000Z',
        chapters: ["This week's expiration"],
      }),
      video({
        itemId: 'chaptercut1',
        channelId: tastylive,
        channel: 'tastylive',
        durationSeconds: 14 * 60,
        publishedAt: '2026-11-09T15:00:00.000Z',
        chapters: ["This week's expiration"],
      }),
    ], source);
    assert.deepEqual(kept.map((item) => item.itemId).sort(), ['chapterlong', 'fullfull111', 'otherweek11']);
  });

  it('caps the rolling week at 3 newest and still backfills older videos', () => {
    const now = new Date('2026-11-22T16:00:00.000Z');
    const candidates = [
      video({ itemId: 'newest11111', publishedAt: '2026-11-21T17:00:00.000Z' }),
      video({ itemId: 'midmidmid11', publishedAt: '2026-11-19T17:00:00.000Z' }),
      video({ itemId: 'oldoldold11', publishedAt: '2026-11-17T17:00:00.000Z' }),
      video({ itemId: 'ytXZBUIrd2Q', title: 'Crisis', publishedAt: '2026-11-07T17:00:00.000Z', durationSeconds: 64 * 60 }),
      video({ itemId: 'VUIv4gAsYqA', title: 'Monetary', publishedAt: '2026-11-09T17:00:00.000Z', durationSeconds: 65 * 60 }),
      video({ itemId: 'jOX1pz6Cvh8', title: 'SRP', publishedAt: '2026-11-19T18:00:00.000Z', durationSeconds: 62 * 60 }),
    ];
    const capped = applyPersonCap(candidates, {
      recentSaved: 1,
      cap: 3,
      backfillIds: source.backfill_ids,
      now,
    });
    assert.deepEqual(capped.take.map((item) => item.itemId), [
      'ytXZBUIrd2Q',
      'VUIv4gAsYqA',
      'jOX1pz6Cvh8',
      'newest11111',
      'midmidmid11',
    ]);
    assert.deepEqual(capped.skipped.map((item) => item.itemId), ['oldoldold11']);
    const undated = applyPersonCap(
      [video({ itemId: 'nodatenodate', publishedAt: null, title: 'Cem Karsan undated' })],
      { recentSaved: 0, cap: 3, backfillIds: [], now },
    );
    assert.deepEqual(undated.take, []);
    assert.deepEqual(undated.skipped, []);

    const collected = collectPersonCandidates(
      { source, runId: 'run', primary: 'supadata', secondary: 'transcriptapi' },
      candidates,
      [],
      0,
      now,
    );
    const skipped = collected.items.find((item) => item.status === 'skipped_cap');
    assert.equal(skipped.itemId, 'oldoldold11');
    assert.equal(skipped.decided, true);
    assert.equal(collected.items.filter((item) => item.itemId === 'xFBNhDRkC6M').length, 0);
    const summary = summarizeRun({
      outcomes: collected.items.map((item) => ({
        status: item.status || 'saved',
        itemId: item.itemId,
        slug: 'cem-karsan',
        title: item.title,
        credits: 0,
      })),
    });
    assert.equal(summary.dm, '');
    assert.match(summary.skippedCapNote, /^skipped_cap: /);
    assert.match(personLedgerQuery('cem-karsan', ['oldoldold11']), /skipped_cap/);
    assert.match(personLedgerQuery('cem-karsan', ['oldoldold11']), /interval '7 days'/);
  });

  it('uses native captions only and pages when Supadata bills more than one credit', () => {
    assert.match(providerRequestUrl('supadata', 'https://www.youtube.com/watch?v=ytXZBUIrd2Q'), /mode=native/);
    assert.equal(isNoNativeCaptions({
      provider: 'supadata',
      statusCode: 206,
      body: { error: 'transcript-unavailable' },
    }), true);
    assert.equal(isNoNativeCaptions({ provider: 'supadata', statusCode: 429, body: { error: 'limit-exceeded' } }), false);

    const missed = applyProviderResult(
      { attempts: [], credits: 0, nativeOnly: true, slug: 'cem-karsan' },
      {
        which: 'provider_primary',
        provider: 'supadata',
        statusCode: 206,
        body: { error: 'transcript-unavailable' },
        headers: { 'x-billable-requests': '1' },
      },
    );
    assert.equal(missed.status, 'no_native_captions');
    assert.equal(missed.needsAnother, false);
    assert.equal(missed.credits, 1);

    const billed = applyProviderResult(
      {
        attempts: [],
        credits: 0,
        nativeOnly: true,
        slug: 'cem-karsan',
        itemId: 'ytXZBUIrd2Q',
        title: 'Show',
        url: 'https://www.youtube.com/watch?v=ytXZBUIrd2Q',
        publishedAt: '2026-11-07T17:00:00.000Z',
        durationSeconds: 120,
        folderId: 'folder',
      },
      {
        which: 'provider_primary',
        provider: 'supadata',
        statusCode: 200,
        body: { content: [{ text: 'generated', offset: 0, duration: 1000, lang: 'en' }], lang: 'en' },
        headers: { 'x-billable-requests': '2' },
      },
    );
    assert.equal(billed.overspend, true);
    assert.match(billed.text, /generated/);
    assert.equal(billed.needsAnother, false);
    assert.equal(billed.status, undefined);
    const prepared = prepareSave(billed);
    assert.equal(prepared.status, 'pending_drive');
    assert.match(prepared.docBody, /generated/);
    const summary = summarizeRun({
      outcomes: [{ status: 'saved', overspend: true, slug: 'cem-karsan', title: 'Show', credits: 2, itemId: 'ytXZBUIrd2Q' }],
    });
    assert.equal(summary.ok, true);
    assert.equal(summary.dm, '');
    assert.equal(summary.overspendDm, 'SUPADATA OVERSPEND');
    assert.equal(summary.credits, 2);
  });
});
