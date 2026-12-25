/* Pinterest v65 Bounded DOM Snapshot, Visible Image Readiness, & Autocomplete/Chips Spy.
 * Exact port of scout.py v65 extract_visible() + extract_pin_links() + wait_for_visible_pin_images().
 */
(() => {
  'use strict';

  const PIN_IMAGE_SELECTOR = 'img[src*="pinimg.com"], img[srcset*="pinimg.com"]';
  const PINIMG_RENDITION_RE = /^(?:originals|[0-9]+x(?:[0-9]+)?(?:_[a-z0-9]+)?)$/i;

  function canonicalPinUrl(href) {
    try {
      const u = new URL(String(href || '').trim(), location.origin);
      const host = u.hostname.replace(/\.$/, '').toLowerCase();
      if (
        u.protocol === 'https:' &&
        (host === 'pinterest.com' || host.endsWith('.pinterest.com')) &&
        u.pathname.startsWith('/pin/')
      ) {
        const m = /^\/pin\/([0-9]{5,25})(?:\/|$)/.exec(u.pathname);
        if (m) return `https://www.pinterest.com/pin/${m[1]}/`;
      }
    } catch {}
    return '';
  }

  function renditionScore(url) {
    try {
      const parts = new URL(url).pathname.split('/').filter(Boolean);
      if (!parts.length) return 0;
      const r = parts[0].toLowerCase();
      if (r === 'originals') return 10000000;
      const m = /^(\d+)x(?:(\d+))?/i.exec(r);
      return m ? Math.max(Number(m[1]) || 0, Number(m[2]) || 0) : 0;
    } catch {
      return -1;
    }
  }

  function assetKey(url) {
    try {
      const u = new URL(url);
      if (!u.hostname.toLowerCase().endsWith('pinimg.com')) return '';
      const parts = u.pathname.split('/').filter(Boolean);
      if (parts.length >= 2 && PINIMG_RENDITION_RE.test(parts[0])) {
        return parts.slice(1).join('/').toLowerCase();
      }
      return parts.join('/').toLowerCase();
    } catch {
      return '';
    }
  }

  function bestSrc(image) {
    const candidates = [];
    const srcset = image.getAttribute('srcset') || '';
    for (const part of srcset.split(',')) {
      const match = part.trim().match(/^(\S+)\s+(\d+)w$/);
      if (match) candidates.push([Number(match[2]), match[1]]);
    }
    candidates.sort((a, b) => b[0] - a[0]);
    return (candidates[0] && candidates[0][1]) || image.currentSrc || image.src || '';
  }

  function extractVisibleSnapshot() {
    const started = performance.now();
    const out = [];
    const seen = new Set();
    const imageGeometryCache = new WeakMap();

    const imageGeometry = (image) => {
      const cached = imageGeometryCache.get(image);
      if (cached) return cached;
      const rect = image.getBoundingClientRect?.() || null;
      const geometry = {
        rect,
        area: rect ? Math.max(0, rect.width) * Math.max(0, rect.height) : 0,
        cx: rect ? rect.left + rect.width / 2 : 0,
        cy: rect ? rect.top + rect.height / 2 : 0
      };
      imageGeometryCache.set(image, geometry);
      return geometry;
    };

    const pinImages = Array.from(document.querySelectorAll(PIN_IMAGE_SELECTOR));

    const chooseLargest = (images) => {
      let best = null;
      let bestArea = -1;
      let bestWidth = -1;
      for (const img of images || []) {
        if (!img) continue;
        const area = imageGeometry(img).area;
        const width = img.naturalWidth || 0;
        if (area > bestArea || (area === bestArea && width > bestWidth)) {
          best = img;
          bestArea = area;
          bestWidth = width;
        }
      }
      return best;
    };

    const localImageForAnchor = (anchor) => {
      let node = anchor;
      for (let depth = 0; node && depth < 10; depth++) {
        const images = Array.from(node.querySelectorAll?.(PIN_IMAGE_SELECTOR) || []);
        const pinLinks = Array.from(node.querySelectorAll?.('a[href*="/pin/"]') || []);
        if (images.length && pinLinks.length >= 1 && pinLinks.length <= 4) {
          return { image: chooseLargest(images), card: node, strategy: 'ancestor' };
        }
        node = node.parentElement;
      }
      return null;
    };

    const rectForAnchor = (anchor) => {
      let node = anchor;
      for (let depth = 0; node && depth < 6; depth++) {
        const rect = node.getBoundingClientRect?.();
        if (rect && rect.width > 8 && rect.height > 8) return rect;
        node = node.parentElement;
      }
      return anchor.getBoundingClientRect?.() || null;
    };

    const nearestImageForAnchor = (anchor) => {
      const anchorRect = rectForAnchor(anchor);
      if (!anchorRect) return null;
      const ax = anchorRect.left + anchorRect.width / 2;
      const ay = anchorRect.top + anchorRect.height / 2;
      let best = null;
      let bestScore = Number.POSITIVE_INFINITY;
      for (const img of pinImages) {
        const geo = imageGeometry(img);
        const rect = geo.rect;
        if (!rect || rect.width < 20 || rect.height < 20) continue;
        const distance = Math.hypot(geo.cx - ax, geo.cy - ay);
        const inside =
          geo.cx >= anchorRect.left - 24 &&
          geo.cx <= anchorRect.right + 24 &&
          geo.cy >= anchorRect.top - 24 &&
          geo.cy <= anchorRect.bottom + 24;
        const score = distance - (inside ? 10000 : 0) - Math.min(geo.area, 200000) / 10000;
        if (score < bestScore) {
          bestScore = score;
          best = img;
        }
      }
      if (!best) return null;
      const bestGeo = imageGeometry(best);
      const dist = Math.hypot(bestGeo.cx - ax, bestGeo.cy - ay);
      const maxDist = Math.max(360, Math.max(anchorRect.width, anchorRect.height) * 2.5);
      return dist <= maxDist ? best : null;
    };

    const collect = (anchor, image, card, strategy) => {
      if (!anchor || !image) return;
      const pinUrl = canonicalPinUrl(anchor.href || anchor.getAttribute('href') || '');
      if (!pinUrl) return;

      const mediaRoot = card || anchor;
      const isVideo = Boolean(
        mediaRoot?.querySelector?.(
          [
            'video',
            '[data-test-id*="video" i]',
            '[data-test-id*="story-pin" i]',
            '[data-test-id*="idea-pin" i]',
            '[aria-label*="video" i]'
          ].join(',')
        )
      );
      if (isVideo) return;

      const src = bestSrc(image);
      if (!src || !src.includes('pinimg.com')) return;
      const key = `${pinUrl}\n${src}`;
      if (seen.has(key)) return;
      seen.add(key);

      const contextText = String(card?.textContent || '').trim().slice(0, 1200) || null;
      out.push({
        pin_url: pinUrl,
        image_url: src,
        alt_text:
          image.alt ||
          image.getAttribute('aria-label') ||
          anchor.getAttribute('aria-label') ||
          null,
        context_text: contextText,
        pairing_strategy: strategy || null
      });
    };

    const anchors = Array.from(document.querySelectorAll('a[href*="/pin/"]'));
    const handled = new Set();

    for (const anchor of anchors) {
      const pinUrl = canonicalPinUrl(anchor.href || anchor.getAttribute('href') || '');
      if (!pinUrl || handled.has(pinUrl)) continue;

      const directImages = Array.from(anchor.querySelectorAll?.(PIN_IMAGE_SELECTOR) || []);
      if (directImages.length) {
        collect(anchor, chooseLargest(directImages), anchor, 'direct');
        handled.add(pinUrl);
        continue;
      }
      const local = localImageForAnchor(anchor);
      if (local?.image) {
        collect(anchor, local.image, local.card, local.strategy);
        handled.add(pinUrl);
        continue;
      }
      const nearest = nearestImageForAnchor(anchor);
      if (nearest) {
        collect(anchor, nearest, anchor.parentElement, 'geometry');
        handled.add(pinUrl);
      }
    }

    for (const img of pinImages) {
      let node = img;
      let anchor = img.closest?.('a[href*="/pin/"]') || null;
      let card = anchor || null;
      for (let depth = 0; !anchor && node && depth < 10; depth++) {
        const links = Array.from(node.querySelectorAll?.('a[href*="/pin/"]') || []);
        if (links.length === 1) {
          anchor = links[0];
          card = node;
          break;
        }
        if (links.length > 4) break;
        node = node.parentElement;
      }
      collect(anchor, img, card, 'image-first');
    }

    // Deduplicate by pin_url keeping highest rendition score + merge pin-link-only placeholders
    const byPin = new Map();
    for (const row of out) {
      const existing = byPin.get(row.pin_url);
      if (!existing) {
        byPin.set(row.pin_url, row);
      } else if (renditionScore(row.image_url) > renditionScore(existing.image_url)) {
        byPin.set(row.pin_url, {
          ...row,
          alt_text: row.alt_text || existing.alt_text,
          context_text: row.context_text || existing.context_text
        });
      }
    }

    for (const anchor of anchors) {
      const pinUrl = canonicalPinUrl(anchor.href || anchor.getAttribute('href') || '');
      if (pinUrl && !byPin.has(pinUrl)) {
        byPin.set(pinUrl, {
          pin_url: pinUrl,
          image_url: '',
          alt_text: anchor.getAttribute('aria-label') || null,
          context_text: null,
          pairing_strategy: 'pin-link-only'
        });
      }
    }

    return {
      candidates: Array.from(byPin.values()),
      elapsedMs: Math.round(performance.now() - started),
      pinLinkCount: byPin.size
    };
  }

  function probeVisibleImages() {
    const pins = document.querySelectorAll('a[href*="/pin/"]').length;
    const images = document.querySelectorAll(PIN_IMAGE_SELECTOR);
    let visible = 0;
    let loaded = 0;
    for (const img of images) {
      const r = img.getBoundingClientRect();
      if (r.width <= 0 || r.height <= 0 || r.top >= window.innerHeight || r.bottom <= 0) {
        continue;
      }
      visible++;
      if (img.complete && img.naturalWidth > 0) loaded++;
      if (visible >= 12) break;
    }
    return { pinLinks: pins, imagesVisible: visible, imagesLoaded: loaded };
  }

  async function waitForVisibleReady(timeoutMs = 5500) {
    const started = Date.now();
    let prevCount = -1;
    let stableSamples = 0;
    let last = { pinLinks: 0, imagesVisible: 0, imagesLoaded: 0, ready: false, waitMs: 0 };

    while (Date.now() - started < timeoutMs) {
      const sample = probeVisibleImages();
      const readyCount = Math.min(2, sample.imagesVisible);
      const ok =
        sample.pinLinks > 0 &&
        sample.imagesVisible > 0 &&
        sample.imagesLoaded >= readyCount;
      if (ok && sample.pinLinks === prevCount) stableSamples++;
      else stableSamples = 0;
      prevCount = sample.pinLinks;
      last = { ...sample, ready: stableSamples >= 2, waitMs: Date.now() - started };
      if (last.ready) break;
      await new Promise((r) => setTimeout(r, 280));
    }
    return last;
  }

  // --- Active Spy: Extract Pinterest Search Autocomplete & Guided Search Chips ---
  function extractSearchSuggestionsAndChips() {
    const currentQuery = new URLSearchParams(location.search).get('q') || '';
    const autocomplete = [];
    const guidedChips = [];

    // 1. Search box autocomplete dropdown rows
    const suggestionSelectors = [
      '[data-test-id*="search-suggestion" i]',
      '[data-test-id*="typeahead" i] [role="option"]',
      '#SuggestionsMenu [role="option"]',
      '[role="listbox"] [role="option"]'
    ];
    for (const sel of suggestionSelectors) {
      for (const node of document.querySelectorAll(sel)) {
        const text = String(node.textContent || '').trim().replace(/\s+/g, ' ');
        if (text.length >= 3 && text.length <= 120 && !autocomplete.includes(text)) {
          autocomplete.push(text);
        }
      }
    }

    // 2. Guided search filter pills / related search links on Pinterest search results
    for (const a of document.querySelectorAll('a[href*="/search/pins/?q="]')) {
      try {
        const u = new URL(a.href, location.origin);
        const q = (u.searchParams.get('q') || '').trim().replace(/\s+/g, ' ');
        if (
          q &&
          q.length >= 3 &&
          q.toLowerCase() !== currentQuery.trim().toLowerCase() &&
          !guidedChips.includes(q)
        ) {
          guidedChips.push(q);
        }
      } catch {}
    }

    return {
      parentKeyword: currentQuery.trim() || null,
      autocomplete: autocomplete.slice(0, 20),
      guidedChips: guidedChips.slice(0, 25)
    };
  }

  // Observe search box autocomplete passively when user types on Pinterest
  let lastSentSig = '';
  let suggestTimer = null;
  function schedulePassiveAutocompletePush() {
    clearTimeout(suggestTimer);
    suggestTimer = setTimeout(() => {
      const found = extractSearchSuggestionsAndChips();
      const combined = [...found.autocomplete, ...found.guidedChips];
      if (!combined.length) return;
      const sig = `${found.parentKeyword || ''}::${combined.slice(0, 12).join('|')}`;
      if (sig === lastSentSig) return;
      lastSentSig = sig;
      try {
        chrome.runtime?.sendMessage?.({
          kind: 'CAM_PINTEREST_PASSIVE_SIGNALS',
          data: found
        });
      } catch {}
    }, 1100);
  }

  document.addEventListener(
    'input',
    (e) => {
      const target = e.target;
      if (
        target instanceof HTMLInputElement &&
        (target.name === 'searchBoxInput' ||
          target.type === 'search' ||
          String(target.getAttribute('aria-label') || '').toLowerCase().includes('search'))
      ) {
        schedulePassiveAutocompletePush();
      }
    },
    { passive: true }
  );

  globalThis.CamPinterestDom = {
    canonicalPinUrl,
    renditionScore,
    assetKey,
    bestSrc,
    extractVisibleSnapshot,
    probeVisibleImages,
    waitForVisibleReady,
    extractSearchSuggestionsAndChips
  };
})();
