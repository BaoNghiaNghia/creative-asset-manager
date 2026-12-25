/* Content Script DOM & Pin Detail Resolver Unit Tests (pinterest-gate.js, pinterest-dom.js, pinterest-detail.js). */
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import vm from 'node:vm';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');

function loadContentScripts(mockEnv) {
  const ctx = vm.createContext({
    window: mockEnv.window,
    document: mockEnv.document,
    location: mockEnv.location,
    performance: { now: () => Date.now() },
    URL,
    URLSearchParams,
    HTMLInputElement: class HTMLInputElement {},
    Element: class Element {},
    chrome: { runtime: { onMessage: { addListener: () => {} }, sendMessage: () => {} } },
    setTimeout,
    clearTimeout
  });
  ctx.globalThis = ctx;
  for (const f of ['pinterest-gate.js', 'pinterest-dom.js', 'pinterest-detail.js']) {
    const code = fs.readFileSync(path.join(ROOT, 'extension', f), 'utf8');
    new vm.Script(code, { filename: f }).runInContext(ctx);
  }
  return ctx;
}

test('6. Content Scripts: v65 DOM snapshot, video exclusion, detail asset-key lock & autocomplete spy', () => {
  const anchor1 = {
    href: 'https://www.pinterest.com/pin/111222333444/',
    getAttribute: (k) => (k === 'href' ? '/pin/111222333444/' : null),
    querySelectorAll: (sel) => (sel.includes('pinimg.com') ? [img1] : []),
    querySelector: () => null,
    getBoundingClientRect: () => ({ left: 10, top: 20, right: 210, bottom: 260, width: 200, height: 240 })
  };
  const img1 = {
    src: 'https://i.pinimg.com/236x/aa/bb/target.jpg',
    currentSrc: '',
    alt: 'Funny Embroidered Trucker Hat',
    naturalWidth: 236,
    getAttribute: (k) =>
      k === 'srcset'
        ? 'https://i.pinimg.com/236x/aa/bb/target.jpg 236w, https://i.pinimg.com/736x/aa/bb/target.jpg 736w'
        : null,
    getBoundingClientRect: () => ({ left: 10, top: 20, right: 210, bottom: 260, width: 200, height: 240 }),
    closest: () => anchor1
  };

  // Video Pin should be excluded
  const videoAnchor = {
    href: 'https://www.pinterest.com/pin/999888777666/',
    getAttribute: () => null,
    querySelectorAll: () => [videoImg],
    querySelector: (sel) => (sel.includes('video') ? {} : null),
    getBoundingClientRect: () => ({ left: 250, top: 20, right: 450, bottom: 260, width: 200, height: 240 })
  };
  const videoImg = {
    src: 'https://i.pinimg.com/236x/cc/dd/vid.jpg',
    getAttribute: () => null,
    getBoundingClientRect: () => ({ left: 250, top: 20, right: 450, bottom: 260, width: 200, height: 240 }),
    closest: () => videoAnchor
  };

  // Search autocomplete & guided chip nodes
  const suggestOption = { textContent: '  funny trucker hat quotes  ' };
  const guidedLink = { href: 'https://www.pinterest.com/search/pins/?q=vintage%20cowboy%20trucker%20hat' };

  // Detail page meta + unrelated higher-res related pin image (must NOT hijack seed asset!)
  const ogImageMeta = {
    getAttribute: (k) => (k === 'content' ? 'https://i.pinimg.com/originals/aa/bb/target.jpg' : null)
  };
  const unrelatedOtherPinImg = {
    src: 'https://i.pinimg.com/originals/ff/ee/other_related_pin.jpg',
    currentSrc: 'https://i.pinimg.com/originals/ff/ee/other_related_pin.jpg',
    naturalWidth: 2400,
    naturalHeight: 2400,
    alt: 'Unrelated giant image',
    getAttribute: () => ''
  };

  const ctx = loadContentScripts({
    location: {
      origin: 'https://www.pinterest.com',
      href: 'https://www.pinterest.com/search/pins/?q=trucker%20hat',
      search: '?q=trucker%20hat'
    },
    window: {
      innerWidth: 1440,
      innerHeight: 900,
      getComputedStyle: () => ({ display: 'block', visibility: 'visible', opacity: '1' })
    },
    document: {
      body: { innerText: 'Pinterest search results' },
      addEventListener: () => {},
      querySelector: (sel) => (sel === 'h1' ? { textContent: 'Funny Hat Detail' } : null),
      querySelectorAll: (sel) => {
        if (sel === 'a[href*="/pin/"]') return [anchor1, videoAnchor];
        if (sel.includes('img[src*="pinimg.com"]')) return [img1, unrelatedOtherPinImg];
        if (sel.includes('search-suggestion')) return [suggestOption];
        if (sel === 'a[href*="/search/pins/?q="]') return [guidedLink];
        if (sel === 'meta[property="og:image"]') return [ogImageMeta];
        return [];
      }
    }
  });

  // 1. Gate is clear
  assert.equal(ctx.CamPinterestGate.detectAccessGate(), null);

  // 2. Snapshot upgrades 236x -> 736x from srcset and excludes video Pin
  const snap = ctx.CamPinterestDom.extractVisibleSnapshot();
  const withImage = snap.candidates.filter((c) => c.image_url);
  assert.equal(withImage.length, 1);
  assert.equal(withImage[0].pin_url, 'https://www.pinterest.com/pin/111222333444/');
  assert.equal(withImage[0].image_url, 'https://i.pinimg.com/736x/aa/bb/target.jpg');

  // 3. Autocomplete & Guided Chips extraction
  const chips = JSON.parse(JSON.stringify(ctx.CamPinterestDom.extractSearchSuggestionsAndChips()));
  assert.equal(chips.parentKeyword, 'trucker hat');
  assert.deepEqual(chips.autocomplete, ['funny trucker hat quotes']);
  assert.deepEqual(chips.guidedChips, ['vintage cowboy trucker hat']);

  // 4. Pin Detail resolver upgrades to `originals/aa/bb/target.jpg` and refuses `other_related_pin.jpg`!
  const detail = ctx.CamPinterestDetail.resolveCurrentPinDetail(withImage[0]);
  assert.equal(detail.ok, true);
  assert.equal(detail.candidate.image_url, 'https://i.pinimg.com/originals/aa/bb/target.jpg');
});
