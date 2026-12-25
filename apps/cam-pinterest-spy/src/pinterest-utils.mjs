/* Pure Pinterest URL, rendition, search query, synthetic metadata, and origin helpers. */

export const CLIENT_VERSION = 'rrugc-scout-v66-spy-ext-1.0.0';

export const SCOUT_PACES = Object.freeze({
  careful: Object.freeze({
    name: 'careful',
    initialDwellMs: [3800, 5800],
    inspectDwellMs: [1200, 2200],
    submitBatchSize: 3,
    submitPauseMs: [1250, 2300],
    scrollStepPx: [420, 700],
    scrollStepsPerBatch: [3, 5],
    scrollStepPauseMs: [550, 950],
    keywordPauseMs: [3000, 5000],
    pinDetailPauseMs: [950, 1750],
    productCooldownMs: [2500, 4000]
  }),
  balanced: Object.freeze({
    name: 'balanced',
    initialDwellMs: [2500, 4000],
    inspectDwellMs: [900, 1600],
    submitBatchSize: 4,
    submitPauseMs: [900, 1600],
    scrollStepPx: [650, 950],
    scrollStepsPerBatch: [2, 3],
    scrollStepPauseMs: [450, 850],
    keywordPauseMs: [1800, 3000],
    pinDetailPauseMs: [700, 1300],
    productCooldownMs: [1800, 3000]
  })
});

const PIN_PATH_RE = /^\/pin\/([0-9]{5,25})(?:\/|$)/;
const PINIMG_RENDITION_SEGMENT = /^(?:originals|[0-9]+x(?:[0-9]+)?(?:_[a-z0-9]+)?)$/i;

export const SYNTHETIC_METADATA_PATTERNS = [
  /\bai[- ]generated\b/i,
  /\bartificial intelligence\b/i,
  /\bmidjourney\b/i,
  /\bstable diffusion\b/i,
  /\bdall[- ]?e\b/i,
  /\bflux ai\b/i,
  /\bleonardo ai\b/i,
  /\bideogram\b/i,
  /\bdigital (?:art|illustration)\b/i,
  /\b3d (?:render|rendering|art)\b/i,
  /\bcgi\b/i,
  /\bconcept art\b/i,
  /\bvector (?:art|illustration)\b/i,
  /\banime\b/i,
  /\bcartoon\b/i,
  /\bgenerative art\b/i,
  /\bai art\b/i,
  /\bprompt\b/i
];

const HAND_HELD_QUERY_MARKERS = [
  'held in hand',
  'hand holding',
  'holding hat',
  'holding cap',
  'in hand'
];

const HUMAN_QUERY_MARKERS = [
  'person',
  'woman',
  'women',
  'man',
  'men',
  'girl',
  'guy',
  'selfie',
  'wearing',
  'couple',
  'family',
  'mom',
  'dad',
  'customer'
];

const QUALITY_QUERY_SUFFIX = 'real person wearing candid lifestyle photo';

export function allowedPinUrl(value) {
  try {
    const u = new URL(String(value || '').trim());
    const host = u.hostname.replace(/\.$/, '').toLowerCase();
    return (
      u.protocol === 'https:' &&
      !u.username &&
      !u.password &&
      (host === 'pinterest.com' || host.endsWith('.pinterest.com')) &&
      PIN_PATH_RE.test(u.pathname)
    );
  } catch {
    return false;
  }
}

const FAST_PIN_URL_RE = /^https:\/\/(?:[a-z0-9-]+\.)?pinterest\.com\/pin\/([0-9]{5,25})\/?(?:[?#].*)?$/i;

export function extractPinId(value) {
  const raw = String(value || '').trim();
  const fast = FAST_PIN_URL_RE.exec(raw);
  if (fast) return fast[1];
  if (!allowedPinUrl(raw)) return '';
  try {
    const u = new URL(raw);
    return PIN_PATH_RE.exec(u.pathname)?.[1] || '';
  } catch {
    return '';
  }
}

export function pinHistoryKey(value) {
  const raw = String(value || '').trim();
  const fast = FAST_PIN_URL_RE.exec(raw);
  if (fast) return `https://www.pinterest.com/pin/${fast[1]}/`;
  const id = extractPinId(raw);
  if (id) return `https://www.pinterest.com/pin/${id}/`;
  try {
    const u = new URL(raw);
    const host = u.hostname.replace(/\.$/, '').toLowerCase();
    if (
      u.protocol === 'https:' &&
      (host === 'pinterest.com' || host.endsWith('.pinterest.com')) &&
      u.pathname.startsWith('/pin/')
    ) {
      return `https://www.pinterest.com${u.pathname.replace(/\/+$/, '')}/`;
    }
  } catch {}
  return '';
}

export function allowedImageUrl(value) {
  try {
    const u = new URL(String(value || '').trim());
    const host = u.hostname.replace(/\.$/, '').toLowerCase();
    return (
      u.protocol === 'https:' &&
      !u.username &&
      !u.password &&
      (host === 'pinimg.com' || host.endsWith('.pinimg.com'))
    );
  } catch {
    return false;
  }
}

export function pinimgAssetKey(value) {
  if (!allowedImageUrl(value)) return '';
  try {
    const u = new URL(String(value).trim());
    const parts = u.pathname.split('/').filter(Boolean);
    if (parts.length >= 2 && PINIMG_RENDITION_SEGMENT.test(parts[0])) {
      return parts.slice(1).join('/').toLowerCase();
    }
    return parts.join('/').toLowerCase();
  } catch {
    return '';
  }
}

export function pinimgRenditionScore(value) {
  if (!allowedImageUrl(value)) return -1;
  try {
    const parts = new URL(String(value).trim()).pathname.split('/').filter(Boolean);
    if (!parts.length) return 0;
    const rendition = parts[0].toLowerCase();
    if (rendition === 'originals') return 10_000_000;
    const m = /^(\d+)x(?:(\d+))?/i.exec(rendition);
    if (!m) return 0;
    return Math.max(Number(m[1]) || 0, Number(m[2]) || 0);
  } catch {
    return -1;
  }
}

export function pinimgThumbnail236(value) {
  const asset = pinimgAssetKey(value);
  if (!asset || !/\.(?:jpe?g|png|webp)$/i.test(asset)) return '';
  return `https://i.pinimg.com/236x/${asset}`;
}

export function qualitySearchQuery(value) {
  const clean = String(value || '').trim().replace(/\s+/g, ' ');
  if (!clean) return '';
  const lowered = ` ${clean.toLowerCase()} `;
  if (HAND_HELD_QUERY_MARKERS.some((m) => lowered.includes(m))) {
    if (!lowered.includes('real human hand')) {
      return `${clean} real human hand product review`;
    }
    return clean;
  }
  const hasPhotoContext = ['photo', 'photography', 'candid', 'lifestyle'].some((m) =>
    lowered.includes(m)
  );
  const hasHumanContext = HUMAN_QUERY_MARKERS.some((m) => lowered.includes(` ${m} `) || lowered.includes(m));
  if (hasPhotoContext) {
    if (lowered.includes('candid') || lowered.includes('lifestyle')) return clean;
    if (!hasHumanContext) return `${clean} real person product review`;
    return clean;
  }
  return `${clean} ${QUALITY_QUERY_SUFFIX}`;
}

export function syntheticMetadataReason(candidate) {
  const text = [candidate?.alt_text, candidate?.altText, candidate?.context_text, candidate?.contextText]
    .filter(Boolean)
    .join(' ');
  if (!text) return null;
  for (const pattern of SYNTHETIC_METADATA_PATTERNS) {
    if (pattern.test(text)) return pattern.source;
  }
  return null;
}

export function normalizeCandidate(raw) {
  const pinUrl = pinHistoryKey(raw?.pin_url || raw?.pinUrl || '');
  const imageUrl = String(raw?.image_url || raw?.imageUrl || '').trim();
  if (raw?.is_video === true || raw?.isVideo === true) return null;
  if (!pinUrl || !allowedPinUrl(pinUrl) || pinUrl.length > 2048) return null;
  if (imageUrl && (!allowedImageUrl(imageUrl) || imageUrl.length > 4096)) return null;
  const altText = String(raw?.alt_text ?? raw?.altText ?? '').trim().slice(0, 500) || null;
  const contextText = String(raw?.context_text ?? raw?.contextText ?? '').trim().slice(0, 1200) || null;
  return {
    pin_url: pinUrl,
    image_url: imageUrl,
    alt_text: altText,
    context_text: contextText
  };
}

export function trustedSpyOrigin(origin, port, pairedExtensionId = '') {
  if (!origin) return true;
  if (origin === `http://127.0.0.1:${port}` || origin === `http://localhost:${port}`) return true;
  const match = /^chrome-extension:\/\/([a-p]{32})$/.exec(origin);
  if (!match) return false;
  if (!/^[a-p]{32}$/.test(String(pairedExtensionId || ''))) return true;
  return match[1] === pairedExtensionId;
}
