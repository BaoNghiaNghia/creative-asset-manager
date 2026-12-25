/* Multi-Lane Cooperative Pinterest Spy Runtime (MV3 Service Worker Engine).
 * Drives 1 reusable Search Tab + 1 reusable Detail Tab across all 5 CAM lanes,
 * blocks nonessential autoplay video/fonts ONLY on those 2 tabs via declarativeNetRequest,
 * computes 64-bit dHash + 8x8 RGB via OffscreenCanvas, and checkpoints to SQLite.
 */
'use strict';

const SPY_API_BASE = 'http://127.0.0.1:4337/api/pinterest-spy/';
const SPY_DOCK_MIRROR_KEY = 'cam_pinterest_dock_summary_v1';
const SPY_ALARM_NAME = 'CAM_PINTEREST_SPY_KEEPALIVE_V1';
const DNR_RULE_IDS = [43371, 43372];
const KEYWORD_SLICE_SOFT_BUDGET_MS = 10 * 60 * 1000;
const DETAIL_TAB_RECYCLE_EVERY_SLICES = 4;
const SEARCH_TAB_RECYCLE_EVERY_SLICES = 12;

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const randBetween = (pair, fallback = 1500) => {
  if (!Array.isArray(pair) || pair.length < 2) return fallback;
  return Math.floor(pair[0] + Math.random() * Math.max(0, pair[1] - pair[0]));
};

let runtimeState = {
  id: `pinspy-${Date.now().toString(36)}`,
  revision: 1,
  status: 'idle', // idle | running | paused | paused_verification | paused_database | waiting_work | error
  activeLane: null,
  currentQuery: '',
  phase: 'idle',
  profileScope: 'all',
  tabId: null,
  detailTabId: null,
  safePauseRequested: false,
  stats: {
    slicesCompleted: 0,
    pinsSubmitted: 0,
    quotesSaved: 0,
    signalsCaptured: 0
  },
  lastMessage: 'Sẵn sàng · Bấm CHẠY để bắt đầu',
  updatedAt: new Date().toISOString()
};

let loopActive = false;
let slicesSinceDetailRecycle = 0;
let slicesSinceSearchRecycle = 0;
const statusPorts = new Set();

async function apiRequest(endpoint, body = undefined, timeoutMs = 35000) {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeoutMs);
  try {
    const opts = {
      method: body !== undefined ? 'POST' : 'GET',
      cache: 'no-store',
      signal: ctrl.signal,
      headers: {}
    };
    if (body !== undefined) {
      opts.headers['Content-Type'] = 'application/json';
      opts.headers['X-CAM-Pinterest-Spy'] = 'extension';
      opts.body = JSON.stringify(body);
    }
    const res = await fetch(`${SPY_API_BASE}${endpoint}`, opts);
    const json = await res.json().catch(() => ({ ok: false, error: 'Invalid JSON from local server' }));
    if (!res.ok || json.ok === false) {
      const err = new Error(json.error || `Local server HTTP ${res.status}`);
      err.status = res.status;
      err.code = json.code || null;
      err.session = json.session || null;
      throw err;
    }
    return json;
  } finally {
    clearTimeout(timer);
  }
}

function broadcastStatus() {
  const snapshot = {
    ...runtimeState,
    updatedAt: new Date().toISOString(),
    workerVersion: chrome.runtime.getManifest().version
  };
  chrome.storage?.local?.set?.({
    [SPY_DOCK_MIRROR_KEY]: {
      schema: 1,
      sessionId: snapshot.id,
      revision: snapshot.revision,
      storedAt: Date.now(),
      auto: snapshot
    }
  });
  for (const port of statusPorts) {
    try {
      port.postMessage({ ok: true, auto: snapshot });
    } catch {
      statusPorts.delete(port);
    }
  }
}

async function persistCheckpoint(patch = {}) {
  Object.assign(runtimeState, patch, { updatedAt: new Date().toISOString() });
  broadcastStatus();
  try {
    const saved = await apiRequest('checkpoint', {
      id: runtimeState.id,
      expectedRevision: runtimeState.revision,
      status: runtimeState.status,
      activeLane: runtimeState.activeLane,
      profileScope: runtimeState.profileScope,
      tabId: runtimeState.tabId,
      detailTabId: runtimeState.detailTabId,
      state: runtimeState
    });
    if (saved?.session?.revision) {
      runtimeState.revision = saved.session.revision;
    }
  } catch (err) {
    if (err?.status === 409 && err?.session?.revision) {
      runtimeState.revision = err.session.revision;
    }
  }
  broadcastStatus();
}

// --- Scoped Low-Bandwidth Video/Font Blocker on Scout Tabs Only ---
async function updateScoutLowBandwidthRules(tabIds = []) {
  if (!chrome.declarativeNetRequest?.updateSessionRules) return;
  const validTabs = tabIds.filter((id) => Number.isInteger(id) && id > 0);
  const addRules = validTabs.length
    ? [
        {
          id: DNR_RULE_IDS[0],
          priority: 1,
          action: { type: 'block' },
          condition: {
            tabIds: validTabs,
            resourceTypes: ['media', 'font']
          }
        },
        {
          id: DNR_RULE_IDS[1],
          priority: 1,
          action: { type: 'block' },
          condition: {
            tabIds: validTabs,
            urlFilter: '.mp4',
            resourceTypes: ['xmlhttprequest', 'other']
          }
        }
      ]
    : [];
  try {
    await chrome.declarativeNetRequest.updateSessionRules({
      removeRuleIds: DNR_RULE_IDS,
      addRules
    });
  } catch {}
}

// --- Perceptual 64-bit dHash + 8x8 RGB in MV3 Service Worker via OffscreenCanvas ---
async function computeThumbnailFingerprint(thumbnailUrl) {
  if (typeof OffscreenCanvas === 'undefined' || typeof createImageBitmap !== 'function') {
    return null;
  }
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), 6000);
  try {
    const res = await fetch(thumbnailUrl, { signal: ctrl.signal });
    if (!res.ok) return null;
    const blob = await res.blob();
    if (!blob.size || blob.size > 1_500_000) return null;
    const bmp = await createImageBitmap(blob);
    try {
      // 9x8 grayscale luminance dHash
      const c98 = new OffscreenCanvas(9, 8);
      const ctx98 = c98.getContext('2d', { willReadFrequently: true });
      ctx98.drawImage(bmp, 0, 0, 9, 8);
      const d98 = ctx98.getImageData(0, 0, 9, 8).data;
      const lum = new Float64Array(72);
      for (let i = 0; i < 72; i++) {
        const o = i * 4;
        lum[i] = 0.299 * d98[o] + 0.587 * d98[o + 1] + 0.114 * d98[o + 2];
      }
      let bits = 0n;
      for (let y = 0; y < 8; y++) {
        for (let x = 0; x < 8; x++) {
          bits = (bits << 1n) | (lum[y * 9 + x] > lum[y * 9 + x + 1] ? 1n : 0n);
        }
      }
      const dhashHex = bits.toString(16).padStart(16, '0');

      // 8x8 average RGB
      const c88 = new OffscreenCanvas(8, 8);
      const ctx88 = c88.getContext('2d', { willReadFrequently: true });
      ctx88.drawImage(bmp, 0, 0, 8, 8);
      const d88 = ctx88.getImageData(0, 0, 8, 8).data;
      let rSum = 0,
        gSum = 0,
        bSum = 0;
      for (let i = 0; i < 64; i++) {
        const o = i * 4;
        rSum += d88[o];
        gSum += d88[o + 1];
        bSum += d88[o + 2];
      }
      return {
        dhashHex,
        rgb: [Math.floor(rSum / 64), Math.floor(gSum / 64), Math.floor(bSum / 64)]
      };
    } finally {
      bmp.close?.();
    }
  } catch {
    return null;
  } finally {
    clearTimeout(timer);
  }
}

async function fetchImageAsBase64(imageUrl) {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), 18000);
  try {
    const res = await fetch(imageUrl, { signal: ctrl.signal });
    if (!res.ok) return null;
    const mime = String(res.headers.get('content-type') || '')
      .split(';')[0]
      .trim()
      .toLowerCase();
    if (!['image/jpeg', 'image/png', 'image/webp'].includes(mime)) return null;
    const buf = new Uint8Array(await res.arrayBuffer());
    if (!buf.length || buf.length > 8 * 1024 * 1024) return null;
    let binary = '';
    const chunk = 0x8000;
    for (let i = 0; i < buf.length; i += chunk) {
      binary += String.fromCharCode(...buf.subarray(i, i + chunk));
    }
    return { imageBase64: btoa(binary), imageMimeType: mime };
  } catch {
    return null;
  } finally {
    clearTimeout(timer);
  }
}

// --- Tab Management (Reuse 1 Search Tab + 1 Detail Tab in Normal Chrome) ---
async function isTabAlive(tabId) {
  if (!Number.isInteger(tabId)) return false;
  try {
    const t = await chrome.tabs.get(tabId);
    return Boolean(t && t.id);
  } catch {
    return false;
  }
}

async function ensureScoutTabs() {
  if (!(await isTabAlive(runtimeState.tabId))) {
    const existing = await chrome.tabs.query({ url: 'https://www.pinterest.com/*' });
    if (existing.length > 0) {
      runtimeState.tabId = existing[0].id;
    } else {
      const created = await chrome.tabs.create({
        url: 'https://www.pinterest.com/',
        active: false,
        pinned: true
      });
      runtimeState.tabId = created.id;
    }
  }
  if (
    !(await isTabAlive(runtimeState.detailTabId)) ||
    runtimeState.detailTabId === runtimeState.tabId
  ) {
    const detail = await chrome.tabs.create({
      url: 'https://www.pinterest.com/',
      active: false,
      pinned: true
    });
    runtimeState.detailTabId = detail.id;
  }
  await updateScoutLowBandwidthRules([runtimeState.tabId, runtimeState.detailTabId]);
  return { searchTabId: runtimeState.tabId, detailTabId: runtimeState.detailTabId };
}

// Periodically recreate Scout tabs between slices (when 0 CAM work leases are active)
// to release accumulated Pinterest SPA DOM & Playwright Page/renderer memory.
async function recycleScoutTabsIfDue() {
  if (typeof chrome.tabs?.remove !== 'function' || typeof chrome.tabs?.create !== 'function') {
    return;
  }
  let changed = false;
  if (
    slicesSinceDetailRecycle >= DETAIL_TAB_RECYCLE_EVERY_SLICES &&
    Number.isInteger(runtimeState.detailTabId)
  ) {
    const oldDetailId = runtimeState.detailTabId;
    try {
      const freshDetail = await chrome.tabs.create({
        url: 'https://www.pinterest.com/',
        active: false,
        pinned: true
      });
      if (freshDetail?.id && freshDetail.id !== oldDetailId) {
        runtimeState.detailTabId = freshDetail.id;
        slicesSinceDetailRecycle = 0;
        changed = true;
        await chrome.tabs.remove(oldDetailId).catch(() => {});
      }
    } catch {}
  }

  if (
    slicesSinceSearchRecycle >= SEARCH_TAB_RECYCLE_EVERY_SLICES &&
    Number.isInteger(runtimeState.tabId)
  ) {
    const oldSearchId = runtimeState.tabId;
    try {
      const freshSearch = await chrome.tabs.create({
        url: 'https://www.pinterest.com/',
        active: false,
        pinned: true
      });
      if (freshSearch?.id && freshSearch.id !== oldSearchId) {
        runtimeState.tabId = freshSearch.id;
        slicesSinceSearchRecycle = 0;
        changed = true;
        await chrome.tabs.remove(oldSearchId).catch(() => {});
      }
    } catch {}
  }

  if (changed) {
    await updateScoutLowBandwidthRules([runtimeState.tabId, runtimeState.detailTabId]);
  }
}

async function navigateTabAndWait(tabId, targetUrl, timeoutMs = 28000) {
  await chrome.tabs.update(tabId, { url: targetUrl });
  const started = Date.now();
  while (Date.now() - started < timeoutMs) {
    try {
      const tab = await chrome.tabs.get(tabId);
      if (tab.status === 'complete') {
        await sleep(650);
        return true;
      }
    } catch {
      return false;
    }
    await sleep(300);
  }
  return true;
}

async function sendTabCommand(tabId, payload, timeoutMs = 15000) {
  let timer;
  try {
    const reply = await Promise.race([
      chrome.tabs.sendMessage(tabId, { kind: 'CAM_PIN_TAB_CMD', ...payload }),
      new Promise((_, reject) => {
        timer = setTimeout(() => reject(new Error('Tab command timeout')), timeoutMs);
      })
    ]);
    return reply;
  } finally {
    clearTimeout(timer);
  }
}

async function resolvePinBatch(detailTabId, seeds, paceConfig, { isCapStack = false } = {}) {
  const resolved = [];
  const confirmedVideoPins = [];
  const newFingerprints = [];

  for (let i = 0; i < seeds.length; i++) {
    const seed = seeds[i];
    const ok = await navigateTabAndWait(detailTabId, seed.pin_url, 25000);
    if (!ok) continue;

    const detail = await sendTabCommand(
      detailTabId,
      { cmd: 'RESOLVE_DETAIL', seed, settleMs: 1100 },
      14000
    ).catch(() => null);

    if (detail?.gate) {
      const err = new Error(`Pinterest access gate: ${detail.gate}`);
      err.gate = detail.gate;
      throw err;
    }
    if (detail?.isVideo) {
      confirmedVideoPins.push(seed.pin_url);
      continue;
    }
    if (detail?.ok && detail.candidate?.image_url) {
      resolved.push(detail.candidate);
      if (isCapStack) {
        const m = detail.candidate.image_url.match(/pinimg\.com\/(?:originals|\d+x[^/]*)\/(.+)$/i);
        if (m) {
          const thumbUrl = `https://i.pinimg.com/236x/${m[1]}`;
          const fp = await computeThumbnailFingerprint(thumbUrl);
          if (fp) {
            newFingerprints.push({
              assetKey: m[1].toLowerCase(),
              imageUrl: detail.candidate.image_url,
              ...fp
            });
          }
        }
      }
    } else if (seed.image_url) {
      resolved.push(seed);
    }

    if (i + 1 < seeds.length) {
      await sleep(randBetween(paceConfig?.pinDetailPauseMs, 1200));
    }
  }

  if (newFingerprints.length) {
    await apiRequest('cap-stack/fingerprints', { fingerprints: newFingerprints }).catch(() => {});
  }
  return { resolved, confirmedVideoPins };
}

// --- Execute One Claimed Work Unit ---
async function executeReviewOrCapStackWork(work, tabs) {
  const { workId, lane, plan, paceConfig } = work;
  const isCapStack = lane === 'cap_stack';

  // Pre-hash rejected Cap Stack thumbnails if needed
  if (isCapStack && Array.isArray(work.missingHashThumbnails) && work.missingHashThumbnails.length) {
    const fps = [];
    for (const item of work.missingHashThumbnails) {
      const fp = await computeThumbnailFingerprint(item.thumbnailUrl);
      if (fp) fps.push({ assetKey: item.assetKey, imageUrl: item.thumbnailUrl, ...fp });
    }
    if (fps.length) {
      await apiRequest('cap-stack/fingerprints', { fingerprints: fps }).catch(() => {});
    }
  }

  let expandedRelatedSeedUrl = null;

  // 1. Expand at most 1 approved related seed
  if (plan.relatedSeed) {
    await persistCheckpoint({
      phase: 'related_seed',
      currentQuery: `Related: ${plan.relatedSeed.pin_url.slice(-18)}`,
      lastMessage: `${lane.toUpperCase()} · Mở rộng 60 Related Pins`
    });
    await navigateTabAndWait(tabs.detailTabId, plan.relatedSeed.pin_url);
    const rel = await sendTabCommand(
      tabs.detailTabId,
      { cmd: 'COLLECT_RELATED', seed: plan.relatedSeed, limit: plan.relatedScanLimit },
      45000
    );
    if (rel?.gate) {
      const err = new Error(`Pinterest access gate: ${rel.gate}`);
      err.gate = rel.gate;
      throw err;
    }
    if (rel?.ok && rel.candidates?.length) {
      const filtered = await apiRequest('work/filter-visible', {
        workId,
        candidates: rel.candidates
      });
      const eligible = (filtered.eligible || []).slice(0, plan.runCandidateCap);
      const batchSize = paceConfig.submitBatchSize || 3;
      for (let i = 0; i < eligible.length; i += batchSize) {
        if (runtimeState.safePauseRequested) break;
        const chunk = eligible.slice(i, i + batchSize);
        const { resolved, confirmedVideoPins } = await resolvePinBatch(
          tabs.detailTabId,
          chunk,
          paceConfig,
          { isCapStack }
        );
        const sub = await apiRequest('work/submit-batch', {
          workId,
          candidates: resolved,
          confirmedVideoPins
        });
        runtimeState.stats.pinsSubmitted += Number(sub.created || 0);
        if (sub.targetReached) {
          expandedRelatedSeedUrl = plan.relatedSeed.pin_url;
          await apiRequest('work/complete', {
            workId,
            status: 'completed',
            expandedRelatedSeedUrl
          });
          return;
        }
        await sleep(randBetween(paceConfig.submitPauseMs, 1500));
      }
      expandedRelatedSeedUrl = plan.relatedSeed.pin_url;
    }
  }

  // 2. Execute ranked search queries
  for (let qi = 0; qi < plan.queries.length; qi++) {
    if (runtimeState.safePauseRequested) break;
    const qInfo = plan.queries[qi];
    let createdForKeyword = 0;
    const searchUrl = `https://www.pinterest.com/search/pins/?q=${encodeURIComponent(
      qInfo.pinterestQuery
    )}`;

    await persistCheckpoint({
      phase: 'search',
      currentQuery: qInfo.rawQuery,
      lastMessage: `${lane.toUpperCase()} (${qi + 1}/${plan.queries.length}): ${qInfo.rawQuery}`
    });

    await navigateTabAndWait(tabs.searchTabId, searchUrl);
    await sleep(randBetween(paceConfig.initialDwellMs, 4000));

    for (let batch = 0; batch < plan.maxScrollBatches; batch++) {
      if (runtimeState.safePauseRequested) break;
      const snap = await sendTabCommand(tabs.searchTabId, { cmd: 'WAIT_AND_SNAPSHOT' }, 15000);
      if (snap?.gate) {
        const err = new Error(`Pinterest access gate: ${snap.gate}`);
        err.gate = snap.gate;
        throw err;
      }

      // Forward passive search suggestions/chips to Spy Keyword Tree
      if (snap?.suggestions) {
        const words = [
          ...(snap.suggestions.autocomplete || []),
          ...(snap.suggestions.guidedChips || [])
        ];
        if (words.length) {
          apiRequest('spy/signals', {
            sourceKind: 'guided_chip',
            parentKeyword: qInfo.rawQuery,
            keywords: words
          }).catch(() => {});
        }
      }

      const filtered = await apiRequest('work/filter-visible', {
        workId,
        candidates: snap?.candidates || []
      });
      const eligible = filtered.eligible || [];
      const batchSize = paceConfig.submitBatchSize || 3;

      for (let i = 0; i < eligible.length; i += batchSize) {
        if (runtimeState.safePauseRequested || createdForKeyword >= qInfo.budget) break;
        const chunk = eligible.slice(
          i,
          i + Math.min(batchSize, qInfo.budget - createdForKeyword)
        );
        const { resolved, confirmedVideoPins } = await resolvePinBatch(
          tabs.detailTabId,
          chunk,
          paceConfig,
          { isCapStack }
        );
        const sub = await apiRequest('work/submit-batch', {
          workId,
          candidates: resolved,
          confirmedVideoPins,
          sourceQuery: qInfo.rawQuery
        });
        const created = Number(sub.created || 0);
        createdForKeyword += created;
        runtimeState.stats.pinsSubmitted += created;
        if (sub.targetReached) {
          await apiRequest('work/complete', {
            workId,
            status: 'completed',
            expandedRelatedSeedUrl
          });
          return;
        }
        await sleep(randBetween(paceConfig.submitPauseMs, 1500));
      }

      if (createdForKeyword >= qInfo.budget || batch + 1 >= plan.maxScrollBatches) break;
      await sendTabCommand(
        tabs.searchTabId,
        {
          cmd: 'SCROLL_STEP',
          steps: randBetween(paceConfig.scrollStepsPerBatch, 3),
          minPx: paceConfig.scrollStepPx[0],
          maxPx: paceConfig.scrollStepPx[1],
          pauseMinMs: paceConfig.scrollStepPauseMs[0],
          pauseMaxMs: paceConfig.scrollStepPauseMs[1]
        },
        20000
      );
    }

    if (qi + 1 < plan.queries.length && !runtimeState.safePauseRequested) {
      await sleep(randBetween(paceConfig.keywordPauseMs, 3500));
    }
  }

  await apiRequest('work/complete', {
    workId,
    status: 'completed',
    expandedRelatedSeedUrl
  });
}

async function submitKeywordPinWithFallback(workId, candidate, source, rootPinUrl) {
  let sub = await apiRequest(
    'work/submit-batch',
    {
      workId,
      candidates: [candidate],
      source,
      rootPinUrl
    },
    65000
  );
  if (sub.needBrowserImageFetch && candidate.image_url) {
    const b64 = await fetchImageAsBase64(candidate.image_url);
    if (b64) {
      sub = await apiRequest(
        'work/submit-batch',
        {
          workId,
          candidates: [candidate],
          source,
          rootPinUrl,
          imageBase64: b64.imageBase64,
          imageMimeType: b64.imageMimeType
        },
        65000
      );
    }
  }
  const saved = (sub.results || []).reduce((acc, r) => acc + Number(r.savedCount || 0), 0);
  runtimeState.stats.quotesSaved += saved;
  return sub;
}

async function executeKeywordStage0Work(work, tabs) {
  const { workId, plan, paceConfig } = work;
  const sliceStartedAt = Date.now();
  const softBudgetReached = () => Date.now() - sliceStartedAt >= KEYWORD_SLICE_SOFT_BUDGET_MS;

  // 1. Process queued Deep-Dive seeds (150 related pins, depth 3/4)
  for (const seed of plan.deepDiveSeeds || []) {
    if (runtimeState.safePauseRequested || softBudgetReached()) break;
    await persistCheckpoint({
      phase: 'deep_dive',
      currentQuery: `Deep-Dive d=${seed.depth}: ${seed.pin_url.slice(-16)}`,
      lastMessage: `KEYWORD · Deep-Dive độ sâu ${seed.depth}/${seed.max_depth}`
    });
    await navigateTabAndWait(tabs.detailTabId, seed.pin_url);
    const rel = await sendTabCommand(
      tabs.detailTabId,
      { cmd: 'COLLECT_RELATED', seed, limit: plan.deepDiveRelatedPerPin },
      55000
    );
    if (rel?.gate) {
      const err = new Error(`Pinterest access gate: ${rel.gate}`);
      err.gate = rel.gate;
      throw err;
    }
    const filtered = await apiRequest('work/filter-visible', {
      workId,
      candidates: rel?.candidates || []
    });
    const fresh = (filtered.eligible || []).slice(0, 12);
    const { resolved } = await resolvePinBatch(tabs.detailTabId, fresh, paceConfig);

    for (let di = 0; di < resolved.length; di++) {
      const child = resolved[di];
      if (runtimeState.safePauseRequested) break;
      if (di > 0 && di % 4 === 0) {
        await persistCheckpoint({
          phase: 'deep_dive',
          currentQuery: `Deep-Dive d=${seed.depth}: ${seed.pin_url.slice(-16)}`,
          lastMessage: `KEYWORD · Deep-Dive d=${seed.depth} (${di}/${resolved.length})`
        });
      }
      const sub = await submitKeywordPinWithFallback(
        workId,
        child,
        'deep_related',
        seed.root_pin_url
      );
      if (sub.capacityPaused) {
        await apiRequest('work/complete', { workId, status: 'capacity_paused' });
        return;
      }
      await sleep(randBetween(paceConfig.submitPauseMs, 1400));
    }

    await apiRequest('work/submit-batch', {
      workId,
      candidates: [],
      completedDeepDivePinUrl: seed.pin_url
    }).catch(() => {});
  }

  // 2. Process search query + root pins + 60 related pins per root
  if (plan.query && !runtimeState.safePauseRequested && !softBudgetReached()) {
    const searchUrl = `https://www.pinterest.com/search/pins/?q=${encodeURIComponent(plan.query)}`;
    await persistCheckpoint({
      phase: 'keyword_search',
      currentQuery: plan.query,
      lastMessage: `KEYWORD STAGE 0 (0/${plan.maxRootPins}) · ${plan.query}`
    });
    await navigateTabAndWait(tabs.searchTabId, searchUrl);
    await sleep(randBetween(paceConfig.initialDwellMs, 4000));

    let rootProcessed = 0;
    for (let batch = 0; batch < plan.maxScrollBatches; batch++) {
      if (
        runtimeState.safePauseRequested ||
        rootProcessed >= plan.maxRootPins ||
        (rootProcessed >= 1 && softBudgetReached())
      ) {
        break;
      }
      const snap = await sendTabCommand(tabs.searchTabId, { cmd: 'WAIT_AND_SNAPSHOT' }, 15000);
      if (snap?.gate) {
        const err = new Error(`Pinterest access gate: ${snap.gate}`);
        err.gate = snap.gate;
        throw err;
      }

      if (snap?.suggestions) {
        const words = [
          ...(snap.suggestions.autocomplete || []),
          ...(snap.suggestions.guidedChips || [])
        ];
        if (words.length) {
          apiRequest('spy/signals', {
            sourceKind: 'guided_chip',
            parentKeyword: plan.query,
            keywords: words
          }).catch(() => {});
        }
      }

      let rawVisible = snap?.candidates || [];
      if (batch === 0 && plan.priorityPin) {
        rawVisible = [plan.priorityPin, ...rawVisible];
      }

      const filtered = await apiRequest('work/filter-visible', {
        workId,
        candidates: rawVisible
      });
      const toResolve = (filtered.eligible || []).slice(0, plan.maxRootPins - rootProcessed);
      const { resolved } = await resolvePinBatch(tabs.detailTabId, toResolve, paceConfig);

      for (const rootCand of resolved) {
        if (
          runtimeState.safePauseRequested ||
          rootProcessed >= plan.maxRootPins ||
          (rootProcessed >= 1 && softBudgetReached())
        ) {
          break;
        }
        rootProcessed++;

        await persistCheckpoint({
          phase: 'keyword_root',
          currentQuery: plan.query,
          lastMessage: `KEYWORD STAGE 0 (${rootProcessed}/${plan.maxRootPins}) · ${plan.query}`
        });

        const rootSub = await submitKeywordPinWithFallback(
          workId,
          rootCand,
          'root',
          rootCand.pin_url
        );
        if (rootSub.capacityPaused) {
          await apiRequest('work/complete', { workId, status: 'capacity_paused' });
          return;
        }

        if (plan.relatedPerPin > 0 && !runtimeState.safePauseRequested && !softBudgetReached()) {
          await navigateTabAndWait(tabs.detailTabId, rootCand.pin_url);
          const rel = await sendTabCommand(
            tabs.detailTabId,
            { cmd: 'COLLECT_RELATED', seed: rootCand, limit: plan.relatedPerPin },
            40000
          );
          if (rel?.gate) {
            const err = new Error(`Pinterest access gate: ${rel.gate}`);
            err.gate = rel.gate;
            throw err;
          }
          const relFiltered = await apiRequest('work/filter-visible', {
            workId,
            candidates: rel?.candidates || []
          });
          const relBatch = (relFiltered.eligible || []).slice(0, 8);
          const { resolved: relResolved } = await resolvePinBatch(
            tabs.detailTabId,
            relBatch,
            paceConfig
          );
          for (const relCand of relResolved) {
            if (runtimeState.safePauseRequested) break;
            const relSub = await submitKeywordPinWithFallback(
              workId,
              relCand,
              'related',
              rootCand.pin_url
            );
            if (relSub.capacityPaused) {
              await apiRequest('work/complete', { workId, status: 'capacity_paused' });
              return;
            }
            await sleep(randBetween(paceConfig.submitPauseMs, 1200));
          }
          await apiRequest('work/submit-batch', {
            workId,
            candidates: [],
            expandedRootPinUrl: rootCand.pin_url
          }).catch(() => {});
        }
      }

      if (
        rootProcessed >= plan.maxRootPins ||
        batch + 1 >= plan.maxScrollBatches ||
        (rootProcessed >= 1 && softBudgetReached())
      ) {
        break;
      }
      await sendTabCommand(
        tabs.searchTabId,
        {
          cmd: 'SCROLL_STEP',
          steps: randBetween(paceConfig.scrollStepsPerBatch, 3),
          minPx: paceConfig.scrollStepPx[0],
          maxPx: paceConfig.scrollStepPx[1],
          pauseMinMs: paceConfig.scrollStepPauseMs[0],
          pauseMaxMs: paceConfig.scrollStepPauseMs[1]
        },
        20000
      );
    }
  }

  await apiRequest('work/complete', { workId, status: 'completed' });
}

// --- Main Cooperative Scheduler Loop ---
async function runSchedulerLoop() {
  if (loopActive) return;
  loopActive = true;

  try {
    while (runtimeState.status === 'running' || runtimeState.status === 'waiting_work') {
      if (runtimeState.safePauseRequested) {
        await persistCheckpoint({
          status: 'paused',
          activeLane: null,
          phase: 'paused',
          safePauseRequested: false,
          lastMessage: 'ĐÃ TẠM DỪNG AN TOÀN · Giữ nguyên checkpoint'
        });
        break;
      }

      // Check local SQLite server health
      try {
        await apiRequest('health?probe=1', undefined, 5000);
      } catch {
        await persistCheckpoint({
          status: 'paused_database',
          lastMessage: 'Mất kết nối Local Node SQLite (4337) · Tự khôi phục...'
        });
        break;
      }

      await recycleScoutTabsIfDue();
      if (
        typeof globalThis.__camHostShouldRecycleIdle === 'function' &&
        globalThis.__camHostShouldRecycleIdle()
      ) {
        await globalThis.__camHostTriggerIdleRecycle?.();
        break;
      }

      const tabs = await ensureScoutTabs();

      // Verify Pinterest session has no login/CAPTCHA gate before claiming any CAM lease
      const gateCheck = await sendTabCommand(tabs.searchTabId, { cmd: 'CHECK_GATE' }, 8000).catch(
        () => null
      );
      if (gateCheck?.gate) {
        await chrome.tabs.update(tabs.searchTabId, { active: true }).catch(() => {});
        await persistCheckpoint({
          status: 'paused_verification',
          activeLane: null,
          phase: gateCheck.gate,
          lastMessage: `CẦN XÁC MINH PINTEREST (${gateCheck.gate}) rồi bấm CHẠY`
        });
        break;
      }

      // Claim next slice cooperatively across enabled lanes
      const next = await apiRequest('scheduler/next-work', {
        profileScope: runtimeState.profileScope
      });

      if (!next?.work) {
        await persistCheckpoint({
          status: 'waiting_work',
          activeLane: null,
          phase: 'idle_poll',
          lastMessage:
            next?.reason === 'no_paired_or_enabled_lanes'
              ? 'CHƯA PAIR CAM AGENT · Kiểm tra cấu hình'
              : 'ĐANG ĐỢI JOB CAM · Tự động kiểm tra sau 15s'
        });
        await sleep(15000);
        continue;
      }

      const work = next.work;
      await persistCheckpoint({
        status: 'running',
        activeLane: work.lane,
        phase: 'claimed',
        lastMessage: `ĐANG CHẠY · Lane ${work.lane.toUpperCase()}`
      });

      try {
        if (work.lane === 'keyword') {
          await executeKeywordStage0Work(work, tabs);
        } else {
          await executeReviewOrCapStackWork(work, tabs);
        }
        runtimeState.stats.slicesCompleted++;
        slicesSinceDetailRecycle++;
        slicesSinceSearchRecycle++;
        await sleep(randBetween(work.paceConfig?.productCooldownMs, 3000));
      } catch (err) {
        if (err?.gate) {
          await apiRequest('work/complete', {
            workId: work.workId,
            status: 'needs_login',
            errorCode: `pinterest_access_gate_${err.gate}`
          }).catch(() => {});
          await chrome.tabs.update(tabs.searchTabId, { active: true }).catch(() => {});
          await persistCheckpoint({
            status: 'paused_verification',
            activeLane: null,
            phase: err.gate,
            lastMessage: `TẠM DỪNG · Pinterest yêu cầu ${err.gate}`
          });
          break;
        }
        await apiRequest('work/complete', {
          workId: work.workId,
          status: 'failed',
          errorCode: 'pinterest_extension_slice_error'
        }).catch(() => {});
        await persistCheckpoint({
          lastMessage: `Lỗi tạm thời (${work.lane}): ${String(err?.message || err).slice(0, 80)}`
        });
        await sleep(5000);
      }
    }
  } finally {
    loopActive = false;
    if (!['running', 'waiting_work'].includes(runtimeState.status)) {
      await updateScoutLowBandwidthRules([]);
    }
  }
}

// --- Typography 1-Shot Runner ---
async function runTypographyOneShot(browserMode = true) {
  const res = await apiRequest('typography/run', {
    keywordLimit: 3,
    maxImages: 8,
    browserMode
  });
  let freshCounts = { created: 0, duplicate: 0, failed: 0 };

  if (browserMode && Array.isArray(res.browserQueries) && res.browserQueries.length && res.remainingImages > 0) {
    const tabs = await ensureScoutTabs();
    const collected = [];
    for (const qItem of res.browserQueries) {
      if (collected.length >= 18) break;
      const url = `https://www.pinterest.com/search/pins/?q=${encodeURIComponent(qItem.query)}`;
      await navigateTabAndWait(tabs.searchTabId, url);
      await sleep(1800);
      const snap = await sendTabCommand(tabs.searchTabId, { cmd: 'WAIT_AND_SNAPSHOT' }, 14000);
      if (snap?.gate) break;
      for (const c of (snap?.candidates || []).slice(0, 8)) {
        if (c.pin_url && c.image_url) {
          collected.push({
            pin_url: c.pin_url,
            image_url: c.image_url,
            keywordId: qItem.keywordId,
            sourceQuery: qItem.query
          });
        }
      }
    }
    if (collected.length) {
      const up = await apiRequest('typography/upload-fresh', {
        candidates: collected,
        maxImages: res.remainingImages
      });
      freshCounts = up.counts || freshCounts;
    }
  }

  return {
    seedCounts: res.counts,
    freshCounts
  };
}

globalThis.CamPinterestRuntime = {
  getSummary: () => ({ ...runtimeState }),
  registerPort: (port) => {
    statusPorts.add(port);
    port.onDisconnect.addListener(() => statusPorts.delete(port));
  },
  start: async (opts = {}) => {
    if (opts.profileScope) runtimeState.profileScope = opts.profileScope;
    runtimeState.safePauseRequested = false;
    await chrome.alarms?.create?.(SPY_ALARM_NAME, { periodInMinutes: 0.5 });
    await persistCheckpoint({
      status: 'running',
      lastMessage: 'ĐANG KHỞI ĐỘNG · Kiểm tra phiên Pinterest...'
    });
    void runSchedulerLoop();
    return { ...runtimeState };
  },
  requestSafePause: async () => {
    if (!['running', 'waiting_work'].includes(runtimeState.status)) {
      await persistCheckpoint({ status: 'paused', activeLane: null });
      return { ...runtimeState };
    }
    if (runtimeState.status === 'waiting_work') {
      await persistCheckpoint({
        status: 'paused',
        activeLane: null,
        safePauseRequested: false,
        lastMessage: 'ĐÃ TẠM DỪNG'
      });
      return { ...runtimeState };
    }
    runtimeState.safePauseRequested = true;
    await persistCheckpoint({
      lastMessage: 'ĐANG DỪNG AN TOÀN · Hoàn tất batch hiện tại...'
    });
    return { ...runtimeState };
  },
  resumeFromVerification: async () => {
    runtimeState.safePauseRequested = false;
    await persistCheckpoint({
      status: 'running',
      lastMessage: 'ĐANG KIỂM TRA LẠI PHIÊN PINTEREST...'
    });
    void runSchedulerLoop();
    return { ...runtimeState };
  },
  onAlarm: async () => {
    if (runtimeState.status === 'paused_database') {
      try {
        await apiRequest('health?probe=1', undefined, 4000);
        await persistCheckpoint({
          status: 'running',
          lastMessage: 'ĐÃ KHÔI PHỤC SQLITE · Tiếp tục chạy'
        });
      } catch {
        return;
      }
    }
    if (['running', 'waiting_work'].includes(runtimeState.status) && !loopActive) {
      void runSchedulerLoop();
    }
  },
  runTypographyOneShot,
  apiRequest,
  fetchImageAsBase64
};
