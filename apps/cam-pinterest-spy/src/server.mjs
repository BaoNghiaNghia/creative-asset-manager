/* Local Loopback HTTP Server (127.0.0.1:4337) for CAM Pinterest Spy.
 * Owns SQLite WAL storage, CAM credentials, Multi-Lane Cooperative Scheduler,
 * independent CAM lease keepalive, remote log spooler, and USPTO Trademark screening.
 */
import crypto from 'node:crypto';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { CamHttpError, createCamRelayClient } from './cam-relay-client.mjs';
import {
  loadSpyConfig,
  sanitizeConfigForClient,
  saveSpyConfigPatch
} from './config.mjs';
import { createCapStackFeedbackFilter } from './lanes/cap-stack-filter.mjs';
import {
  KEYWORD_MIN_WORDS,
  KEYWORD_QUOTE_MIN_PRIORITY_SCORE,
  MARKET_DEEP_DIVE_SCORE_THRESHOLD,
  PRESSURED_RELATED_DETAILS_PER_ROOT,
  PRESSURED_ROOT_DETAILS_PER_CYCLE,
  cleanKeyword,
  computeDeepDiveMaxDepth,
  dedupeKeywords,
  keywordMetadataPrefilterReason,
  keywordWordCount,
  marketOpportunityScore,
  mergeOcrFragmentVariants,
  partitionVolumeResult,
  quotePriorityLabel,
  quotePriorityScore,
  suggestedHatSearchQuery
} from './lanes/keyword-lane.mjs';
import { buildReviewWorkPlan } from './lanes/review-lane.mjs';
import {
  ingestTypographyBrowserCandidates,
  runTypographySeedIntake
} from './lanes/typography-lane.mjs';
import { importLegacyScanPinterest } from './legacy-history-import.mjs';
import {
  CLIENT_VERSION,
  SCOUT_PACES,
  allowedImageUrl,
  allowedPinUrl,
  normalizeCandidate,
  pinHistoryKey,
  pinimgRenditionScore,
  syntheticMetadataReason,
  trustedSpyOrigin
} from './pinterest-utils.mjs';
import { createPinterestSpyDb } from './spy-db.mjs';
import { createTrademarkScreener } from './trademark-screen.mjs';

const THIS_DIR = path.dirname(fileURLToPath(import.meta.url));
const DEFAULT_ROOT = path.resolve(THIS_DIR, '..');

function csvEscape(val) {
  const s = String(val ?? '');
  return /[",\r\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
}

export function createPinterestSpyServer({
  root = DEFAULT_ROOT,
  port = Number(process.env.PORT || 4337),
  host = '127.0.0.1',
  dbPath = process.env.CAM_PINTEREST_SPY_DB_PATH || '',
  configPath = process.env.CAM_PINTEREST_SPY_CONFIG_PATH || '',
  tmDbPath = process.env.CAM_TM_DB_PATH || ''
} = {}) {
  const spyDb = createPinterestSpyDb(root, dbPath);
  const tmScreener = createTrademarkScreener(root, tmDbPath);
  const getConfig = () => loadSpyConfig(root, configPath);
  const camClient = createCamRelayClient(getConfig, (evt) => spyDb.logEvent(evt));

  // Active work units & lane scheduler state (persist round-robin cursor across restarts)
  const activeWorks = new Map();
  const getSavedCursor = () => {
    try {
      const row = spyDb.db
        .prepare("SELECT value FROM spy_meta WHERE key = 'scheduler_rr_cursor'")
        .get();
      const n = Number(row?.value);
      return Number.isInteger(n) && n >= 0 ? n % 4 : 0;
    } catch {
      return 0;
    }
  };
  const saveCursor = (val) => {
    try {
      spyDb.db
        .prepare(
          `INSERT INTO spy_meta (key, value) VALUES ('scheduler_rr_cursor', ?)
           ON CONFLICT(key) DO UPDATE SET value = excluded.value`
        )
        .run(String(val));
    } catch {}
  };
  let roundRobinCursor = getSavedCursor();
  let keywordCycleCount = 0;
  let capStackEnabledCache = { checkedAt: 0, enabled: false };
  let keywordCapacityPauseUntil = 0;
  let lastWorkerPulseAt = 0;

  function eligibleLaneOrder(cfg, requestedScope = '') {
    const scope = ['all', 'gatorhats', 'tiktokshop'].includes(requestedScope)
      ? requestedScope
      : cfg.profileScope;
    const all = ['review', 'keyword', 'cap_stack', 'tiktokshop'];
    const ordered = [];
    for (let i = 0; i < all.length; i++) {
      ordered.push(all[(roundRobinCursor + i) % all.length]);
    }
    roundRobinCursor = (roundRobinCursor + 1) % all.length;
    saveCursor(roundRobinCursor);

    return ordered.filter((lane) => {
      if (!cfg.enabledLanes[lane]) return false;
      if (lane === 'tiktokshop') {
        return scope !== 'gatorhats' && cfg.tiktokshop.paired;
      }
      return scope !== 'tiktokshop' && cfg.gatorhats.paired;
    });
  }

  async function drainPendingQuoteVolumes() {
    const pendingRows = spyDb.getPendingVolumeQuotes(30);
    if (!pendingRows.length) return 0;
    const quotes = pendingRows.map((r) => r.quote);
    try {
      const vol = await camClient.keywordResolveVolume(quotes, {
        sourcePinUrl: pendingRows[0]?.source_pin_url || null,
        sourceImageUrl: pendingRows[0]?.source_image_url || null
      });
      const { verified } = partitionVolumeResult(quotes, vol);
      if (verified.length) {
        const rows = [];
        for (const { quote, item } of verified) {
          const tm = await tmScreener.screenKeywordAsync(quote);
          rows.push({
            quote,
            status: 'verified',
            searchVolume: Number(item.search_volume || 0),
            competition: item.competition || null,
            cpcLow: item.cpc_low ?? null,
            cpcHigh: item.cpc_high ?? null,
            pickedKeyword: Boolean(item.picked || item.is_picked),
            tmRisk: tm.risk
          });
        }
        spyDb.upsertQuotes(rows);
      }
      return verified.length;
    } catch {
      return 0;
    }
  }

  async function claimLaneWork(lane, cfg) {
    const paceObj = SCOUT_PACES[cfg.pace] || SCOUT_PACES.careful;

    if (lane === 'review' || lane === 'tiktokshop') {
      const workspace = lane === 'tiktokshop' ? 'tiktokshop' : 'gatorhats';
      const task = await camClient.reviewClaim(workspace);
      if (!task) return null;
      const plan = buildReviewWorkPlan(task, spyDb, { lane, workspace, pace: cfg.pace });
      await camClient.reviewHeartbeat(workspace, 'busy', { runId: plan.runId });
      const workId = `work-${lane}-${crypto.randomUUID()}`;
      const work = {
        workId,
        lane,
        workspace,
        createdAt: Date.now(),
        lastHeartbeatAt: Date.now(),
        plan,
        createdCount: 0,
        capFilter: null
      };
      activeWorks.set(workId, work);
      spyDb.logEvent({
        lane,
        workspace,
        action: 'claim_result',
        message: `Claimed ${lane} campaign ${plan.campaignId}`,
        meta: { campaign_id: plan.campaignId, run_id: plan.runId, target: plan.targetCount }
      });
      return {
        workId,
        lane,
        workspace,
        paceConfig: paceObj,
        plan
      };
    }

    if (lane === 'cap_stack') {
      if (Date.now() - capStackEnabledCache.checkedAt > 45000) {
        try {
          const st = await camClient.capStackStatus();
          capStackEnabledCache = { checkedAt: Date.now(), enabled: st?.enabled === true };
        } catch {
          capStackEnabledCache = { checkedAt: Date.now(), enabled: false };
        }
      }
      if (!capStackEnabledCache.enabled) return null;
      const task = await camClient.capStackClaim();
      if (!task) return null;
      task.scout_type = 'cap_stack';
      const plan = buildReviewWorkPlan(task, spyDb, {
        lane: 'cap_stack',
        workspace: 'gatorhats',
        pace: cfg.pace
      });
      const capFilter = createCapStackFeedbackFilter(
        plan.rejectedSeeds,
        plan.approvedSeeds,
        spyDb
      );
      await camClient.capStackHeartbeat(plan.runId, 'busy');
      const workId = `work-cap_stack-${crypto.randomUUID()}`;
      activeWorks.set(workId, {
        workId,
        lane: 'cap_stack',
        workspace: 'gatorhats',
        createdAt: Date.now(),
        lastHeartbeatAt: Date.now(),
        plan,
        createdCount: 0,
        capFilter
      });
      return {
        workId,
        lane: 'cap_stack',
        workspace: 'gatorhats',
        paceConfig: paceObj,
        missingHashThumbnails: capFilter.missingThumbnailsForHashing(),
        plan
      };
    }

    if (lane === 'keyword') {
      if (Date.now() < keywordCapacityPauseUntil) return null;
      await drainPendingQuoteVolumes();

      // Preflight diagnostics for Gemini backpressure & fair-share
      let aiBacklogActive = false;
      try {
        const diag = await camClient.reviewDiagnostics('gatorhats');
        const pressure = diag?.analysis_backpressure;
        const quoteGate = diag?.keyword_quote_backpressure;
        if (quoteGate?.active === true && quoteGate.reason !== 'keyword_fair_share_wait') {
          const waitSec = Math.max(15, Math.min(600, Number(quoteGate.retry_seconds || 180)));
          keywordCapacityPauseUntil = Date.now() + waitSec * 1000;
          return null;
        }
        aiBacklogActive = Boolean(
          Number(pressure?.pending_jobs || 0) > 0 || pressure?.active === true
        );
      } catch (err) {
        if (err?.status === 401 || err?.status === 403) throw err;
      }

      let blockedKeywords = new Set();
      let blockedPins = new Set();
      try {
        const fb = await camClient.keywordFetchFeedback();
        blockedKeywords = new Set(fb.blockedKeywords);
        blockedPins = new Set(fb.blockedPins.map(pinHistoryKey).filter(Boolean));
      } catch {}

      // If no backlog pressure and we have queued Deep-Dive seeds, run a Deep-Dive slice!
      const queuedDeepSeeds = !aiBacklogActive
        ? spyDb.popDeepDiveSeeds(cfg.keywordSettings.deepDiveSeedsPerCycle)
        : [];

      keywordCycleCount++;
      const shouldClaimSuggestion = keywordCycleCount % 4 === 0;
      let priorityTask = null;
      let dynamicQuery = null;

      if (shouldClaimSuggestion) {
        try {
          priorityTask = await camClient.keywordClaimPriorityTask();
        } catch {}
      }
      if (!priorityTask || priorityTask.type === 'pin') {
        try {
          dynamicQuery = await camClient.keywordClaimDynamicQuery();
        } catch {}
      }

      const currentQuery =
        priorityTask && priorityTask.type === 'keyword'
          ? suggestedHatSearchQuery(priorityTask.keyword, Math.floor(keywordCycleCount / 4))
          : dynamicQuery?.query
            ? String(dynamicQuery.query)
            : '';

      if (!currentQuery && !queuedDeepSeeds.length && !(priorityTask?.type === 'pin')) {
        if (priorityTask) {
          try {
            await camClient.keywordFinishPriorityTask(priorityTask, false);
          } catch {}
        }
        return null;
      }

      const cycleId = crypto.randomUUID();
      const workId = `work-keyword-${cycleId}`;
      const kwSettings = cfg.keywordSettings;
      const plan = {
        lane: 'keyword',
        workspace: 'gatorhats',
        cycleId,
        aiBacklogActive,
        discoveryLane:
          priorityTask?.type === 'keyword'
            ? 'manual_priority'
            : dynamicQuery?.lane || (queuedDeepSeeds.length ? 'deep_dive' : 'pin_priority'),
        query: currentQuery || null,
        priorityPin:
          priorityTask?.type === 'pin' && priorityTask.pin_url
            ? {
                pin_url: pinHistoryKey(priorityTask.pin_url),
                image_url: String(priorityTask.image_url || '')
              }
            : null,
        deepDiveSeeds: queuedDeepSeeds.map((s) => ({
          pin_url: s.pin_key,
          image_url: s.image_url,
          alt_text: s.alt_text,
          root_pin_url: s.root_pin_url,
          depth: s.depth,
          max_depth: s.max_depth
        })),
        maxScrollBatches: kwSettings.maxScrollBatches,
        maxRootPins: aiBacklogActive
          ? Math.min(kwSettings.maxPinsPerCycle, PRESSURED_ROOT_DETAILS_PER_CYCLE)
          : kwSettings.maxPinsPerCycle,
        relatedPerPin: aiBacklogActive
          ? Math.min(kwSettings.relatedPerPin, PRESSURED_RELATED_DETAILS_PER_ROOT)
          : kwSettings.relatedPerPin,
        deepDiveRelatedPerPin: kwSettings.deepDiveRelatedPerPin
      };

      activeWorks.set(workId, {
        workId,
        lane: 'keyword',
        workspace: 'gatorhats',
        createdAt: Date.now(),
        lastHeartbeatAt: Date.now(),
        plan,
        priorityTask,
        dynamicQuery,
        blockedKeywords,
        blockedPins,
        metrics: {
          scannedPins: 0,
          foundQuotes: 0,
          newKeywords: 0,
          duplicatePins: 0,
          priorityPinExpanded: false
        }
      });

      return {
        workId,
        lane: 'keyword',
        workspace: 'gatorhats',
        paceConfig: paceObj,
        plan
      };
    }

    return null;
  }

  // --- Background Lease Keepalive & Remote Log Spooler ---
  const backgroundTimer = setInterval(async () => {
    const now = Date.now();
    // 1. Renew active leases if Chrome worker pulsed within the last 5 minutes
    if (now - lastWorkerPulseAt < 300_000) {
      for (const work of activeWorks.values()) {
        try {
          if (
            (work.lane === 'review' || work.lane === 'tiktokshop') &&
            now - work.lastHeartbeatAt >= 45_000
          ) {
            work.lastHeartbeatAt = now;
            await camClient.reviewHeartbeat(work.workspace, 'busy', {
              runId: work.plan.runId
            });
          } else if (work.lane === 'cap_stack' && now - work.lastHeartbeatAt >= 45_000) {
            work.lastHeartbeatAt = now;
            await camClient.capStackHeartbeat(work.plan.runId, 'busy');
          } else if (work.lane === 'keyword' && now - work.lastHeartbeatAt >= 240_000) {
            work.lastHeartbeatAt = now;
            if (work.dynamicQuery) await camClient.keywordRenewDynamicQuery(work.dynamicQuery);
            if (work.priorityTask) await camClient.keywordRenewPriorityTask(work.priorityTask);
          }
        } catch {}
      }
    }

    // 2. Flush remote log outbox in batches of 50
    const cfg = getConfig();
    for (const ws of ['gatorhats', 'tiktokshop']) {
      if (!cfg[ws]?.paired) continue;
      const batch = spyDb.peekRemoteLogs(ws, 50);
      if (!batch.length) continue;
      try {
        await camClient.uploadRemoteLogs(
          ws,
          batch.map((b) => b.event)
        );
        spyDb.ackRemoteLogs(batch.map((b) => b.eventId));
      } catch {}
    }

    // 3. Gentle background TM screening backfill (1 highest-volume unchecked quote every 15s)
    try {
      const unchecked = spyDb.db
        .prepare(
          `SELECT quote_norm, quote
             FROM quote_keywords
            WHERE tm_risk = 'not_checked'
            ORDER BY COALESCE(search_volume, -1) DESC, updated_at DESC
            LIMIT 1`
        )
        .get();
      if (unchecked?.quote) {
        const res = await tmScreener.screenKeywordAsync(unchecked.quote);
        if (res.risk && res.risk !== 'not_checked') {
          spyDb.db
            .prepare('UPDATE quote_keywords SET tm_risk = ? WHERE quote_norm = ?')
            .run(res.risk, unchecked.quote_norm);
        }
      }
    } catch {}
  }, 15_000);
  backgroundTimer.unref?.();

  // --- Quote Extraction Processor for Stage 0 & 1-Click Manual Spy ---
  async function processSingleQuoteCandidate(
    candidate,
    {
      source = 'root',
      rootPinUrl = '',
      imageBase64 = null,
      imageMimeType = null,
      blockedKeywords = new Set(),
      cfg = getConfig()
    } = {}
  ) {
    let extractRes;
    try {
      extractRes = await camClient.keywordExtractQuote(candidate, {
        imageBase64,
        imageMimeType
      });
    } catch (err) {
      if (err instanceof CamHttpError) {
        if (err.status === 502 && err.code === 'quote_scout_image_fetch_failed' && !imageBase64) {
          return { needBrowserImageFetch: true, pinUrl: candidate.pin_url, imageUrl: candidate.image_url };
        }
        if (
          err.status === 503 ||
          (err.status === 422 &&
            ['gemini_invalid_json', 'gemini_invalid_document', 'quote_scout_provider_payload_invalid'].includes(
              String(err.code || '')
            ))
        ) {
          const waitSec = err.retryAfterSeconds || 180;
          keywordCapacityPauseUntil = Date.now() + waitSec * 1000;
          return { capacityPaused: true, retrySeconds: waitSec };
        }
        if ([400, 404, 415, 422].includes(err.status)) {
          spyDb.rememberPins('keyword', 'global', [candidate]);
        }
      }
      return { skipped: true, reason: err?.code || 'extract_failed' };
    }

    const rawQuotes = Array.isArray(extractRes?.quotes) ? extractRes.quotes : [];
    const merged = mergeOcrFragmentVariants(rawQuotes).filter(
      (q) => keywordWordCount(q) >= KEYWORD_MIN_WORDS
    );
    const priorityScore = quotePriorityScore(extractRes);
    const priorityLabel = quotePriorityLabel(priorityScore);

    spyDb.rememberPins('keyword', 'global', [candidate]);
    spyDb.recordPinObservations(
      [{ ...candidate, renditionScore: pinimgRenditionScore(candidate.image_url) }],
      { lane: 'keyword', sourceQuery: source }
    );

    const newQuotes = merged.filter(
      (q) => !spyDb.isQuoteKnown(q) && !blockedKeywords.has(q.toLowerCase())
    );
    if (!newQuotes.length) {
      return {
        ok: true,
        quotes: merged,
        newQuotes: [],
        savedCount: 0,
        priorityScore,
        reason: extractRes?.is_target_cap === false ? 'not_target_cap' : 'none_or_seen'
      };
    }

    if (priorityScore < KEYWORD_QUOTE_MIN_PRIORITY_SCORE) {
      return {
        ok: true,
        quotes: merged,
        newQuotes,
        savedCount: 0,
        priorityScore,
        reason: 'low_quote_clarity'
      };
    }

    // Screen trademarks locally + cached/conservative Class 025 lookup right away
    const tmByQuote = new Map();
    for (const q of newQuotes) {
      tmByQuote.set(q.toLowerCase(), await tmScreener.screenKeywordAsync(q));
    }

    let volumeRes = null;
    try {
      volumeRes = await camClient.keywordResolveVolume(newQuotes, {
        sourceImageUrl: candidate.image_url,
        sourcePinUrl: candidate.pin_url
      });
    } catch {
      spyDb.upsertQuotes(
        newQuotes.map((q) => ({
          quote: q,
          status: 'pending_volume',
          priorityScore,
          priorityLabel,
          sourcePinUrl: candidate.pin_url,
          sourceImageUrl: candidate.image_url,
          tmRisk: tmByQuote.get(q.toLowerCase())?.risk || 'not_checked'
        }))
      );
      return {
        ok: true,
        quotes: merged,
        newQuotes,
        savedCount: 0,
        deferredCount: newQuotes.length,
        priorityScore
      };
    }

    const { verified, pending } = partitionVolumeResult(newQuotes, volumeRes);
    const items = verified.map((v) => v.item);
    const maxSearchVolume = Math.max(0, ...items.map((i) => Number(i.search_volume || 0)));
    const lowCompVolume = Math.max(
      0,
      ...items
        .filter((i) => String(i.competition || '').trim().toUpperCase() === 'LOW')
        .map((i) => Number(i.search_volume || 0))
    );
    const { marketScore, pickedKeyword } = marketOpportunityScore(items, priorityScore);
    const marketOpportunity =
      lowCompVolume >= cfg.keywordSettings.deepDiveMinSearchVolume ||
      marketScore >= MARKET_DEEP_DIVE_SCORE_THRESHOLD;

    if (verified.length) {
      spyDb.upsertQuotes(
        verified.map(({ quote, item }) => ({
          quote,
          status: 'verified',
          priorityScore,
          priorityLabel,
          searchVolume: Number(item.search_volume || 0),
          competition: item.competition || null,
          cpcLow: item.cpc_low ?? null,
          cpcHigh: item.cpc_high ?? null,
          marketScore,
          marketOpportunity,
          pickedKeyword: Boolean(item.picked || item.is_picked || pickedKeyword),
          sourcePinUrl: candidate.pin_url,
          sourceImageUrl: candidate.image_url,
          tmRisk: tmByQuote.get(quote.toLowerCase())?.risk || 'not_checked'
        }))
      );
    }
    if (pending.length) {
      spyDb.upsertQuotes(
        pending.map((quote) => ({
          quote,
          status: 'pending_volume',
          priorityScore,
          priorityLabel,
          sourcePinUrl: candidate.pin_url,
          sourceImageUrl: candidate.image_url,
          tmRisk: tmByQuote.get(quote.toLowerCase())?.risk || 'not_checked'
        }))
      );
    }

    const maxDepth = computeDeepDiveMaxDepth(
      {
        marketOpportunity,
        priorityScore,
        quoteCount: verified.length + pending.length
      },
      {
        styleMaxDepth: cfg.keywordSettings.deepDiveStyleMaxDepth,
        marketMaxDepth: cfg.keywordSettings.deepDiveMarketMaxDepth
      }
    );
    if (maxDepth >= 1) {
      spyDb.enqueueDeepDiveSeed({
        pinUrl: candidate.pin_url,
        imageUrl: candidate.image_url,
        altText: candidate.alt_text,
        rootPinUrl: rootPinUrl || candidate.pin_url,
        depth: 1,
        maxDepth,
        priorityScore,
        maxSearchVolume,
        lowCompVolume,
        marketScore,
        marketOpportunity
      });
    }

    return {
      ok: true,
      quotes: merged,
      newQuotes,
      savedCount: verified.length,
      deferredCount: pending.length,
      priorityScore,
      priorityLabel,
      maxSearchVolume,
      lowCompVolume,
      marketScore,
      marketOpportunity,
      volumes: verified.map(({ quote, item }) => ({
        quote,
        searchVolume: Number(item.search_volume || 0),
        competition: item.competition || null,
        tmRisk: tmByQuote.get(quote.toLowerCase())?.risk || 'not_checked'
      }))
    };
  }

  // --- HTTP Helpers ---
  function sendJson(res, status, payload) {
    const body = JSON.stringify(payload);
    res.writeHead(status, {
      'Content-Type': 'application/json; charset=utf-8',
      'Cache-Control': 'no-store',
      'Access-Control-Allow-Origin': res.reqOriginAllowed || `http://127.0.0.1:${port}`,
      'Access-Control-Allow-Headers': 'Content-Type, X-CAM-Pinterest-Spy',
      'Access-Control-Allow-Methods': 'GET, POST, OPTIONS'
    });
    res.end(body);
  }

  async function readJsonBody(req, maxBytes = 6 * 1024 * 1024) {
    const chunks = [];
    let total = 0;
    for await (const chunk of req) {
      total += chunk.length;
      if (total > maxBytes) throw new Error('Payload too large');
      chunks.push(chunk);
    }
    if (!chunks.length) return {};
    return JSON.parse(Buffer.concat(chunks).toString('utf8'));
  }

  function serveStaticFile(res, filePath, contentType) {
    if (!fs.existsSync(filePath)) {
      sendJson(res, 404, { ok: false, error: 'Static asset not found' });
      return;
    }
    const content = fs.readFileSync(filePath);
    res.writeHead(200, {
      'Content-Type': contentType,
      'Cache-Control': 'no-store'
    });
    res.end(content);
  }

  // --- HTTP Request Router ---
  const server = http.createServer(async (req, res) => {
    const cfg = getConfig();
    const origin = String(req.headers.origin || '');
    if (!trustedSpyOrigin(origin, port, cfg.pairedExtensionId)) {
      res.writeHead(403, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ ok: false, error: 'Untrusted browser origin' }));
      return;
    }
    res.reqOriginAllowed = origin || `http://127.0.0.1:${port}`;

    if (req.method === 'OPTIONS') {
      res.writeHead(204, {
        'Access-Control-Allow-Origin': res.reqOriginAllowed,
        'Access-Control-Allow-Headers': 'Content-Type, X-CAM-Pinterest-Spy',
        'Access-Control-Allow-Methods': 'GET, POST, OPTIONS'
      });
      res.end();
      return;
    }

    const url = new URL(req.url || '/', `http://127.0.0.1:${port}`);
    const pathname = url.pathname;

    // Static Diagnostics Dashboard at http://127.0.0.1:4337/
    if (req.method === 'GET' && (pathname === '/' || pathname === '/diagnostics.html')) {
      return serveStaticFile(
        res,
        path.join(root, 'extension', 'diagnostics.html'),
        'text/html; charset=utf-8'
      );
    }
    if (req.method === 'GET' && pathname === '/diagnostics.js') {
      return serveStaticFile(
        res,
        path.join(root, 'extension', 'diagnostics.js'),
        'application/javascript; charset=utf-8'
      );
    }

    // Mutating endpoints require custom extension/dashboard fence header
    if (req.method === 'POST' && req.headers['x-cam-pinterest-spy'] !== 'extension') {
      return sendJson(res, 403, {
        ok: false,
        error: 'Missing X-CAM-Pinterest-Spy header'
      });
    }

    try {
      // 1. Health & Stats
      if (req.method === 'GET' && pathname === '/api/pinterest-spy/health') {
        const isProbe = url.searchParams.get('probe') === '1';
        if (isProbe) {
          return sendJson(res, 200, {
            ok: true,
            storage: 'sqlite',
            database: spyDb.file,
            apiVersion: CLIENT_VERSION
          });
        }
        return sendJson(res, 200, {
          ok: true,
          storage: 'sqlite',
          database: spyDb.file,
          apiVersion: CLIENT_VERSION,
          config: sanitizeConfigForClient(cfg),
          trademark: tmScreener.status(),
          session: spyDb.getLatestSession(),
          activeWorkCount: activeWorks.size,
          keywordCapacityPausedSeconds: Math.max(
            0,
            Math.round((keywordCapacityPauseUntil - Date.now()) / 1000)
          ),
          stats: spyDb.getStats()
        });
      }

      // 2. Config GET / POST
      if (pathname === '/api/pinterest-spy/config') {
        if (req.method === 'GET') {
          return sendJson(res, 200, { ok: true, config: sanitizeConfigForClient(cfg) });
        }
        if (req.method === 'POST') {
          const patch = await readJsonBody(req);
          const updated = saveSpyConfigPatch(root, patch, configPath);
          return sendJson(res, 200, { ok: true, config: sanitizeConfigForClient(updated) });
        }
      }

      // 3. Session & CAS Checkpoint
      if (req.method === 'GET' && pathname === '/api/pinterest-spy/session') {
        return sendJson(res, 200, { ok: true, session: spyDb.getLatestSession() });
      }
      if (req.method === 'POST' && pathname === '/api/pinterest-spy/checkpoint') {
        lastWorkerPulseAt = Date.now();
        const body = await readJsonBody(req);
        try {
          const session = spyDb.saveSessionCheckpoint(body);
          return sendJson(res, 200, { ok: true, session });
        } catch (err) {
          if (err?.code === 'CHECKPOINT_REVISION_CONFLICT') {
            return sendJson(res, 409, {
              ok: false,
              code: err.code,
              error: err.message,
              session: spyDb.getLatestSession()
            });
          }
          throw err;
        }
      }

      // 4. Multi-Lane Cooperative Scheduler: Claim Next Slice
      if (req.method === 'POST' && pathname === '/api/pinterest-spy/scheduler/next-work') {
        lastWorkerPulseAt = Date.now();
        const body = await readJsonBody(req);
        const lanes = eligibleLaneOrder(cfg, body?.profileScope || '');
        if (!lanes.length) {
          return sendJson(res, 200, {
            ok: true,
            work: null,
            reason: 'no_paired_or_enabled_lanes'
          });
        }
        const errors = [];
        for (const lane of lanes) {
          try {
            const work = await claimLaneWork(lane, cfg);
            if (work) {
              return sendJson(res, 200, { ok: true, work });
            }
          } catch (err) {
            errors.push({ lane, error: String(err?.message || err).slice(0, 160), status: err?.status || null });
          }
        }
        return sendJson(res, 200, {
          ok: true,
          work: null,
          reason: errors.length ? 'lane_errors_or_idle' : 'all_lanes_idle',
          errors
        });
      }

      // 5. Filter Visible Candidates (Dedupe + Synthetic + CapStack Feedback)
      if (req.method === 'POST' && pathname === '/api/pinterest-spy/work/filter-visible') {
        lastWorkerPulseAt = Date.now();
        const body = await readJsonBody(req);
        const work = activeWorks.get(String(body?.workId || ''));
        const lane = work?.lane || String(body?.lane || 'review');
        const scopeType = lane === 'keyword' ? 'keyword' : 'campaign';
        const scopeKeys =
          lane === 'keyword'
            ? ['global']
            : work?.plan?.scopeKeys || [String(body?.campaignId || 'default')];

        const rawList = Array.isArray(body?.candidates) ? body.candidates : [];
        const unseen = [];
        let seenSkipped = 0;
        let metadataSkipped = 0;
        let feedbackSkipped = 0;
        const toRememberRejected = [];

        for (const raw of rawList) {
          const cand = normalizeCandidate(raw);
          if (!cand) continue;
          if (work?.blockedPins?.has(cand.pin_url)) {
            seenSkipped++;
            continue;
          }
          const alreadySeen = spyDb.isPinOrAssetSeen(
            scopeType,
            scopeKeys,
            cand.pin_url,
            cand.image_url
          );
          const needsRootExpand =
            lane === 'keyword' && !spyDb.isSeedExpanded('keyword', 'root', cand.pin_url);

          if (alreadySeen && !needsRootExpand) {
            seenSkipped++;
            if (work?.metrics) work.metrics.duplicatePins++;
            continue;
          }

          if (lane === 'keyword') {
            const kwSkip = keywordMetadataPrefilterReason(cand);
            if (kwSkip) {
              metadataSkipped++;
              toRememberRejected.push(cand);
              continue;
            }
          } else {
            if (work?.capFilter?.quicklyRejected(cand)) {
              feedbackSkipped++;
              toRememberRejected.push(cand);
              continue;
            }
            if (syntheticMetadataReason(cand)) {
              metadataSkipped++;
              toRememberRejected.push(cand);
              continue;
            }
          }
          unseen.push(cand);
        }

        if (toRememberRejected.length) {
          spyDb.rememberPins(scopeType, scopeKeys, toRememberRejected);
        }

        let eligible = unseen;
        if (work?.capFilter && unseen.length) {
          const filtered = work.capFilter.filterWithCachedHashes(unseen);
          eligible = filtered.kept;
          if (filtered.excluded.length) {
            feedbackSkipped += filtered.excluded.length;
            spyDb.rememberPins(scopeType, scopeKeys, filtered.excluded);
          }
        }

        return sendJson(res, 200, {
          ok: true,
          eligible,
          stats: {
            total: rawList.length,
            eligible: eligible.length,
            seenSkipped,
            metadataSkipped,
            feedbackSkipped
          }
        });
      }

      // 6. Store Cap Stack Perceptual Hashes from Extension OffscreenCanvas
      if (req.method === 'POST' && pathname === '/api/pinterest-spy/cap-stack/fingerprints') {
        const body = await readJsonBody(req);
        const saved = spyDb.saveFingerprints(body?.fingerprints || []);
        return sendJson(res, 200, { ok: true, saved });
      }

      // 7. Submit Resolved Batch (Review / TikTokShop / CapStack / Keyword Stage 0)
      if (req.method === 'POST' && pathname === '/api/pinterest-spy/work/submit-batch') {
        lastWorkerPulseAt = Date.now();
        const body = await readJsonBody(req, 12 * 1024 * 1024);
        const work = activeWorks.get(String(body?.workId || ''));
        if (!work) {
          return sendJson(res, 404, { ok: false, error: 'Active work lease not found' });
        }

        const rawCandidates = (body?.candidates || [])
          .map(normalizeCandidate)
          .filter((c) => c && allowedPinUrl(c.pin_url) && allowedImageUrl(c.image_url));

        if (Array.isArray(body?.confirmedVideoPins) && body.confirmedVideoPins.length) {
          const scopeType = work.lane === 'keyword' ? 'keyword' : 'campaign';
          const scopeKeys = work.lane === 'keyword' ? ['global'] : work.plan.scopeKeys;
          spyDb.rememberPins(scopeType, scopeKeys, body.confirmedVideoPins);
        }

        if (!rawCandidates.length) {
          return sendJson(res, 200, { ok: true, submitted: 0, skippedEmpty: true });
        }

        if (work.lane === 'review' || work.lane === 'tiktokshop' || work.lane === 'cap_stack') {
          let candidates = rawCandidates;
          if (work.capFilter) {
            const { kept, excluded } = work.capFilter.filterWithCachedHashes(candidates);
            if (excluded.length) spyDb.rememberPins('campaign', work.plan.scopeKeys, excluded);
            candidates = kept;
            if (!candidates.length) {
              return sendJson(res, 200, { ok: true, submitted: 0, filteredByFeedback: true });
            }
          }

          const submitRes =
            work.lane === 'cap_stack'
              ? await camClient.capStackSubmit(work.plan.runId, candidates, body?.sourceQuery || null)
              : await camClient.reviewSubmit(
                  work.workspace,
                  work.plan.runId,
                  candidates,
                  body?.sourceQuery || null
                );

          spyDb.rememberPins('campaign', work.plan.scopeKeys, candidates);
          spyDb.recordPinObservations(
            candidates.map((c) => ({
              ...c,
              renditionScore: pinimgRenditionScore(c.image_url)
            })),
            {
              lane: work.lane,
              sourceQuery: body?.sourceQuery || null,
              campaignId: work.plan.campaignId
            }
          );

          const created = Number(submitRes?.created || 0);
          const existing = Number(submitRes?.existing || 0);
          const progress = Number(submitRes?.progress || 0);
          const pipelineCount = Number(submitRes?.pipeline_count || progress);
          work.createdCount += created;

          const targetReached =
            (submitRes?.campaign_status && submitRes.campaign_status !== 'running') ||
            progress >= work.plan.targetCount ||
            pipelineCount >= work.plan.targetCount ||
            work.createdCount >= work.plan.runCandidateCap;

          return sendJson(res, 200, {
            ok: true,
            submitted: candidates.length,
            created,
            existing,
            progress,
            pipelineCount,
            targetReached
          });
        }

        if (work.lane === 'keyword') {
          const results = [];
          for (const cand of rawCandidates) {
            work.metrics.scannedPins++;
            const outcome = await processSingleQuoteCandidate(cand, {
              source: String(body?.source || 'root'),
              rootPinUrl: String(body?.rootPinUrl || cand.pin_url),
              imageBase64: body?.imageBase64 || null,
              imageMimeType: body?.imageMimeType || null,
              blockedKeywords: work.blockedKeywords,
              cfg
            });
            if (outcome.needBrowserImageFetch || outcome.capacityPaused) {
              return sendJson(res, 200, { ok: true, ...outcome, results });
            }
            if (outcome.quotes?.length) work.metrics.foundQuotes++;
            if (outcome.savedCount) work.metrics.newKeywords += outcome.savedCount;
            results.push({ pinUrl: cand.pin_url, ...outcome });
          }
          if (body?.expandedRootPinUrl) {
            spyDb.rememberExpandedSeed('keyword', 'root', body.expandedRootPinUrl, 1);
            if (
              work.plan.priorityPin &&
              pinHistoryKey(body.expandedRootPinUrl) === work.plan.priorityPin.pin_url
            ) {
              work.metrics.priorityPinExpanded = true;
            }
          }
          if (body?.completedDeepDivePinUrl) {
            spyDb.completeDeepDiveSeed(body.completedDeepDivePinUrl, 'done');
          }
          return sendJson(res, 200, {
            ok: true,
            results,
            metrics: work.metrics
          });
        }
      }

      // 8. Complete Work Unit (Run / Query / Priority / Access Gate Release)
      if (req.method === 'POST' && pathname === '/api/pinterest-spy/work/complete') {
        lastWorkerPulseAt = Date.now();
        const body = await readJsonBody(req);
        const workId = String(body?.workId || '');
        const work = activeWorks.get(workId);
        if (!work) return sendJson(res, 200, { ok: true, alreadyClosed: true });
        activeWorks.delete(workId);

        const status = String(body?.status || 'completed');
        const errorCode = body?.errorCode ? String(body.errorCode) : null;

        if (work.lane === 'review' || work.lane === 'tiktokshop') {
          if (body?.expandedRelatedSeedUrl && status === 'completed') {
            spyDb.rememberExpandedSeed(
              'campaign',
              work.plan.campaignId,
              body.expandedRelatedSeedUrl,
              1
            );
          }
          await camClient.reviewComplete(work.workspace, work.plan.runId, status, errorCode);
        } else if (work.lane === 'cap_stack') {
          if (body?.expandedRelatedSeedUrl && status === 'completed') {
            spyDb.rememberExpandedSeed(
              'campaign',
              work.plan.campaignId,
              body.expandedRelatedSeedUrl,
              1
            );
          }
          await camClient.capStackComplete(work.plan.runId, status, errorCode);
        } else if (work.lane === 'keyword') {
          const ok = status === 'completed';
          const retryable = status === 'capacity_paused' || status === 'needs_login';
          const hasProgress = work.metrics.scannedPins > 0 || work.metrics.newKeywords > 0;
          if (work.dynamicQuery) {
            await camClient.keywordFinishDynamicQuery(work.dynamicQuery, {
              success: ok || (retryable && hasProgress),
              retryable: retryable && !hasProgress,
              ...work.metrics
            });
          }
          if (work.priorityTask) {
            const pSuccess =
              work.priorityTask.type === 'pin'
                ? work.metrics.priorityPinExpanded
                : work.metrics.scannedPins > 0;
            await camClient.keywordFinishPriorityTask(work.priorityTask, ok && pSuccess);
          }
          if (hasProgress) {
            try {
              await camClient.keywordSubmitCycleMetrics(work.plan.cycleId, work.metrics);
            } catch {}
          }
        }

        spyDb.logEvent({
          lane: work.lane,
          workspace: work.workspace,
          action: 'work_completed',
          message: `Completed ${work.lane} (${status})`,
          meta: { status, error_code: errorCode }
        });
        return sendJson(res, 200, { ok: true, status });
      }

      // 9. Typography 1-Shot Run & Fresh Browser Upload
      if (req.method === 'POST' && pathname === '/api/pinterest-spy/typography/run') {
        const body = await readJsonBody(req);
        const result = await runTypographySeedIntake({
          camClient,
          spyDb,
          keywordLimit: Math.max(1, Math.min(6, Number(body?.keywordLimit || 3))),
          maxImages: Math.max(1, Math.min(8, Number(body?.maxImages || 8))),
          seedOnly: body?.browserMode !== true
        });
        return sendJson(res, 200, { ok: true, ...result });
      }
      if (req.method === 'POST' && pathname === '/api/pinterest-spy/typography/upload-fresh') {
        const body = await readJsonBody(req);
        const counts = await ingestTypographyBrowserCandidates({
          camClient,
          spyDb,
          candidates: body?.candidates || [],
          maxImages: Math.max(1, Math.min(8, Number(body?.maxImages || 8)))
        });
        return sendJson(res, 200, { ok: true, counts });
      }

      // 10. Active Spy Signals: Autocomplete, Guided Chips, & 1-Click Manual Pin Pick/OCR
      if (req.method === 'POST' && pathname === '/api/pinterest-spy/spy/signals') {
        const body = await readJsonBody(req, 10 * 1024 * 1024);

        // 10a. Manual 1-Click Extract Quote + Volume on a Pin Card
        if (body?.action === 'extract_quote_now' && body?.pin) {
          const cand = normalizeCandidate(body.pin);
          if (!cand || !allowedImageUrl(cand.image_url)) {
            return sendJson(res, 422, { ok: false, error: 'Valid Pinterest Pin & image required' });
          }
          spyDb.recordPinObservations(
            [{ ...cand, renditionScore: pinimgRenditionScore(cand.image_url), isPicked: true }],
            { lane: 'manual_spy', sourceQuery: body.sourceQuery || '1-click-pin-spy' }
          );
          const outcome = await processSingleQuoteCandidate(cand, {
            source: 'manual_spy',
            rootPinUrl: cand.pin_url,
            imageBase64: body.imageBase64 || null,
            imageMimeType: body.imageMimeType || null,
            cfg
          });
          return sendJson(res, 200, { ok: true, outcome });
        }

        // 10b. Manual 1-Click Pick Pin (saves to archive + Deep-Dive queue + Research Signal)
        if (body?.action === 'pick_pin' && body?.pin) {
          const cand = normalizeCandidate(body.pin);
          if (!cand) return sendJson(res, 422, { ok: false, error: 'Invalid Pin URL' });
          spyDb.recordPinObservations(
            [{ ...cand, renditionScore: pinimgRenditionScore(cand.image_url), isPicked: true }],
            { lane: 'manual_pick', sourceQuery: body.sourceQuery || 'operator-pick' }
          );
          if (cand.image_url) {
            spyDb.enqueueDeepDiveSeed({
              pinUrl: cand.pin_url,
              imageUrl: cand.image_url,
              altText: cand.alt_text,
              rootPinUrl: cand.pin_url,
              depth: 1,
              maxDepth: 3,
              priorityScore: 0.95,
              marketScore: 80,
              marketOpportunity: true
            });
          }
          if (cfg.pushResearchSignals && cfg.gatorhats.paired && cand.alt_text) {
            try {
              await camClient.importResearchSignals([
                {
                  source: 'pinterest',
                  channel: 'pinterest-spy-pick',
                  title: cand.alt_text.slice(0, 240),
                  url: cand.pin_url,
                  excerpt: String(cand.context_text || '').slice(0, 480)
                }
              ]);
            } catch {}
          }
          return sendJson(res, 200, { ok: true, picked: cand.pin_url });
        }

        // 10c. Autocomplete & Guided Search Chips ingestion
        const keywords = dedupeKeywords(body?.keywords || []);
        const sourceKind = String(body?.sourceKind || 'autocomplete');
        const parentKeyword = body?.parentKeyword ? cleanKeyword(body.parentKeyword) : null;
        const originPinUrl = body?.originPinUrl || null;

        const prepared = keywords.map((kw, idx) => {
          const tm = tmScreener.screenKeyword(kw);
          return {
            keyword: kw,
            sourceKind,
            parentKeyword,
            originPinUrl,
            score: Math.max(1, 20 - idx),
            tmRisk: tm.risk,
            syncedToCam: false
          };
        });

        let syncedToCam = false;
        if (cfg.pushResearchSignals && cfg.gatorhats.paired && prepared.length) {
          try {
            const signals = prepared.slice(0, 25).map((item) => ({
              source: 'pinterest',
              channel: `pinterest-${sourceKind}`.slice(0, 80),
              title: item.keyword.slice(0, 240),
              url:
                originPinUrl && allowedPinUrl(originPinUrl)
                  ? pinHistoryKey(originPinUrl)
                  : `https://www.pinterest.com/search/pins/?q=${encodeURIComponent(item.keyword)}`,
              excerpt: parentKeyword ? `Parent query: ${parentKeyword}` : ''
            }));
            await camClient.importResearchSignals(signals);
            syncedToCam = true;
            for (const p of prepared) p.syncedToCam = true;
          } catch {}
        }

        const saved = spyDb.upsertSpyKeywords(prepared);
        return sendJson(res, 200, { ok: true, saved, syncedToCam, items: prepared });
      }

      // 11. Import Legacy scan_pinterest Pairing & History
      if (req.method === 'POST' && pathname === '/api/pinterest-spy/import-legacy') {
        const body = await readJsonBody(req);
        const report = importLegacyScanPinterest({
          root,
          spyDb,
          sourceDir: String(body?.sourceDir || '')
        });
        return sendJson(res, report.ok ? 200 : 404, report);
      }

      // 12. Diagnostics Read Endpoints & CSV Exports
      if (req.method === 'GET' && pathname === '/api/pinterest-spy/quotes') {
        const data = spyDb.queryQuotes({
          q: url.searchParams.get('q') || '',
          status: url.searchParams.get('status') || '',
          tmRisk: url.searchParams.get('tmRisk') || '',
          minVolume: Number(url.searchParams.get('minVolume') || 0),
          page: Number(url.searchParams.get('page') || 1),
          pageSize: Number(url.searchParams.get('pageSize') || 50)
        });
        return sendJson(res, 200, { ok: true, ...data });
      }

      if (req.method === 'GET' && pathname === '/api/pinterest-spy/pins') {
        const data = spyDb.queryPins({
          q: url.searchParams.get('q') || '',
          lane: url.searchParams.get('lane') || '',
          pickedOnly: url.searchParams.get('picked') === '1',
          page: Number(url.searchParams.get('page') || 1),
          pageSize: Number(url.searchParams.get('pageSize') || 50)
        });
        return sendJson(res, 200, { ok: true, ...data });
      }

      if (req.method === 'GET' && pathname === '/api/pinterest-spy/keywords') {
        const data = spyDb.queryKeywordTree({
          q: url.searchParams.get('q') || '',
          sourceKind: url.searchParams.get('sourceKind') || '',
          page: Number(url.searchParams.get('page') || 1),
          pageSize: Number(url.searchParams.get('pageSize') || 50)
        });
        return sendJson(res, 200, { ok: true, ...data });
      }

      if (req.method === 'GET' && pathname === '/api/pinterest-spy/trademark-check') {
        const kw = url.searchParams.get('q') || '';
        const tmRes = await tmScreener.screenKeywordAsync(kw);
        return sendJson(res, 200, { ok: true, keyword: kw, ...tmRes });
      }

      if (req.method === 'GET' && pathname === '/api/pinterest-spy/logs') {
        return sendJson(res, 200, {
          ok: true,
          items: spyDb.queryLogs(Number(url.searchParams.get('limit') || 120))
        });
      }

      if (req.method === 'GET' && pathname === '/api/pinterest-spy/export-quotes.csv') {
        const data = spyDb.queryQuotes({
          q: url.searchParams.get('q') || '',
          status: url.searchParams.get('status') || '',
          tmRisk: url.searchParams.get('tmRisk') || '',
          minVolume: Number(url.searchParams.get('minVolume') || 0),
          page: 1,
          pageSize: 500
        });
        const lines = [
          'quote,status,search_volume,competition,market_score,market_opportunity,priority_score,tm_risk,source_pin_url,updated_at'
        ];
        for (const r of data.items) {
          lines.push(
            [
              r.quote,
              r.status,
              r.search_volume ?? '',
              r.competition ?? '',
              r.market_score,
              r.market_opportunity,
              r.priority_score,
              r.tm_risk,
              r.source_pin_url ?? '',
              r.updated_at
            ]
              .map(csvEscape)
              .join(',')
          );
        }
        res.writeHead(200, {
          'Content-Type': 'text/csv; charset=utf-8',
          'Content-Disposition': 'attachment; filename="cam-pinterest-quotes.csv"'
        });
        res.end('\uFEFF' + lines.join('\r\n'));
        return;
      }

      if (req.method === 'GET' && pathname === '/api/pinterest-spy/export-pins.csv') {
        const data = spyDb.queryPins({
          q: url.searchParams.get('q') || '',
          lane: url.searchParams.get('lane') || '',
          pickedOnly: url.searchParams.get('picked') === '1',
          page: 1,
          pageSize: 500
        });
        const lines = [
          'pin_key,lane,is_picked,source_query,campaign_id,image_url,alt_text,updated_at'
        ];
        for (const r of data.items) {
          lines.push(
            [
              r.pin_key,
              r.lane,
              r.is_picked,
              r.source_query ?? '',
              r.campaign_id ?? '',
              r.image_url,
              r.alt_text ?? '',
              r.updated_at
            ]
              .map(csvEscape)
              .join(',')
          );
        }
        res.writeHead(200, {
          'Content-Type': 'text/csv; charset=utf-8',
          'Content-Disposition': 'attachment; filename="cam-pinterest-pins.csv"'
        });
        res.end('\uFEFF' + lines.join('\r\n'));
        return;
      }

      return sendJson(res, 404, { ok: false, error: `Unknown endpoint: ${pathname}` });
    } catch (err) {
      spyDb.logEvent({
        level: 'error',
        lane: 'server',
        action: 'http_handler_error',
        message: String(err?.message || err).slice(0, 300),
        meta: { path: pathname, status: err?.status || 500 },
        remote: false
      });
      return sendJson(res, Number(err?.status) >= 400 ? Number(err.status) : 500, {
        ok: false,
        code: err?.code || null,
        error: String(err?.message || 'Internal server error').slice(0, 260)
      });
    }
  });

  async function start() {
    await new Promise((resolve, reject) => {
      server.once('error', reject);
      server.listen(port, host, resolve);
    });
    const address = server.address();
    const actualPort = typeof address === 'object' && address ? address.port : port;
    return { port: actualPort, host };
  }

  async function stop() {
    clearInterval(backgroundTimer);
    server.closeAllConnections?.();
    await new Promise((resolve) => server.close(() => resolve()));
    tmScreener.close();
    spyDb.close();
  }

  return { server, spyDb, tmScreener, camClient, start, stop };
}

// Run directly when invoked via `node src/server.mjs`
if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const instance = createPinterestSpyServer();
  instance.start().then(({ host, port }) => {
    console.log(`CAM Pinterest Spy Local Server active at http://${host}:${port}/`);
    console.log(`SQLite WAL DB: ${instance.spyDb.file}`);
    console.log(`Client Protocol: ${CLIENT_VERSION}`);
  });
}
