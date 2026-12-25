/* Cap Stack conservative negative feedback filter (URL, distinctive caption Jaccard,
 * and 64-bit dHash + 8x8 RGB perceptual near-duplicate check).
 * Exact port of cap_stack_feedback.py.
 */
import { extractPinId, pinimgAssetKey, pinimgThumbnail236 } from '../pinterest-utils.mjs';

const STOP_WORDS = new Set(
  `cap caps baseball hat hats stack stacked stacking pile piles photo image pin
   pinterest of on a an the and with for to by in from some set collection
   picture product snapback trucker visible brim brims two three four five six
   photograph shot this these those new ideas fashion style 2 3 4 5 6`
    .trim()
    .split(/\s+/)
);

export function distinctiveWords(text) {
  const matches = String(text || '').toLowerCase().match(/[a-z0-9]+/g) || [];
  return new Set(matches.filter((w) => w.length >= 4 && !STOP_WORDS.has(w)));
}

export function captionIsNearDuplicate(setA, setB) {
  if (setA.size < 3 || setB.size < 3) return false;
  let inter = 0;
  for (const w of setA) if (setB.has(w)) inter++;
  if (inter < 3) return false;
  const union = setA.size + setB.size - inter;
  return union > 0 && inter / union >= 0.78;
}

export function hammingDistance64Hex(hexA, hexB) {
  try {
    let xor = BigInt(`0x${hexA}`) ^ BigInt(`0x${hexB}`);
    let bits = 0;
    while (xor > 0n) {
      xor &= xor - 1n;
      bits++;
    }
    return bits;
  } catch {
    return 64;
  }
}

export function visuallyNearDuplicate(fpA, fpB) {
  if (!fpA?.dhashHex || !fpB?.dhashHex) return false;
  const ham = hammingDistance64Hex(fpA.dhashHex, fpB.dhashHex);
  if (ham > 5) return false;
  const rgbDiff =
    Math.abs((fpA.rgb?.[0] || 0) - (fpB.rgb?.[0] || 0)) +
    Math.abs((fpA.rgb?.[1] || 0) - (fpB.rgb?.[1] || 0)) +
    Math.abs((fpA.rgb?.[2] || 0) - (fpB.rgb?.[2] || 0));
  return rgbDiff <= 75;
}

export function createCapStackFeedbackFilter(rejectedSeeds = [], approvedSeeds = [], spyDb = null) {
  const badPins = new Set();
  const badAssets = new Set();
  const badCaptions = [];
  const rejectedAssetKeys = [];

  const goodCaptions = (approvedSeeds || [])
    .map((r) => distinctiveWords(r?.alt_text))
    .filter((s) => s.size > 0);

  for (const row of (rejectedSeeds || []).slice(0, 24)) {
    const pinId = extractPinId(row?.pin_url || '');
    const asset = pinimgAssetKey(row?.image_url || '');
    if (pinId) badPins.add(pinId);
    if (asset) {
      badAssets.add(asset);
      rejectedAssetKeys.push({ assetKey: asset, thumbnailUrl: pinimgThumbnail236(row.image_url) });
    }
    const words = distinctiveWords(row?.alt_text);
    if (words.size) badCaptions.push(words);
  }

  function quicklyRejected(candidate) {
    const pinId = extractPinId(candidate?.pin_url || '');
    const asset = pinimgAssetKey(candidate?.image_url || '');
    if ((pinId && badPins.has(pinId)) || (asset && badAssets.has(asset))) return true;
    const words = distinctiveWords(candidate?.alt_text);
    if (!words.size) return false;
    if (goodCaptions.some((good) => captionIsNearDuplicate(words, good))) return false;
    return badCaptions.some((bad) => captionIsNearDuplicate(words, bad));
  }

  function filterWithCachedHashes(candidates) {
    const kept = [];
    const excluded = [];
    const rejectedFps = spyDb
      ? rejectedAssetKeys.map((r) => spyDb.getFingerprint(r.assetKey)).filter(Boolean)
      : [];

    for (const row of candidates || []) {
      if (quicklyRejected(row)) {
        excluded.push(row);
        continue;
      }
      if (rejectedFps.length && spyDb && row?.image_url) {
        const candFp = spyDb.getFingerprint(row.image_url);
        if (candFp && rejectedFps.some((rej) => visuallyNearDuplicate(candFp, rej))) {
          excluded.push(row);
          continue;
        }
      }
      kept.push(row);
    }
    return { kept, excluded };
  }

  function missingThumbnailsForHashing() {
    if (!spyDb) return [];
    return rejectedAssetKeys.filter((r) => r.thumbnailUrl && !spyDb.getFingerprint(r.assetKey));
  }

  return {
    quicklyRejected,
    filterWithCachedHashes,
    missingThumbnailsForHashing
  };
}
