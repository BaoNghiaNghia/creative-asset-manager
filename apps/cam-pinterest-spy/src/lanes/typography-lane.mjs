/* One-shot Pinterest Typography Design Scout lane.
 * Ports typography_design_scout.py: Stage 0 pending_sources seed-only intake in Node
 * (no browser needed) + fresh discovery query planner & 8MB image uploader.
 */
import { allowedImageUrl, extractPinId, pinHistoryKey } from '../pinterest-utils.mjs';

export const MAX_TYPOGRAPHY_BYTES = 8 * 1024 * 1024;
export const MAX_TYPOGRAPHY_IMAGES = 8;
const ACCEPTED_MIME = {
  'image/jpeg': '.jpg',
  'image/png': '.png',
  'image/webp': '.webp'
};

export function typographySearchQueries(keyword) {
  const clean = String(keyword || '').trim().replace(/\s+/g, ' ').slice(0, 80);
  if (!clean) return [];
  return [
    `${clean} embroidered hat typography design`,
    `${clean} retro vintage lettering trucker cap`
  ];
}

export async function downloadPinterestImage(imageUrl) {
  if (!allowedImageUrl(imageUrl)) return null;
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), 18000);
  try {
    const res = await fetch(imageUrl, { redirect: 'error', signal: ctrl.signal });
    if (!res.ok) return null;
    const mime = String(res.headers.get('content-type') || '')
      .split(';')[0]
      .trim()
      .toLowerCase();
    if (!ACCEPTED_MIME[mime]) return null;
    const contentLength = Number(res.headers.get('content-length') || 0);
    if (contentLength > MAX_TYPOGRAPHY_BYTES) return null;
    const buf = Buffer.from(await res.arrayBuffer());
    if (!buf.length || buf.length > MAX_TYPOGRAPHY_BYTES) return null;
    return { bytes: buf, mimeType: mime, ext: ACCEPTED_MIME[mime] };
  } catch {
    return null;
  } finally {
    clearTimeout(timer);
  }
}

export async function runTypographySeedIntake({
  camClient,
  spyDb,
  keywordLimit = 3,
  maxImages = MAX_TYPOGRAPHY_IMAGES,
  seedOnly = false
}) {
  const counts = {
    keywords: 0,
    seedKeywords: 0,
    pickedSourceCandidates: 0,
    newSearchCandidates: 0,
    created: 0,
    duplicate: 0,
    failed: 0,
    dailyLimitReached: false
  };

  const discovery = await camClient.typographyFetchKeywords(keywordLimit);
  const selected = Array.isArray(discovery?.keywords) ? discovery.keywords : [];
  if (!selected.length) return { counts, browserQueries: [] };

  const pendingSources = Array.isArray(discovery?.pending_sources)
    ? discovery.pending_sources
    : selected;
  counts.keywords = selected.length;
  counts.seedKeywords = pendingSources.length;

  let attempts = 0;
  const seenPinIds = new Set();

  for (const row of pendingSources) {
    if (attempts >= 24 || counts.created + counts.duplicate >= maxImages) break;
    const pinUrl = pinHistoryKey(row?.source_pin_url || '');
    const imageUrl = String(row?.source_image_url || '').trim();
    const pinId = extractPinId(pinUrl);
    if (!pinId || seenPinIds.has(pinId) || !allowedImageUrl(imageUrl)) continue;
    seenPinIds.add(pinId);
    attempts++;

    const dl = await downloadPinterestImage(imageUrl);
    if (!dl) {
      counts.failed++;
      continue;
    }
    try {
      const uploaded = await camClient.typographyUploadReference({
        pinId,
        pinUrl,
        sourceQuery: 'Picked Stage 0 Pinterest reference',
        keywordId: String(row.id),
        bytes: dl.bytes,
        mimeType: dl.mimeType,
        ext: dl.ext
      });
      const state = String(uploaded?.status || '');
      if (state === 'created' || state === 'duplicate') {
        counts[state]++;
        counts.pickedSourceCandidates++;
        spyDb.rememberPins('typography', 'global', [{ pin_url: pinUrl, image_url: imageUrl }]);
      } else {
        counts.failed++;
      }
    } catch (err) {
      if (err?.status === 429) {
        counts.dailyLimitReached = true;
        break;
      }
      counts.failed++;
    }
  }

  const remainingImages = Math.max(0, maxImages - (counts.created + counts.duplicate));
  if (seedOnly || remainingImages <= 0 || counts.dailyLimitReached) {
    return { counts, browserQueries: [] };
  }

  const browserQueries = [];
  for (const row of selected) {
    for (const q of typographySearchQueries(row.keyword)) {
      browserQueries.push({ keywordId: String(row.id), keyword: String(row.keyword), query: q });
    }
  }
  return { counts, browserQueries, remainingImages };
}

export async function ingestTypographyBrowserCandidates({
  camClient,
  spyDb,
  candidates = [],
  maxImages = MAX_TYPOGRAPHY_IMAGES
}) {
  const counts = { created: 0, duplicate: 0, failed: 0, dailyLimitReached: false };
  const seen = new Set();
  let attempts = 0;

  for (const item of candidates) {
    if (attempts >= 24 || counts.created + counts.duplicate >= maxImages) break;
    const pinUrl = pinHistoryKey(item?.pin_url || '');
    const imageUrl = String(item?.image_url || '').trim();
    const pinId = extractPinId(pinUrl);
    if (!pinId || seen.has(pinId) || !allowedImageUrl(imageUrl)) continue;
    if (spyDb.isPinOrAssetSeen('typography', 'global', pinUrl, imageUrl)) continue;
    seen.add(pinId);
    attempts++;

    const dl = await downloadPinterestImage(imageUrl);
    if (!dl) {
      counts.failed++;
      continue;
    }
    try {
      const uploaded = await camClient.typographyUploadReference({
        pinId,
        pinUrl,
        sourceQuery: String(item.sourceQuery || 'Pinterest Spy Typography'),
        keywordId: String(item.keywordId || ''),
        bytes: dl.bytes,
        mimeType: dl.mimeType,
        ext: dl.ext
      });
      const state = String(uploaded?.status || '');
      if (state === 'created' || state === 'duplicate') {
        counts[state]++;
        spyDb.rememberPins('typography', 'global', [{ pin_url: pinUrl, image_url: imageUrl }]);
      } else {
        counts.failed++;
      }
    } catch (err) {
      if (err?.status === 429) {
        counts.dailyLimitReached = true;
        break;
      }
      counts.failed++;
    }
  }
  return counts;
}
