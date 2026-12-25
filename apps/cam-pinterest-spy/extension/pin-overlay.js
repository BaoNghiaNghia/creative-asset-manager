/* Optional In-Page Pin Card Spy Overlay (1-Click Pick & Live Quote+Volume+TM Check).
 * Activates unobtrusively on hover over Pinterest Pin cards when enabled in settings.
 */
(() => {
  'use strict';

  let overlayEnabled = true;

  // Sync overlay toggle from local server config via background
  function refreshConfig() {
    chrome.runtime?.sendMessage?.(
      { kind: 'CAM_PINTEREST_REQ', data: { type: 'getAutoSummary' } },
      (res) => {
        if (chrome.runtime.lastError) return;
        const flag = res?.health?.config?.pinOverlayEnabled;
        if (typeof flag === 'boolean') overlayEnabled = flag;
      }
    );
  }
  refreshConfig();
  setInterval(refreshConfig, 25000);

  // Floating hover toolbar (single DOM node, zero mutation to Pinterest virtualized React cards!)
  const bar = document.createElement('div');
  bar.id = 'cam-pin-hover-spy-bar';
  bar.style.cssText = [
    'position:fixed',
    'z-index:2147483645',
    'display:none',
    'gap:5px',
    'align-items:center',
    'padding:4px 7px',
    'border-radius:8px',
    'background:rgba(38,10,23,0.92)',
    'border:1px solid #a83c67',
    'color:#fff5f8',
    'font:700 11px/1.2 Inter,"Segoe UI",system-ui,sans-serif',
    'box-shadow:0 6px 18px rgba(0,0,0,0.42)',
    'pointer-events:auto'
  ].join(';');

  bar.innerHTML = `
    <span id="cam-pin-res" style="padding:2px 5px;border-radius:4px;background:#5e1c37;color:#ffd8e7;font-size:10px">PIN</span>
    <button id="cam-btn-ocr" type="button" style="border:0;border-radius:5px;background:#ffeaf1;color:#681233;font-weight:800;font-size:10.5px;padding:3px 6px;cursor:pointer">🔍 Quote+Vol</button>
    <button id="cam-btn-pick" type="button" style="border:0;border-radius:5px;background:#26533b;color:#b8ffda;font-weight:800;font-size:10.5px;padding:3px 6px;cursor:pointer">⭐ Pick</button>
    <span id="cam-pin-toast" style="font-size:10px;color:#ffe299;max-width:210px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap"></span>
  `;
  document.documentElement.appendChild(bar);

  const elRes = bar.querySelector('#cam-pin-res');
  const btnOcr = bar.querySelector('#cam-btn-ocr');
  const btnPick = bar.querySelector('#cam-btn-pick');
  const elToast = bar.querySelector('#cam-pin-toast');

  let activePin = null;
  let hideTimer = null;

  function findPinFromTarget(target) {
    if (!(target instanceof Element)) return null;
    if (bar.contains(target)) return 'KEEP';
    const anchor =
      target.closest('a[href*="/pin/"]') ||
      target.closest('[data-test-id="pin"], [data-test-id="pinWrapper"]')?.querySelector('a[href*="/pin/"]');
    if (!anchor) return null;
    const dom = globalThis.CamPinterestDom;
    if (!dom) return null;
    const pinUrl = dom.canonicalPinUrl(anchor.href || anchor.getAttribute('href') || '');
    if (!pinUrl) return null;
    const card = anchor.closest('[data-test-id="pin"], [data-test-id="pinWrapper"]') || anchor.parentElement || anchor;
    const img =
      card.querySelector('img[src*="pinimg.com"], img[srcset*="pinimg.com"]') ||
      anchor.querySelector('img[src*="pinimg.com"], img[srcset*="pinimg.com"]');
    if (!img) return null;
    const imageUrl = dom.bestSrc(img);
    if (!imageUrl) return null;
    const rect = img.getBoundingClientRect();
    if (rect.width < 90 || rect.height < 90) return null;
    const score = dom.renditionScore(imageUrl);
    return {
      pin_url: pinUrl,
      image_url: imageUrl,
      alt_text: img.alt || anchor.getAttribute('aria-label') || null,
      context_text: String(card.textContent || '').trim().slice(0, 600) || null,
      tier: score >= 10000000 ? 'ORIG' : score > 0 ? `${score}w` : 'PIN',
      rect
    };
  }

  document.addEventListener(
    'mouseover',
    (e) => {
      if (!overlayEnabled) {
        bar.style.display = 'none';
        return;
      }
      const found = findPinFromTarget(e.target);
      if (found === 'KEEP') {
        clearTimeout(hideTimer);
        return;
      }
      if (!found) {
        clearTimeout(hideTimer);
        hideTimer = setTimeout(() => {
          bar.style.display = 'none';
        }, 350);
        return;
      }
      clearTimeout(hideTimer);
      if (!activePin || activePin.pin_url !== found.pin_url) {
        elToast.textContent = '';
      }
      activePin = found;
      elRes.textContent = found.tier;
      const top = Math.max(8, Math.min(window.innerHeight - 40, found.rect.top + 8));
      const left = Math.max(8, Math.min(window.innerWidth - 260, found.rect.left + 8));
      bar.style.top = `${top}px`;
      bar.style.left = `${left}px`;
      bar.style.display = 'flex';
    },
    { passive: true }
  );

  btnPick.addEventListener('click', (e) => {
    e.preventDefault();
    e.stopPropagation();
    if (!activePin) return;
    elToast.textContent = 'Đang lưu...';
    chrome.runtime.sendMessage(
      {
        kind: 'CAM_PINTEREST_REQ',
        data: {
          type: 'manualPinAction',
          action: 'pick_pin',
          pin: activePin,
          sourceQuery: new URLSearchParams(location.search).get('q') || 'manual-hover'
        }
      },
      (res) => {
        elToast.textContent = res?.ok ? '✓ Đã Pick + xếp Deep-Dive' : `Lỗi: ${res?.error || 'offline'}`;
      }
    );
  });

  btnOcr.addEventListener('click', (e) => {
    e.preventDefault();
    e.stopPropagation();
    if (!activePin) return;
    btnOcr.disabled = true;
    elToast.textContent = 'Đang đọc Quote & Volume...';
    chrome.runtime.sendMessage(
      {
        kind: 'CAM_PINTEREST_REQ',
        data: {
          type: 'manualPinAction',
          action: 'extract_quote_now',
          pin: activePin,
          sourceQuery: new URLSearchParams(location.search).get('q') || 'manual-ocr'
        }
      },
      (res) => {
        btnOcr.disabled = false;
        if (!res?.ok) {
          elToast.textContent = `Lỗi: ${res?.error || 'offline'}`;
          return;
        }
        const out = res.outcome || {};
        if (out.volumes?.length) {
          const top = out.volumes[0];
          const tmTag = top.tmRisk === 'potential_conflict' ? ' ⚠TM' : '';
          elToast.textContent = `"${top.quote}" (${top.searchVolume}/mo${tmTag})`;
          elToast.title = out.volumes.map((v) => `${v.quote}: ${v.searchVolume}/mo [${v.tmRisk}]`).join('\n');
        } else if (out.quotes?.length) {
          elToast.textContent = `"${out.quotes[0]}" (${out.reason || 'đã lưu'})`;
        } else {
          elToast.textContent = out.reason === 'not_target_cap' ? 'Không phải mũ quote' : 'Không thấy chữ mới';
        }
      }
    );
  });
})();
