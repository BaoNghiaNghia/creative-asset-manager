/* Pinterest Pin Detail High-Resolution Resolver & Related Pin Crawler.
 * Exact port of scout.py choose_pin_detail_candidate() + extract_pin_detail_candidate().
 */
(() => {
  'use strict';

  const SOURCE_PRIORITY = {
    meta: 5,
    jsonld: 4,
    closeup: 3,
    image: 2,
    seed: 1
  };

  function isVideoPinDocument() {
    const ogType = String(
      document.querySelector('meta[property="og:type"]')?.getAttribute('content') || ''
    ).toLowerCase();
    return Boolean(
      document.querySelector('[data-test-id="pin-closeup-video"] video, [data-test-id*="video" i] video') ||
        document.querySelector('meta[property^="og:video"]') ||
        document.querySelector('meta[name="twitter:player"]') ||
        ogType.includes('video')
    );
  }

  function extractDetailImagesFromDom() {
    const out = [];
    const push = (url, source, width = 0, height = 0, altText = null) => {
      if (!url || typeof url !== 'string' || !url.includes('pinimg.com')) return;
      out.push({
        url: url.trim(),
        source,
        width: Number(width || 0),
        height: Number(height || 0),
        alt_text: altText || null
      });
    };

    const metaSelectors = [
      'meta[property="og:image"]',
      'meta[property="og:image:secure_url"]',
      'meta[name="twitter:image"]',
      'meta[name="twitter:image:src"]',
      'meta[itemprop="image"]'
    ];
    for (const sel of metaSelectors) {
      for (const node of document.querySelectorAll(sel)) {
        push(node.getAttribute('content'), 'meta');
      }
    }

    const visitJson = (val) => {
      if (!val) return;
      if (typeof val === 'string') {
        if (val.includes('pinimg.com')) push(val, 'jsonld');
        return;
      }
      if (Array.isArray(val)) {
        for (const child of val) visitJson(child);
        return;
      }
      if (typeof val === 'object') {
        for (const [k, child] of Object.entries(val)) {
          if (['image', 'contentUrl', 'thumbnailUrl', 'url'].includes(k)) visitJson(child);
          else if (typeof child === 'object') visitJson(child);
        }
      }
    };
    for (const node of document.querySelectorAll('script[type="application/ld+json"]')) {
      try {
        visitJson(JSON.parse(node.textContent || 'null'));
      } catch {}
    }

    const closeupSelectors = [
      'img[data-test-id="pin-closeup-image"]',
      '[data-test-id*="closeup" i] img',
      '[data-test-id*="pin" i] img[src*="pinimg.com"]'
    ];
    const seen = new Set();
    for (const sel of closeupSelectors) {
      for (const image of document.querySelectorAll(sel)) {
        if (seen.has(image)) continue;
        seen.add(image);
        const srcset = image.getAttribute('srcset') || '';
        for (const part of srcset.split(',')) {
          const m = part.trim().match(/^(\S+)\s+(\d+)w$/);
          if (m) push(m[1], 'closeup', Number(m[2]), 0, image.alt || null);
        }
        push(
          image.currentSrc || image.src,
          'closeup',
          image.naturalWidth || image.width || 0,
          image.naturalHeight || image.height || 0,
          image.alt || null
        );
      }
    }

    for (const image of document.querySelectorAll('img[src*="pinimg.com"]')) {
      const srcset = image.getAttribute('srcset') || '';
      for (const part of srcset.split(',')) {
        const m = part.trim().match(/^(\S+)\s+(\d+)w$/);
        if (m) push(m[1], 'image', Number(m[2]), 0, image.alt || null);
      }
      push(
        image.currentSrc || image.src,
        'image',
        image.naturalWidth || image.width || 0,
        image.naturalHeight || image.height || 0,
        image.alt || null
      );
    }

    return out;
  }

  function resolveCurrentPinDetail(seed = {}) {
    const gate = globalThis.CamPinterestGate?.detectAccessGate?.();
    if (gate) return { ok: false, gate };

    if (isVideoPinDocument()) {
      return { ok: false, isVideo: true, pin_url: seed.pin_url || location.href };
    }

    const dom = globalThis.CamPinterestDom;
    const pinUrl = dom.canonicalPinUrl(seed.pin_url || location.href) || seed.pin_url;
    const seedImage = String(seed.image_url || '').trim();
    const seedAsset = seedImage ? dom.assetKey(seedImage) : '';

    const rows = extractDetailImagesFromDom();
    const scored = [];

    if (seedImage) {
      scored.push({
        tuple: [seedAsset ? 1 : 0, dom.renditionScore(seedImage), SOURCE_PRIORITY.seed, 0],
        url: seedImage,
        altText: seed.alt_text || null
      });
    }

    for (const row of rows) {
      const rowAsset = dom.assetKey(row.url);
      if (!rowAsset) continue;
      const sameAsset = seedAsset && rowAsset === seedAsset ? 1 : 0;
      const rend = dom.renditionScore(row.url);
      const prio = SOURCE_PRIORITY[row.source] || 0;
      const area = Math.max(0, row.width) * Math.max(0, row.height);
      scored.push({
        tuple: [sameAsset, rend, prio, area],
        url: row.url,
        altText: row.alt_text || null
      });
    }

    if (!scored.length) {
      return { ok: false, missingImage: true, pin_url: pinUrl };
    }

    scored.sort((a, b) => {
      for (let i = 0; i < 4; i++) {
        if (b.tuple[i] !== a.tuple[i]) return b.tuple[i] - a.tuple[i];
      }
      return 0;
    });

    const winner = scored[0];
    const pageTitle = document.querySelector('h1')?.textContent?.trim() || null;

    return {
      ok: true,
      candidate: {
        pin_url: pinUrl,
        image_url: winner.url,
        alt_text: winner.altText || seed.alt_text || pageTitle || null,
        context_text: seed.context_text || pageTitle || null
      }
    };
  }

  // Listen to background worker RPC commands on Search & Detail tabs
  chrome.runtime?.onMessage?.addListener?.((msg, _sender, sendResponse) => {
    if (!msg || msg.kind !== 'CAM_PIN_TAB_CMD') return false;

    (async () => {
      const dom = globalThis.CamPinterestDom;
      const gateMod = globalThis.CamPinterestGate;
      const cmd = msg.cmd;

      if (cmd === 'CHECK_GATE') {
        return { ok: true, gate: gateMod.detectAccessGate() };
      }

      if (cmd === 'WAIT_AND_SNAPSHOT') {
        const gate = gateMod.detectAccessGate();
        if (gate) return { ok: false, gate };
        const readiness = await dom.waitForVisibleReady(msg.timeoutMs || 5500);
        const gateAfter = gateMod.detectAccessGate();
        if (gateAfter) return { ok: false, gate: gateAfter };
        const snap = dom.extractVisibleSnapshot();
        const suggestions = dom.extractSearchSuggestionsAndChips();
        return {
          ok: true,
          readiness,
          candidates: snap.candidates,
          pinLinkCount: snap.pinLinkCount,
          elapsedMs: snap.elapsedMs,
          suggestions
        };
      }

      if (cmd === 'SCROLL_STEP') {
        const steps = Number(msg.steps || 3);
        const minPx = Number(msg.minPx || 420);
        const maxPx = Number(msg.maxPx || 700);
        const pauseMin = Number(msg.pauseMinMs || 550);
        const pauseMax = Number(msg.pauseMaxMs || 950);
        for (let i = 0; i < steps; i++) {
          const delta = Math.floor(minPx + Math.random() * (maxPx - minPx));
          window.scrollBy({ top: delta, behavior: 'smooth' });
          const wait = Math.floor(pauseMin + Math.random() * (pauseMax - pauseMin));
          await new Promise((r) => setTimeout(r, wait));
        }
        const readiness = await dom.waitForVisibleReady(3200);
        const snap = dom.extractVisibleSnapshot();
        return {
          ok: true,
          readiness,
          candidates: snap.candidates,
          pinLinkCount: snap.pinLinkCount
        };
      }

      if (cmd === 'RESOLVE_DETAIL') {
        await new Promise((r) => setTimeout(r, msg.settleMs || 1100));
        return resolveCurrentPinDetail(msg.seed || {});
      }

      if (cmd === 'COLLECT_RELATED') {
        const limit = Math.max(1, Math.min(200, Number(msg.limit || 60)));
        const seedKey = dom.canonicalPinUrl(msg.seed?.pin_url || location.href);
        const gate = gateMod.detectAccessGate();
        if (gate) return { ok: false, gate };

        const collected = new Map();
        const maxScrolls = Math.min(35, Math.max(6, Math.ceil(limit / 5)));

        for (let step = 0; step <= maxScrolls; step++) {
          const snap = dom.extractVisibleSnapshot();
          for (const row of snap.candidates) {
            if (!row.pin_url || row.pin_url === seedKey) continue;
            if (!collected.has(row.pin_url)) collected.set(row.pin_url, row);
            if (collected.size >= limit) break;
          }
          if (collected.size >= limit || step >= maxScrolls) break;
          window.scrollBy({ top: 580 + Math.floor(Math.random() * 220), behavior: 'smooth' });
          await new Promise((r) => setTimeout(r, 700 + Math.floor(Math.random() * 350)));
          await dom.waitForVisibleReady(2200);
        }
        return { ok: true, candidates: Array.from(collected.values()).slice(0, limit) };
      }

      return { ok: false, error: `Unknown tab command: ${cmd}` };
    })()
      .then((res) => sendResponse(res))
      .catch((err) => sendResponse({ ok: false, error: String(err?.message || err) }));

    return true;
  });

  globalThis.CamPinterestDetail = {
    isVideoPinDocument,
    resolveCurrentPinDetail
  };
})();
