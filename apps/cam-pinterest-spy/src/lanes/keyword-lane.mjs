/* Stage 0 Keyword & Quote Scout logic.
 * Ports quote_keyword_volume.py v65: hat-protected metadata prefilter, OCR fragment
 * variant merging, quote clarity priority, market opportunity score, and Deep-Dive depth 3/4.
 */

export const KEYWORD_MIN_WORDS = 2;
export const KEYWORD_QUOTE_MIN_PRIORITY_SCORE = 0.45;
export const MARKET_DEEP_DIVE_SCORE_THRESHOLD = 62;
export const PRESSURED_ROOT_DETAILS_PER_CYCLE = 4;
export const PRESSURED_RELATED_DETAILS_PER_ROOT = 10;

const HAT_PROTECTED_RE = /\b(?:hat|hats|cap|caps|trucker|snapback|baseball\s+cap|dad\s+hat|visor|beanie|headwear)\b/i;
const EXPLICIT_NON_HAT_RE = /\b(?:printable|svg\s+file|png\s+download|digital\s+download|cricut|sublimation\s+file|coffee\s+mug|tumbler\s+wrap|sticker\s+pack|phone\s+case|nail\s+art|tattoo\s+idea|wallpaper)\b/i;

export function keywordMetadataPrefilterReason(candidate) {
  const text = [candidate?.alt_text, candidate?.context_text].filter(Boolean).join(' ');
  if (!text) return null;
  if (HAT_PROTECTED_RE.test(text)) return null;
  if (EXPLICIT_NON_HAT_RE.test(text)) return 'explicit_non_hat_or_digital_download';
  return null;
}

export function cleanKeyword(raw) {
  return String(raw || '')
    .replace(/[\r\n\t]+/g, ' ')
    .replace(/^["'“”‘’`]+|["'“”‘’`]+$/g, '')
    .replace(/\s+/g, ' ')
    .trim()
    .slice(0, 160);
}

export function keywordWordCount(text) {
  return cleanKeyword(text)
    .split(' ')
    .filter((w) => /[a-z0-9]/i.test(w)).length;
}

export function dedupeKeywords(list) {
  const out = [];
  const seen = new Set();
  for (const raw of list || []) {
    const clean = cleanKeyword(raw);
    if (!clean) continue;
    const key = clean.toLowerCase();
    if (!seen.has(key)) {
      seen.add(key);
      out.push(clean);
    }
  }
  return out;
}

export function mergeOcrFragmentVariants(quotes) {
  const cleaned = dedupeKeywords(quotes);
  if (cleaned.length <= 1) return cleaned;
  // Drop shorter OCR line fragments that are strict word-boundary substrings of a longer full quote on the same cap.
  return cleaned.filter((candidate, idx) => {
    const norm = candidate.toLowerCase();
    if (keywordWordCount(norm) >= 6) return true;
    return !cleaned.some((other, otherIdx) => {
      if (idx === otherIdx) return false;
      const otherNorm = other.toLowerCase();
      return otherNorm.length > norm.length + 2 && ` ${otherNorm} `.includes(` ${norm} `);
    });
  });
}

export function quotePriorityScore(extractResult) {
  if (!extractResult || typeof extractResult !== 'object') return 0;
  if (extractResult.is_target_cap === false) return 0;
  const raw = Number(
    extractResult.priority_score ?? extractResult.confidence ?? (extractResult.is_target_cap ? 0.72 : 0)
  );
  if (!Number.isFinite(raw)) return 0;
  return Math.max(0, Math.min(1, raw));
}

export function quotePriorityLabel(score) {
  if (score >= 0.78) return 'high';
  if (score >= KEYWORD_QUOTE_MIN_PRIORITY_SCORE) return 'medium';
  return 'low';
}

export function marketOpportunityScore(volumeItems, priorityScore = 0.7) {
  let bestScore = 0;
  let anyPicked = false;
  for (const item of volumeItems || []) {
    if (!item || typeof item !== 'object') continue;
    const vol = Math.max(0, Number(item.search_volume || 0));
    const comp = String(item.competition || '').trim().toUpperCase();
    const picked = Boolean(item.picked || item.is_picked);
    if (picked) anyPicked = true;

    const volScore =
      vol >= 5000 ? 48 : vol >= 1000 ? 38 : vol >= 300 ? 26 : vol >= 50 ? 14 : 0;
    const compScore =
      comp === 'LOW' ? 24 : comp === 'MEDIUM' ? 14 : comp === 'HIGH' ? 6 : 10;
    const clarityScore = Math.round(Math.max(0, Math.min(1, priorityScore)) * 20);
    const pickBonus = picked ? 18 : 0;
    bestScore = Math.max(bestScore, volScore + compScore + clarityScore + pickBonus);
  }
  return { marketScore: Math.min(100, bestScore), pickedKeyword: anyPicked };
}

export function computeDeepDiveMaxDepth(
  result,
  { styleMaxDepth = 3, marketMaxDepth = 4 } = {}
) {
  if (result.marketOpportunity) return marketMaxDepth;
  if (result.priorityScore >= 0.78 && result.quoteCount > 0) return styleMaxDepth;
  return 0;
}

export function suggestedHatSearchQuery(rawKeyword, cycleIndex = 0) {
  const clean = cleanKeyword(rawKeyword);
  if (!clean) return '';
  if (HAT_PROTECTED_RE.test(clean)) return clean;
  const suffixes = ['trucker hat', 'embroidered hat', 'baseball cap', 'funny trucker hat'];
  return `${clean} ${suffixes[Math.abs(cycleIndex) % suffixes.length]}`;
}

export function partitionVolumeResult(requestedQuotes, volumeResponse) {
  const items = Array.isArray(volumeResponse?.items) ? volumeResponse.items : [];
  const byNorm = new Map();
  for (const item of items) {
    if (!item || typeof item !== 'object') continue;
    const k = cleanKeyword(item.keyword).toLowerCase();
    if (k && item.search_volume !== null && item.search_volume !== undefined) {
      byNorm.set(k, item);
    }
  }
  const verified = [];
  const pending = [];
  for (const q of requestedQuotes) {
    const item = byNorm.get(q.toLowerCase());
    if (item) verified.push({ quote: q, item });
    else pending.push(q);
  }
  return { verified, pending };
}
