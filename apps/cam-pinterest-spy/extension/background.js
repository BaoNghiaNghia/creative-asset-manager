/* CAM Pinterest Spy MV3 Background Service Worker Entrypoint.
 * Matches CAM Gemini ImageGen Extension toolbar-dock toggle + live tab auto-injection.
 */
'use strict';

if (typeof importScripts === 'function') {
  importScripts('auto-pinterest-runtime.js');
}

const runtime = globalThis.CamPinterestRuntime;
const CONTENT_FILES = [
  'pinterest-gate.js',
  'pinterest-dom.js',
  'pinterest-detail.js',
  'pin-overlay.js',
  'right-dock.js'
];

async function announceExtensionId() {
  try {
    await runtime.apiRequest('config', { pairedExtensionId: chrome.runtime.id });
  } catch {}
}

async function ensureDockInjectedOnPinterestTabs() {
  try {
    const tabs = await chrome.tabs.query({ url: ['https://www.pinterest.com/*', 'https://*.pinterest.com/*'] });
    for (const tab of tabs) {
      if (!Number.isInteger(tab.id) || tab.status !== 'complete') continue;
      const ping = await chrome.tabs
        .sendMessage(tab.id, { type: 'CAM_PINTEREST_DOCK_OPEN' })
        .catch(() => null);
      if (ping?.ok !== true) {
        await chrome.scripting
          .executeScript({ target: { tabId: tab.id }, files: CONTENT_FILES })
          .catch(() => {});
      }
    }
  } catch {}
}

void announceExtensionId();
chrome.sidePanel?.setPanelBehavior?.({ openPanelOnActionClick: false }).catch(() => {});

chrome.runtime.onInstalled?.addListener?.(() => {
  void announceExtensionId();
  chrome.sidePanel?.setPanelBehavior?.({ openPanelOnActionClick: false }).catch(() => {});
  void ensureDockInjectedOnPinterestTabs();
});

chrome.runtime.onStartup?.addListener?.(() => {
  void announceExtensionId();
  void ensureDockInjectedOnPinterestTabs();
});

// Toolbar toggles the in-page Right Dock on Pinterest; opens Side Panel outside Pinterest (exact Gemini pattern).
chrome.action?.onClicked?.addListener?.((tab) => {
  if (!Number.isInteger(tab?.id)) return;
  const url = String(tab.url || '');
  if (!/^https:\/\/([a-z0-9-]+\.)?pinterest\.com\//i.test(url)) {
    chrome.sidePanel?.open?.({ tabId: tab.id }).catch(() => {
      chrome.tabs.create({ url: 'https://www.pinterest.com/' });
    });
    return;
  }
  (async () => {
    try {
      const r = await chrome.tabs
        .sendMessage(tab.id, { type: 'CAM_PINTEREST_DOCK_TOGGLE' })
        .catch(() => null);
      if (r?.ok !== true) {
        await chrome.scripting.executeScript({ target: { tabId: tab.id }, files: CONTENT_FILES });
        await chrome.tabs.sendMessage(tab.id, { type: 'CAM_PINTEREST_DOCK_OPEN' }).catch(() => {});
      }
    } catch {}
  })();
});

// Keepalive & SQLite recovery alarm
chrome.alarms?.onAlarm?.addListener?.((alarm) => {
  if (alarm?.name === 'CAM_PINTEREST_SPY_KEEPALIVE_V1') {
    void runtime.onAlarm();
  }
});

// Authoritative status port for Right Dock & Side Panel
chrome.runtime.onConnect?.addListener?.((port) => {
  if (port.name !== 'CAM_PINTEREST_SPY_STATUS_V1') return;
  runtime.registerPort(port);
  port.onMessage.addListener((msg) => {
    if (msg?.type === 'getAutoSummary') {
      port.postMessage({ ok: true, auto: runtime.getSummary() });
    }
  });
});

// Command & Active Spy Message Router
chrome.runtime.onMessage?.addListener?.((msg, sender, sendResponse) => {
  if (!msg) return false;

  if (msg.kind === 'CAM_PINTEREST_PASSIVE_SIGNALS') {
    const d = msg.data || {};
    const words = [...(d.autocomplete || []), ...(d.guidedChips || [])];
    if (words.length) {
      runtime
        .apiRequest('spy/signals', {
          sourceKind: d.autocomplete?.length ? 'autocomplete' : 'guided_chip',
          parentKeyword: d.parentKeyword || null,
          originPinUrl: sender?.tab?.url || null,
          keywords: words
        })
        .catch(() => {});
    }
    sendResponse({ ok: true });
    return false;
  }

  if (msg.kind !== 'CAM_PINTEREST_REQ') return false;
  const { type, ...data } = msg.data || {};

  (async () => {
    if (type === 'getAutoSummary') {
      const health = await runtime.apiRequest('health').catch(() => null);
      return { ok: true, auto: runtime.getSummary(), health };
    }
    if (type === 'startAutoSpy') {
      const auto = await runtime.start(data);
      return { ok: true, auto };
    }
    if (type === 'requestSafePause') {
      const auto = await runtime.requestSafePause();
      return { ok: true, auto };
    }
    if (type === 'resumeVerified') {
      const auto = await runtime.resumeFromVerification();
      return { ok: true, auto };
    }
    if (type === 'updateConfig') {
      const res = await runtime.apiRequest('config', data.patch || {});
      return { ok: true, config: res.config };
    }
    if (type === 'runTypographyOneShot') {
      const result = await runtime.runTypographyOneShot(data.browserMode !== false);
      return { ok: true, result };
    }
    if (type === 'manualPinAction') {
      let res = await runtime.apiRequest('spy/signals', {
        action: data.action,
        pin: data.pin,
        sourceQuery: data.sourceQuery || null
      });
      if (res?.outcome?.needBrowserImageFetch && data.pin?.image_url) {
        const b64 = await runtime.fetchImageAsBase64(data.pin.image_url);
        if (b64) {
          res = await runtime.apiRequest('spy/signals', {
            action: data.action,
            pin: data.pin,
            sourceQuery: data.sourceQuery || null,
            imageBase64: b64.imageBase64,
            imageMimeType: b64.imageMimeType
          });
        }
      }
      return { ok: true, ...res };
    }
    if (type === 'spyCurrentPage') {
      const tabId = sender?.tab?.id || data.tabId;
      if (!tabId) throw new Error('No active Pinterest tab');
      const snap = await chrome.tabs.sendMessage(tabId, {
        kind: 'CAM_PIN_TAB_CMD',
        cmd: 'WAIT_AND_SNAPSHOT',
        timeoutMs: 3000
      });
      const words = [
        ...(snap?.suggestions?.autocomplete || []),
        ...(snap?.suggestions?.guidedChips || [])
      ];
      let savedKeywords = 0;
      if (words.length) {
        const sigRes = await runtime.apiRequest('spy/signals', {
          sourceKind: 'manual_page_spy',
          parentKeyword: snap?.suggestions?.parentKeyword || null,
          keywords: words
        });
        savedKeywords = Number(sigRes?.saved || 0);
      }
      return {
        ok: true,
        pinCount: snap?.candidates?.length || 0,
        savedKeywords
      };
    }
    if (type === 'openDiagnostics') {
      await chrome.tabs.create({
        url: chrome.runtime.getURL('diagnostics.html')
      });
      return { ok: true };
    }
    throw new Error(`Unsupported command: ${type}`);
  })()
    .then((reply) => sendResponse(reply))
    .catch((err) =>
      sendResponse({ ok: false, error: String(err?.message || err).slice(0, 200) })
    );

  return true;
});
