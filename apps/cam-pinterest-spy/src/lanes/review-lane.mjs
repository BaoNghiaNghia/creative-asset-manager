/* Review & TikTokShop lane query ranking, seasonal contract, and budget allocation.
 * Exact port of scout.py v65 seasonal_claim_queries + task_search_queries.
 */
import {
  allowedImageUrl,
  allowedPinUrl,
  pinHistoryKey,
  qualitySearchQuery
} from '../pinterest-utils.mjs';

export const MAX_KEYWORDS_PER_RUN = 4;
export const QUALITY_FIRST_RUN_CANDIDATE_CAP = 20;
export const PIN_RELATED_SCAN_LIMIT = 60;

const PERSON_MARKERS = [
  'selfie',
  'wearing',
  'person',
  'woman',
  'man ',
  'candid',
  'lifestyle',
  'mirror',
  'outdoor',
  'park',
  'family',
  'couple',
  'face visible',
  'head and shoulders'
];

const PRODUCT_ONLY_MARKERS = [
  'held in hand',
  'hand holding',
  'embroidery close up',
  'front view'
];

export function seasonalClaimQueries(task) {
  if (!String(task?.source_plan_id || '').trim()) return [];
  const context = task?.source_context;
  if (!context || typeof context !== 'object') return [];
  const contract = context.seasonal_search;
  if (
    !contract ||
    typeof contract !== 'object' ||
    contract.version !== 'source-season-v1' ||
    !String(contract.season || '').trim()
  ) {
    return [];
  }
  const configured = task.search_queries;
  const priority = contract.priority_queries;
  if (!Array.isArray(configured) || !Array.isArray(priority)) return [];
  const configuredKeys = new Set(
    configured
      .filter((v) => typeof v === 'string')
      .map((v) => v.trim().replace(/\s+/g, ' ').toLowerCase())
  );
  const selected = [];
  const seen = new Set();
  for (const candidate of priority) {
    if (typeof candidate !== 'string') return [];
    const clean = candidate.trim().replace(/\s+/g, ' ');
    const key = clean.toLowerCase();
    if (!clean || clean.length > 500 || !configuredKeys.has(key)) return [];
    if (!seen.has(key)) {
      seen.add(key);
      selected.push(clean);
    }
    if (selected.length >= MAX_KEYWORDS_PER_RUN) break;
  }
  return selected.length === MAX_KEYWORDS_PER_RUN ? selected : [];
}

export function taskSearchQueries(task) {
  const seasonal = seasonalClaimQueries(task);
  if (seasonal.length) return seasonal;

  const rawQueries = [];
  const sourcePlanId = String(task?.source_plan_id || '').trim();
  const sourceContext = task?.source_context;
  if (sourcePlanId && sourceContext && typeof sourceContext === 'object') {
    const clusters = sourceContext.search_clusters;
    if (clusters && typeof clusters === 'object') {
      const levels = [
        'selfie_wearing_hat',
        'hand_holding_hat',
        'direct',
        'adjacent',
        'text_match'
      ];
      const clusterRows = Object.fromEntries(
        levels.map((l) => [l, Array.isArray(clusters[l]) ? clusters[l] : []])
      );
      const maxDepth = Math.max(0, ...levels.map((l) => clusterRows[l].length));
      for (let i = 0; i < maxDepth; i++) {
        for (const l of levels) {
          if (i < clusterRows[l].length) rawQueries.push(clusterRows[l][i]);
        }
      }
    }
  }

  if (Array.isArray(task?.search_queries)) {
    rawQueries.push(...task.search_queries);
  } else if (task?.query) {
    rawQueries.push(task.query);
  }

  const searchQueries = [];
  const seenQueries = new Set();
  for (const raw of rawQueries) {
    const val = String(raw || '').trim();
    const key = val.toLowerCase();
    if (val && !seenQueries.has(key)) {
      seenQueries.add(key);
      searchQueries.push(val);
    }
  }

  const fallback = String(task?.query || '').trim();
  if (!searchQueries.length && fallback) searchQueries.push(fallback);

  const perfByKey = new Map();
  for (const row of task?.query_performance || []) {
    if (!row || typeof row !== 'object') continue;
    const q = String(row.query || '').trim().replace(/\s+/g, ' ');
    if (q) perfByKey.set(q.toLowerCase(), row);
  }

  const ranked = searchQueries.map((value, index) => {
    const key = value.toLowerCase();
    const perf = perfByKey.get(key) || {};
    let score = Number(perf.score);
    if (!Number.isFinite(score)) score = 0.62;
    const lowered = ` ${key} `;
    const hasPerson = PERSON_MARKERS.some((m) => lowered.includes(m));
    const isProductOnly = PRODUCT_ONLY_MARKERS.some((m) => lowered.includes(m)) && !hasPerson;
    if (hasPerson) score += 0.06;
    if (isProductOnly) score -= 0.12;
    score = Math.max(0, Math.min(1, score));
    const submitted = Number(perf.submitted || 0);
    const stage2Used = Number(perf.stage2_used || 0);
    return { score, stage2Used, value, submitted, index };
  });

  ranked.sort((a, b) => {
    if (b.score !== a.score) return b.score - a.score;
    if (b.stage2Used !== a.stage2Used) return b.stage2Used - a.stage2Used;
    if (a.submitted !== b.submitted) return a.submitted - b.submitted;
    return a.index - b.index;
  });

  return ranked.map((r) => r.value);
}

export function keywordCandidateBudgets(totalCap, queryCount) {
  const count = Math.max(0, Number(queryCount) || 0);
  const cap = Math.max(0, Number(totalCap) || 0);
  if (!count || !cap) return [];
  const base = Math.floor(cap / count);
  const remainder = cap % count;
  return Array.from({ length: count }, (_, idx) => base + (idx < remainder ? 1 : 0));
}

export function relatedSeedCandidates(task) {
  const seeds = [];
  const seen = new Set();
  for (const raw of task?.related_seeds || []) {
    if (!raw || typeof raw !== 'object') continue;
    const pinUrl = pinHistoryKey(raw.pin_url || '');
    const imageUrl = String(raw.image_url || '').trim();
    if (!pinUrl || seen.has(pinUrl) || !allowedPinUrl(pinUrl) || !allowedImageUrl(imageUrl)) {
      continue;
    }
    seen.add(pinUrl);
    seeds.push({
      pin_url: pinUrl,
      image_url: imageUrl,
      alt_text: String(raw.alt_text || '').trim() || null
    });
  }
  return seeds;
}

export function buildReviewWorkPlan(task, spyDb, { lane = 'review', workspace = 'gatorhats', pace = 'careful' } = {}) {
  const runId = String(task?.run?.id || '');
  const campaignId = String(task?.campaign_id || lane);
  const sourcePlanId = String(task?.source_plan_id || '').trim();
  const scopeKeys = [campaignId, sourcePlanId].filter(Boolean);

  // Sync server-known pin URLs into local SQLite history immediately.
  if (Array.isArray(task?.known_pin_urls) && task.known_pin_urls.length) {
    spyDb.rememberPins('campaign', scopeKeys, task.known_pin_urls);
  }

  const target = Math.max(1, Number(task?.target_count || 50));
  const progress = Math.max(0, Number(task?.progress || 0));
  const pipelineCount = Math.max(progress, Number(task?.pipeline_count || progress));
  const remainingBudget = Math.max(0, target - pipelineCount);
  const runCandidateCap = Math.min(QUALITY_FIRST_RUN_CANDIDATE_CAP, remainingBudget);

  const isCapStack = lane === 'cap_stack' || task?.scout_type === 'cap_stack';
  const rawQueries = taskSearchQueries(task);
  const limitedQueries = rawQueries.slice(
    0,
    Math.min(rawQueries.length, MAX_KEYWORDS_PER_RUN, Math.max(1, runCandidateCap))
  );
  const budgets = keywordCandidateBudgets(runCandidateCap, limitedQueries.length);
  const queries = limitedQueries.map((raw, idx) => ({
    rawQuery: raw,
    pinterestQuery: isCapStack ? raw : qualitySearchQuery(raw),
    budget: budgets[idx] || 1
  }));

  // Pick at most 1 unexpanded approved seed per run.
  const allSeeds = relatedSeedCandidates(task);
  const unexpandedSeed =
    allSeeds.find((s) => !spyDb.isSeedExpanded('campaign', campaignId, s.pin_url)) || null;

  return {
    lane,
    workspace,
    runId,
    campaignId,
    sourcePlanId: sourcePlanId || null,
    scopeKeys,
    targetCount: target,
    pipelineCount,
    runCandidateCap,
    maxScrollBatches: Math.max(1, Math.min(25, Number(task?.max_scroll_batches || 6))),
    pace,
    relatedSeed: unexpandedSeed,
    relatedScanLimit: PIN_RELATED_SCAN_LIMIT,
    rejectedSeeds: isCapStack ? (task?.rejected_seeds || []).slice(0, 24) : [],
    approvedSeeds: isCapStack ? allSeeds : [],
    queries
  };
}
