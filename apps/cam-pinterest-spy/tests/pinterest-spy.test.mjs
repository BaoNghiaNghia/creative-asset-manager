/* Comprehensive Automated Test Suite for CAM Pinterest Spy (MV3 + Node 24 SQLite + 5 Lanes). */
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import http from 'node:http';
import os from 'node:os';
import path from 'node:path';
import { DatabaseSync } from 'node:sqlite';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import vm from 'node:vm';

import { buildIcons } from '../scripts/build-icons.mjs';
import { createCapStackFeedbackFilter, visuallyNearDuplicate } from '../src/lanes/cap-stack-filter.mjs';
import {
  computeDeepDiveMaxDepth,
  keywordMetadataPrefilterReason,
  marketOpportunityScore,
  mergeOcrFragmentVariants
} from '../src/lanes/keyword-lane.mjs';
import { seasonalClaimQueries, taskSearchQueries } from '../src/lanes/review-lane.mjs';
import { importLegacyScanPinterest } from '../src/legacy-history-import.mjs';
import {
  CLIENT_VERSION,
  pinHistoryKey,
  pinimgAssetKey,
  pinimgRenditionScore,
  qualitySearchQuery,
  syntheticMetadataReason,
  trustedSpyOrigin
} from '../src/pinterest-utils.mjs';
import { createPinterestSpyServer } from '../src/server.mjs';
import { loadSpyConfig } from '../src/config.mjs';
import { createPinterestSpyDb } from '../src/spy-db.mjs';
import { createTrademarkScreener } from '../src/trademark-screen.mjs';

const PROJECT_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');

test('1. Manifest V3, Icons & Extension JavaScript syntax verification', () => {
  buildIcons();
  const manifestPath = path.join(PROJECT_ROOT, 'extension', 'manifest.json');
  const manifest = JSON.parse(fs.readFileSync(manifestPath, 'utf8'));

  assert.equal(manifest.manifest_version, 3);
  assert.ok(manifest.permissions.includes('declarativeNetRequest'));
  assert.ok(manifest.permissions.includes('sidePanel'));

  // Verify PNG icons exist with valid 8-byte PNG header
  for (const size of ['16', '32', '48', '128']) {
    const iconFile = path.join(PROJECT_ROOT, 'extension', manifest.icons[size]);
    assert.ok(fs.existsSync(iconFile), `Missing icon ${iconFile}`);
    const bytes = fs.readFileSync(iconFile);
    assert.deepEqual([...bytes.subarray(0, 8)], [137, 80, 78, 71, 13, 10, 26, 10]);
  }

  // Syntax-check every extension JS file via V8 vm.Script
  const jsFiles = [
    'background.js',
    'auto-pinterest-runtime.js',
    'pinterest-gate.js',
    'pinterest-dom.js',
    'pinterest-detail.js',
    'pin-overlay.js',
    'right-dock.js',
    'sidepanel.js',
    'diagnostics.js'
  ];
  for (const f of jsFiles) {
    const full = path.join(PROJECT_ROOT, 'extension', f);
    assert.ok(fs.existsSync(full), `Missing extension script ${f}`);
    const code = fs.readFileSync(full, 'utf8');
    assert.doesNotThrow(() => new vm.Script(code, { filename: f }), `Syntax error in ${f}`);
  }
});

test('2. CAM Backend client_version compatibility & Pinterest URL/rendition helpers', () => {
  // Exact regex from apps/api/app/modules/realistic_review_ugc/scout_automation.py L189
  const camVersionRe = /^rrugc-scout-v([0-9]+)(?:[-+._][a-z0-9._-]+)?$/;
  const match = camVersionRe.exec(CLIENT_VERSION.toLowerCase());
  assert.ok(match, 'CLIENT_VERSION must match CAM scout_client_version_number regex');
  assert.ok(Number(match[1]) >= 66, 'CLIENT_VERSION integer must be >= 66 (>= v44 gate)');

  assert.equal(
    pinHistoryKey('https://in.pinterest.com/pin/123456789012345/?utm_source=foo'),
    'https://www.pinterest.com/pin/123456789012345/'
  );
  assert.equal(
    pinimgAssetKey('https://i.pinimg.com/originals/ab/cd/ef/abcdef123.jpg'),
    'ab/cd/ef/abcdef123.jpg'
  );
  assert.equal(
    pinimgAssetKey('https://i.pinimg.com/736x/ab/cd/ef/abcdef123.jpg'),
    'ab/cd/ef/abcdef123.jpg'
  );
  assert.ok(
    pinimgRenditionScore('https://i.pinimg.com/originals/a/b/c.jpg') >
      pinimgRenditionScore('https://i.pinimg.com/736x/a/b/c.jpg')
  );
  assert.ok(
    syntheticMetadataReason({ alt_text: 'Cool Midjourney AI generated trucker cap' }) !== null
  );
  assert.equal(syntheticMetadataReason({ alt_text: 'Woman wearing embroidered trucker hat' }), null);
  assert.match(qualitySearchQuery('funny dog mom hat'), /candid lifestyle photo$/);
  assert.equal(
    trustedSpyOrigin('chrome-extension://pinnmklpgjnnpjkoiefhbeonjcjoefkh', 4337, 'pinnmklpgjnnpjkoiefhbeonjcjoefkh'),
    true
  );
  assert.equal(trustedSpyOrigin('https://evil.example.com', 4337), false);
});

test('3. Lane algorithms: Seasonal/Bandit Review, Stage 0 OCR/Deep-Dive, & CapStack dHash', () => {
  // 3a. Seasonal contract priority
  const seasonalTask = {
    source_plan_id: 'plan-1',
    search_queries: ['q1', 'q2', 'q3', 'q4', 'q5'],
    source_context: {
      seasonal_search: {
        version: 'source-season-v1',
        season: 'winter',
        priority_queries: ['q4', 'q2', 'q1', 'q3']
      }
    }
  };
  assert.deepEqual(seasonalClaimQueries(seasonalTask), ['q4', 'q2', 'q1', 'q3']);

  // 3b. 5-cluster bandit ranking favors person/selfie over product-only
  const banditQueries = taskSearchQueries({
    source_plan_id: 'plan-2',
    source_context: {
      search_clusters: {
        selfie_wearing_hat: ['woman selfie wearing trucker hat'],
        hand_holding_hat: ['trucker hat held in hand front view']
      }
    }
  });
  assert.equal(banditQueries[0], 'woman selfie wearing trucker hat');

  // 3c. Keyword Stage 0 metadata prefilter & OCR fragment merge
  assert.equal(
    keywordMetadataPrefilterReason({ alt_text: 'Funny Cricut SVG file digital download' }),
    'explicit_non_hat_or_digital_download'
  );
  assert.equal(
    keywordMetadataPrefilterReason({ alt_text: 'Funny trucker hat SVG style print' }),
    null // Hat-protected!
  );
  assert.deepEqual(
    mergeOcrFragmentVariants(['PUT IT ON', 'PUT IT ON MY HUSBANDS TAB', 'HUSBANDS TAB']),
    ['PUT IT ON MY HUSBANDS TAB']
  );

  // 3d. Market Opportunity & Deep-Dive Depth 3 vs 4
  const { marketScore } = marketOpportunityScore(
    [{ keyword: 'put it on my husbands tab', search_volume: 2400, competition: 'LOW' }],
    0.88
  );
  assert.ok(marketScore >= 62);
  assert.equal(
    computeDeepDiveMaxDepth({ marketOpportunity: true, priorityScore: 0.88, quoteCount: 1 }),
    4
  );
  assert.equal(
    computeDeepDiveMaxDepth({ marketOpportunity: false, priorityScore: 0.85, quoteCount: 1 }),
    3
  );

  // 3e. Cap Stack perceptual dHash + RGB & caption Jaccard
  assert.equal(
    visuallyNearDuplicate(
      { dhashHex: 'f0f0f0f0f0f0f0f0', rgb: [120, 100, 90] },
      { dhashHex: 'f0f0f0f0f0f0f0f3', rgb: [125, 105, 95] } // Hamming=2, dRGB=15
    ),
    true
  );
  assert.equal(
    visuallyNearDuplicate(
      { dhashHex: 'f0f0f0f0f0f0f0f0', rgb: [120, 100, 90] },
      { dhashHex: 'f0f0f0f0f0f0f0f0', rgb: [210, 100, 90] } // Same shape, different hat color (dRGB=90 > 75)
    ),
    false
  );
  const capFilter = createCapStackFeedbackFilter([
    {
      pin_url: 'https://www.pinterest.com/pin/111222333/',
      image_url: 'https://i.pinimg.com/736x/aa/bb/cc.jpg',
      alt_text: 'Vintage corduroy coastal western embroidered caps'
    }
  ]);
  assert.equal(
    capFilter.quicklyRejected({
      pin_url: 'https://www.pinterest.com/pin/999888777/',
      image_url: 'https://i.pinimg.com/736x/dd/ee/ff.jpg',
      alt_text: 'Vintage corduroy coastal western caps'
    }),
    true
  );
});

test('4. SQLite CAS Checkpoints & Legacy scan_pinterest History Migration', () => {
  const tmpRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'cam-pinspy-db-'));
  const spyDb = createPinterestSpyDb(tmpRoot);
  try {
    // CAS Revision test
    const s1 = spyDb.saveSessionCheckpoint({ id: 'sess-1', status: 'running', activeLane: 'review' });
    assert.equal(s1.revision, 1);
    const s2 = spyDb.saveSessionCheckpoint({
      id: 'sess-1',
      expectedRevision: 1,
      status: 'running',
      activeLane: 'keyword'
    });
    assert.equal(s2.revision, 2);
    assert.throws(
      () =>
        spyDb.saveSessionCheckpoint({
          id: 'sess-1',
          expectedRevision: 1,
          status: 'paused'
        }),
      /Checkpoint revision conflict/
    );

    // Mock legacy scan_pinterest directory from Machine 2
    const legacyDir = path.join(tmpRoot, 'mock_scan_pinterest');
    fs.mkdirSync(path.join(legacyDir, 'pinterest-profile'), { recursive: true });
    fs.mkdirSync(path.join(legacyDir, 'pinterest-profile-keyword'), { recursive: true });

    fs.writeFileSync(
      path.join(legacyDir, 'scout.local.env'),
      [
        'RRUGC_BASE_URL=https://creative-assets.ddns.net',
        'RRUGC_AGENT_ID=agent-gator-123',
        'RRUGC_SCOUT_TOKEN=secret-gator-token-xyz',
        'RRUGC_TIKTOKSHOP_AGENT_ID=agent-tts-456',
        'RRUGC_TIKTOKSHOP_SCOUT_TOKEN=secret-tts-token-abc',
        'RRUGC_MACHINE_LABEL=DESKTOP-KLNUCK8'
      ].join('\n'),
      'utf8'
    );

    fs.writeFileSync(
      path.join(legacyDir, 'pinterest-profile', 'pinterest-scout-history.json'),
      JSON.stringify({
        version: 2,
        campaigns: {
          'camp-01': {
            seen_pins: ['https://www.pinterest.com/pin/100001/', 'https://www.pinterest.com/pin/100002/'],
            seen_assets: ['11/22/asset1.jpg', '11/22/asset2.jpg'],
            expanded_related_seeds: ['https://www.pinterest.com/pin/100001/']
          }
        }
      }),
      'utf8'
    );

    fs.writeFileSync(
      path.join(legacyDir, 'pinterest-profile-keyword', 'keyword-scout-history.json'),
      JSON.stringify({
        version: 3,
        seen_pins: ['https://www.pinterest.com/pin/200001/'],
        seen_assets: ['33/44/kw1.jpg'],
        expanded_pins: ['https://www.pinterest.com/pin/200001/'],
        deep_expanded_pins: ['https://www.pinterest.com/pin/200009/'],
        seen_quotes: ['Bad Day To Be A Cold Beer'],
        pending_quotes: ['mama needs coffee']
      }),
      'utf8'
    );

    const report = importLegacyScanPinterest({ root: tmpRoot, spyDb, sourceDir: legacyDir });
    assert.equal(report.ok, true);
    assert.equal(report.envImported, true);
    assert.equal(report.campaignPinsImported, 2);
    assert.equal(report.keywordPinsImported, 1);
    assert.equal(report.quotesVerifiedImported, 1);
    assert.equal(report.quotesPendingImported, 1);

    assert.equal(
      spyDb.isPinOrAssetSeen('campaign', 'camp-01', 'https://www.pinterest.com/pin/999999/', 'https://i.pinimg.com/originals/11/22/asset2.jpg'),
      true
    );
    assert.equal(spyDb.isQuoteKnown('bad day to be a cold beer'), true);
  } finally {
    spyDb.close();
    fs.rmSync(tmpRoot, { recursive: true, force: true });
  }
});

test('5. End-to-End Server Integration: Security Fence, Multi-Lane Relay, 502 Fallback, USPTO TM & CSV', async () => {
  process.env.CAM_ALLOW_INSECURE_TEST_MOCK = '1';
  const tmpRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'cam-pinspy-e2e-'));

  // Create a synthetic local USPTO Trademark SQLite DB to test conflict detection
  const tmPath = path.join(tmpRoot, 'data', 'trademark.sqlite');
  fs.mkdirSync(path.dirname(tmPath), { recursive: true });
  const tmDb = new DatabaseSync(tmPath);
  tmDb.exec(`
    CREATE TABLE tm_marks (
      id INTEGER PRIMARY KEY,
      serial_number TEXT UNIQUE NOT NULL,
      mark_text TEXT NOT NULL,
      mark_norm TEXT NOT NULL,
      registration_number TEXT,
      status_code TEXT,
      live_status TEXT NOT NULL,
      classes TEXT NOT NULL,
      goods TEXT NOT NULL,
      filing_date TEXT
    );
  `);
  tmDb
    .prepare(
      `INSERT INTO tm_marks (serial_number, mark_text, mark_norm, registration_number, status_code, live_status, classes, goods, filing_date)
       VALUES ('97000111', 'DOG FATHER', 'dog father', '7100222', 'LIVE', 'live', '025', 'Hats; Baseball caps; Shirts', '2025-01-10')`
    )
    .run();
  tmDb.close();

  // Start Mock CAM Production API Server
  const receivedHeaders = [];
  let extractCalls = 0;
  const mockCam = http.createServer(async (req, res) => {
    receivedHeaders.push({
      url: req.url,
      auth: req.headers.authorization,
      scoutVersion: req.headers['x-scout-version']
    });
    const chunks = [];
    for await (const c of req) chunks.push(c);
    const body = chunks.length ? JSON.parse(Buffer.concat(chunks).toString('utf8')) : {};

    const send = (code, obj) => {
      res.writeHead(code, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify(obj));
    };

    if (req.url.endsWith('/heartbeat')) return send(200, { ok: true, workspace: 'gatorhats' });
    if (req.url.includes('/scout-agents/agent-gator/claim')) {
      return send(200, {
        campaign_id: 'camp-review-1',
        source_plan_id: 'sp-1',
        target_count: 10,
        progress: 2,
        pipeline_count: 2,
        max_scroll_batches: 3,
        query: 'embroidered dog hat',
        run: { id: 'run-rev-1' }
      });
    }
    if (req.url.endsWith('/runs/run-rev-1/candidates')) {
      return send(200, {
        created: body.items.length,
        existing: 0,
        progress: 2 + body.items.length,
        pipeline_count: 2 + body.items.length,
        campaign_status: 'running'
      });
    }
    if (req.url.endsWith('/runs/run-rev-1/complete')) return send(200, { ok: true });
    if (req.url.endsWith('/diagnostics')) {
      return send(200, {
        claimable: 0,
        analysis_backpressure: { active: false, pending_jobs: 0 },
        keyword_quote_backpressure: { active: false, retry_seconds: 0 }
      });
    }
    if (req.url.endsWith('/quote-analysis/extract')) {
      extractCalls++;
      // First call simulates 502 image fetch failure on VPS -> triggers browser base64 fallback!
      if (extractCalls === 1 && !body.image_base64) {
        return send(502, { detail: { code: 'quote_scout_image_fetch_failed', message: 'CDN blocked VPS' } });
      }
      assert.equal(body.image_base64, 'ZmFrZS1pbWFnZS1ieXRlcw==');
      return send(200, {
        is_target_cap: true,
        priority_score: 0.91,
        quotes: ['DOG FATHER', 'THE DOG FATHER']
      });
    }
    if (req.url.endsWith('/keyword-analysis/resolve')) {
      return send(200, {
        items: body.keywords.map((kw) => ({
          keyword: kw,
          search_volume: 3600,
          competition: 'LOW',
          cpc_low: 0.4,
          cpc_high: 1.1
        }))
      });
    }
    if (req.url.includes('/research/scout-agents/agent-gator/signals/import')) {
      return send(200, { imported: body.signals?.length || 0 });
    }
    return send(200, {});
  });

  await new Promise((r) => mockCam.listen(0, '127.0.0.1', r));
  const camPort = mockCam.address().port;

  // Write local test config with tokens
  fs.writeFileSync(
    path.join(tmpRoot, 'data', 'cam-pinterest-config.json'),
    JSON.stringify({
      baseUrl: `http://127.0.0.1:${camPort}`,
      agentId: 'agent-gator',
      scoutToken: 'TOP_SECRET_GATOR_BEARER',
      machineLabel: 'DESKTOP-KLNUCK8'
    }),
    'utf8'
  );

  const spyServer = createPinterestSpyServer({
    root: tmpRoot,
    port: 0,
    tmDbPath: tmPath
  });
  // Copy diagnostics HTML into tmpRoot/extension for static serving check
  fs.mkdirSync(path.join(tmpRoot, 'extension'), { recursive: true });
  fs.copyFileSync(
    path.join(PROJECT_ROOT, 'extension', 'diagnostics.html'),
    path.join(tmpRoot, 'extension', 'diagnostics.html')
  );

  const { port: spyPort } = await spyServer.start();
  const base = `http://127.0.0.1:${spyPort}`;

  try {
    // A. Security check: tokens NEVER leaked in /health or /config
    const healthRes = await fetch(`${base}/api/pinterest-spy/health`);
    const healthText = await healthRes.text();
    assert.equal(healthRes.status, 200);
    assert.equal(healthText.includes('TOP_SECRET_GATOR_BEARER'), false);
    const healthJson = JSON.parse(healthText);
    assert.equal(healthJson.config.gatorhats.paired, true);
    assert.equal(healthJson.trademark.connected, true);

    // B. Security check: untrusted Origin or missing X-CAM-Pinterest-Spy header rejected with 403
    const badOrigin = await fetch(`${base}/api/pinterest-spy/config`, {
      headers: { Origin: 'https://malicious.site' }
    });
    assert.equal(badOrigin.status, 403);

    const missingHeader = await fetch(`${base}/api/pinterest-spy/scheduler/next-work`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: '{}'
    });
    assert.equal(missingHeader.status, 403);

    // C. Claim Review lane work -> filter visible -> submit batch -> complete
    const nextRes = await fetch(`${base}/api/pinterest-spy/scheduler/next-work`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'X-CAM-Pinterest-Spy': 'extension'
      },
      body: JSON.stringify({ profileScope: 'gatorhats' })
    });
    const nextJson = await nextRes.json();
    assert.equal(nextJson.ok, true);
    assert.equal(nextJson.work.lane, 'review');
    const workId = nextJson.work.workId;

    // Verify X-Scout-Version sent to CAM matches rrugc-scout-v66-spy-ext-1.0.0
    assert.ok(receivedHeaders.some((h) => h.scoutVersion === CLIENT_VERSION));

    const filterRes = await fetch(`${base}/api/pinterest-spy/work/filter-visible`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CAM-Pinterest-Spy': 'extension' },
      body: JSON.stringify({
        workId,
        candidates: [
          {
            pin_url: 'https://www.pinterest.com/pin/555000111/',
            image_url: 'https://i.pinimg.com/originals/aa/bb/valid.jpg',
            alt_text: 'Real customer wearing embroidered dog hat'
          },
          {
            pin_url: 'https://www.pinterest.com/pin/555000222/',
            image_url: 'https://i.pinimg.com/originals/aa/bb/ai.jpg',
            alt_text: 'Midjourney AI generated concept art'
          }
        ]
      })
    }).then((r) => r.json());
    assert.equal(filterRes.eligible.length, 1);
    assert.equal(filterRes.stats.metadataSkipped, 1);

    const subRes = await fetch(`${base}/api/pinterest-spy/work/submit-batch`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CAM-Pinterest-Spy': 'extension' },
      body: JSON.stringify({
        workId,
        candidates: filterRes.eligible,
        sourceQuery: 'embroidered dog hat'
      })
    }).then((r) => r.json());
    assert.equal(subRes.created, 1);

    await fetch(`${base}/api/pinterest-spy/work/complete`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CAM-Pinterest-Spy': 'extension' },
      body: JSON.stringify({ workId, status: 'completed' })
    });

    // D. 1-Click Manual Pin Quote+Volume Spy with 502 Browser Fallback + USPTO TM Conflict
    const firstTry = await fetch(`${base}/api/pinterest-spy/spy/signals`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CAM-Pinterest-Spy': 'extension' },
      body: JSON.stringify({
        action: 'extract_quote_now',
        pin: {
          pin_url: 'https://www.pinterest.com/pin/777888999/',
          image_url: 'https://i.pinimg.com/originals/99/88/dogfather.jpg',
          alt_text: 'The Dog Father trucker cap'
        }
      })
    }).then((r) => r.json());
    assert.equal(firstTry.outcome.needBrowserImageFetch, true);

    const secondTry = await fetch(`${base}/api/pinterest-spy/spy/signals`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CAM-Pinterest-Spy': 'extension' },
      body: JSON.stringify({
        action: 'extract_quote_now',
        pin: {
          pin_url: 'https://www.pinterest.com/pin/777888999/',
          image_url: 'https://i.pinimg.com/originals/99/88/dogfather.jpg',
          alt_text: 'The Dog Father trucker cap'
        },
        imageBase64: 'ZmFrZS1pbWFnZS1ieXRlcw==',
        imageMimeType: 'image/jpeg'
      })
    }).then((r) => r.json());

    // Merged "DOG FATHER" into "THE DOG FATHER", resolved 3600/mo, AND flagged USPTO Class 025 conflict!
    assert.equal(secondTry.outcome.savedCount, 1);
    assert.equal(secondTry.outcome.volumes[0].quote, 'THE DOG FATHER');
    assert.equal(secondTry.outcome.volumes[0].searchVolume, 3600);
    assert.equal(secondTry.outcome.volumes[0].tmRisk, 'potential_conflict');

    // E. Autocomplete Keyword Tree Spy + CSV Export verification
    const sigRes = await fetch(`${base}/api/pinterest-spy/spy/signals`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CAM-Pinterest-Spy': 'extension' },
      body: JSON.stringify({
        sourceKind: 'autocomplete',
        parentKeyword: 'trucker hat',
        keywords: ['dog father trucker hat', 'vintage coastal cowboy cap']
      })
    }).then((r) => r.json());
    assert.equal(sigRes.saved, 2);
    assert.equal(sigRes.syncedToCam, true);

    const csvText = await fetch(`${base}/api/pinterest-spy/export-quotes.csv`).then((r) =>
      r.text()
    );
    assert.ok(csvText.includes('THE DOG FATHER'));
    assert.ok(csvText.includes('potential_conflict'));
  } finally {
    await spyServer.stop();
    mockCam.closeAllConnections?.();
    await new Promise((r) => mockCam.close(r));
    fs.rmSync(tmpRoot, { recursive: true, force: true });
    delete process.env.CAM_ALLOW_INSECURE_TEST_MOCK;
  }
});

test('6. Memory-hardened Chrome Host, Bounded Keyword Slice Defaults & TMHunt Class 025 Screener', async () => {
  // 6a. Verify chrome-extension-host.mjs avoids global context.route("**/*") leak
  const hostPath = path.join(PROJECT_ROOT, 'scripts', 'chrome-extension-host.mjs');
  execFileSync(process.execPath, ['--check', hostPath], { stdio: 'pipe' });
  const hostSource = fs.readFileSync(hostPath, 'utf8');
  assert.equal(
    /await\s+context\.route\(/.test(hostSource),
    false,
    'chrome-extension-host.mjs must not call await context.route(...)'
  );
  assert.ok(
    hostSource.includes('BLOCKED_FETCH_PATTERNS') && hostSource.includes('remove: async'),
    'chrome-extension-host.mjs must use targeted CDP Fetch patterns and support tabs.remove'
  );

  // 6b. Verify bounded default keyword slice settings for smooth multi-lane interleaving
  const tmpCfgRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'cam-pinspy-cfg-'));
  try {
    const cfg = loadSpyConfig(tmpCfgRoot);
    assert.equal(cfg.keywordSettings.maxPinsPerCycle, 6);
    assert.equal(cfg.keywordSettings.deepDiveSeedsPerCycle, 1);
    assert.equal(cfg.keywordSettings.maxScrollBatches, 5);
  } finally {
    fs.rmSync(tmpCfgRoot, { recursive: true, force: true });
  }

  // 6c. Verify TMHunt Class 025 async lookup + SQLite tmhunt_terms caching + blank supplier ignore
  const tmpTmRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'cam-pinspy-tmhunt-'));
  const tmPath = path.join(tmpTmRoot, 'data', 'trademark.sqlite');
  let remoteHits = 0;
  const mockFetch = async (_url, init) => {
    remoteHits++;
    const params = new URLSearchParams(init.body);
    const lines = JSON.parse(params.get('query')).split('\n');
    const rows = [];
    if (lines.includes('jack daniels')) {
      rows.push(['72310888', 'JACK DANIELS', 'LIVE', 'WORD', '2010-01-01', '3999111']);
    }
    if (lines.includes('richardson')) {
      rows.push(['72000111', 'RICHARDSON', 'LIVE', 'WORD', '2008-01-01', '3888111']);
    }
    return {
      ok: true,
      status: 200,
      text: async () => JSON.stringify(rows)
    };
  };

  const screener = createTrademarkScreener(tmpTmRoot, tmPath, {
    remoteEnabled: true,
    minIntervalMs: 0,
    fetchImpl: mockFetch
  });
  try {
    const conflict = await screener.screenKeywordAsync(
      'jack daniels saying embroidered trucker hat'
    );
    assert.equal(conflict.risk, 'potential_conflict');
    assert.equal(conflict.matches[0].markText, 'JACK DANIELS');
    assert.equal(remoteHits, 1);

    // Second call uses persistent SQLite tmhunt_terms cache (0 additional network calls)
    const cached = await screener.screenKeywordAsync('jack daniels trucker hat');
    assert.equal(cached.risk, 'potential_conflict');
    assert.equal(remoteHits, 1);

    // Blank supplier brand ("Richardson 112 trucker hat") must NOT trigger design TM conflict
    const supplierOnly = await screener.screenKeywordAsync('Richardson 112 custom trucker hat');
    assert.notEqual(supplierOnly.risk, 'potential_conflict');

    const st = screener.status();
    assert.equal(st.connected, true);
    assert.ok(st.cachedTerms > 0);
    assert.equal(st.coverage, 'partial');
  } finally {
    screener.close();
    fs.rmSync(tmpTmRoot, { recursive: true, force: true });
  }
});
