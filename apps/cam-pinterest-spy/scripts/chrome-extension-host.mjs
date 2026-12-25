/* Managed Chrome Host for CAM Pinterest Spy (Playwright-Core Bridge).
 * Runs the exact CAM Pinterest Spy MV3 content scripts (including the Gemini-style
 * CAM PINTEREST Right Dock) and multi-lane scheduler inside an isolated, logged-in
 * Chrome persistent profile without touching chrome://extensions or other Chrome profiles.
 */
import fs from 'node:fs';
import net from 'node:net';
import path from 'node:path';
import vm from 'node:vm';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { loadSpyConfig } from '../src/config.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const EXT_DIR = path.join(ROOT, 'extension');
const HOST_PORT = Number(process.env.CAM_PINTEREST_HOST_SENTINEL_PORT || 4339);
const AUTO_START = process.argv.includes('--auto-start');

const CONTENT_FILES = [
  'pinterest-gate.js',
  'pinterest-dom.js',
  'pinterest-detail.js',
  'pin-overlay.js',
  'right-dock.js'
];

function discoverPlaywrightCore() {
  const candidates = [
    process.env.CAM_PLAYWRIGHT_CORE_PATH,
    path.join(ROOT, 'node_modules', 'playwright-core', 'index.mjs'),
    path.resolve(ROOT, '..', 'CAM-Etsy-Spy', 'node_modules', 'playwright-core', 'index.mjs'),
    path.resolve(ROOT, '..', 'CAM Etsy Spy Product', 'node_modules', 'playwright-core', 'index.mjs'),
    'D:\\CAM Etsy Spy Product\\node_modules\\playwright-core\\index.mjs'
  ].filter(Boolean);
  for (const c of candidates) {
    if (fs.existsSync(c)) return path.resolve(c);
  }
  throw new Error('playwright-core not found in workspace');
}

function discoverChromeExecutable() {
  const candidates = [
    process.env.CAM_CHROME_EXECUTABLE,
    path.join(process.env.ProgramFiles || 'C:\\Program Files', 'Google', 'Chrome', 'Application', 'chrome.exe'),
    path.join(process.env['ProgramFiles(x86)'] || 'C:\\Program Files (x86)', 'Google', 'Chrome', 'Application', 'chrome.exe')
  ].filter(Boolean);
  for (const c of candidates) {
    if (fs.existsSync(c)) return c;
  }
  throw new Error('Google Chrome executable not found');
}

function discoverProfileDir(cfg) {
  const candidates = [
    process.env.CAM_PINTEREST_CHROME_PROFILE,
    cfg.managedChromeProfileDir,
    path.resolve(ROOT, '..', 'CAM-Keyword-Scout', 'pinterest-profile-keyword'),
    path.join(ROOT, 'data', 'pinterest-chrome-profile')
  ].filter(Boolean);
  for (const c of candidates) {
    if (fs.existsSync(c)) return path.resolve(c);
  }
  const fallback = path.join(ROOT, 'data', 'pinterest-chrome-profile');
  fs.mkdirSync(fallback, { recursive: true });
  return fallback;
}

function buildContentBundle() {
  const sources = CONTENT_FILES.map((f) => fs.readFileSync(path.join(EXT_DIR, f), 'utf8'));
  return `
(() => {
  if (window.top !== window) return;
  if (!location.hostname || !location.hostname.toLowerCase().endsWith('pinterest.com')) return;
  if (window.__camPspyHostBootedV66) return;
  window.__camPspyHostBootedV66 = true;

  const tabMsgListeners = new Set();
  const portMsgListeners = new Set();

  window.__camPspyDeliverPort = (payload) => {
    for (const fn of portMsgListeners) {
      try { fn(payload); } catch {}
    }
  };

  window.__camPspyDispatchToTab = (msg) => new Promise((resolve) => {
    let asyncPending = false;
    let settled = false;
    const finish = (val) => {
      if (!settled) {
        settled = true;
        resolve(val);
      }
    };
    for (const fn of tabMsgListeners) {
      try {
        const ret = fn(msg, {}, (reply) => finish(reply));
        if (ret === true) asyncPending = true;
      } catch (err) {
        finish({ ok: false, error: String(err?.message || err) });
        return;
      }
    }
    if (!asyncPending && !settled) finish(null);
    else if (!settled) setTimeout(() => finish({ ok: false, error: 'tab_cmd_timeout' }), 62000);
  });

  window.chrome = window.chrome || {};
  window.chrome.runtime = {
    id: 'cam-pinterest-spy-host-v66',
    lastError: null,
    getURL: (p) => (String(p || '').includes('diagnostics') ? 'http://127.0.0.1:4337/' : 'http://127.0.0.1:4337/' + String(p || '')),
    onMessage: {
      addListener: (fn) => { if (typeof fn === 'function') tabMsgListeners.add(fn); },
      removeListener: (fn) => { tabMsgListeners.delete(fn); }
    },
    sendMessage: (msg, cb) => {
      const p = typeof window.__camPspyBridgeRpc === 'function'
        ? window.__camPspyBridgeRpc(msg)
        : Promise.resolve({ ok: false, error: 'bridge_not_ready' });
      p.then((res) => {
        window.chrome.runtime.lastError = null;
        if (typeof cb === 'function') cb(res);
      }).catch((err) => {
        window.chrome.runtime.lastError = { message: String(err?.message || err) };
        if (typeof cb === 'function') cb({ ok: false, error: String(err?.message || err) });
        window.chrome.runtime.lastError = null;
      });
    },
    connect: () => ({
      name: 'CAM_PINTEREST_SPY_STATUS_V1',
      onMessage: { addListener: (fn) => { if (typeof fn === 'function') portMsgListeners.add(fn); } },
      onDisconnect: { addListener: () => {} },
      postMessage: () => {},
      disconnect: () => { portMsgListeners.clear(); }
    })
  };

  const bootContentScripts = () => {
    ${sources.join('\n;\n')}
  };

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', bootContentScripts, { once: true });
  } else {
    bootContentScripts();
  }
})();
`;
}

async function main() {
  // Single-instance guard
  const sentinel = net.createServer();
  try {
    await new Promise((resolve, reject) => {
      sentinel.once('error', reject);
      sentinel.listen(HOST_PORT, '127.0.0.1', resolve);
    });
  } catch (err) {
    if (err?.code === 'EADDRINUSE') {
      console.log('CAM Pinterest Chrome Host already active on 127.0.0.1:' + HOST_PORT);
      process.exit(0);
    }
    throw err;
  }

  const cfg = loadSpyConfig(ROOT);
  const pwPath = discoverPlaywrightCore();
  const chromeExe = discoverChromeExecutable();
  const profileDir = discoverProfileDir(cfg);
  const manifest = JSON.parse(fs.readFileSync(path.join(EXT_DIR, 'manifest.json'), 'utf8'));

  const pwMod = await import(pathToFileURL(pwPath).href);
  const chromium = pwMod.chromium || pwMod.default?.chromium;
  if (!chromium) throw new Error('Unable to load chromium from playwright-core');

  console.log(JSON.stringify({
    event: 'host_starting',
    chromeExe,
    profileDir,
    autoStart: AUTO_START
  }));

  const context = await chromium.launchPersistentContext(profileDir, {
    executablePath: chromeExe,
    headless: false,
    viewport: null,
    ignoreDefaultArgs: ['--enable-automation'],
    args: [
      '--disable-blink-features=AutomationControlled',
      '--disable-background-timer-throttling',
      '--disable-backgrounding-occluded-windows',
      '--disable-renderer-backgrounding',
      '--no-default-browser-check',
      '--no-first-run'
    ]
  });

  const pagesById = new Map();
  const idByPage = new WeakMap();
  let nextTabId = 1;
  let blockedTabIds = new Set();

  function registerPage(page) {
    if (idByPage.has(page)) return idByPage.get(page);
    const id = nextTabId++;
    idByPage.set(page, id);
    pagesById.set(id, page);
    page.on('close', () => {
      pagesById.delete(id);
      blockedTabIds.delete(id);
    });
    return id;
  }

  for (const p of context.pages()) registerPage(p);
  context.on('page', registerPage);

  // Scoped low-bandwidth media/font blocking ONLY on Scout tabs (matches MV3 declarativeNetRequest)
  await context.route('**/*', (route, request) => {
    try {
      const page = request.frame()?.page?.();
      const tid = page ? idByPage.get(page) : null;
      if (tid && blockedTabIds.has(tid)) {
        const rt = request.resourceType();
        const url = request.url().toLowerCase();
        if (rt === 'media' || rt === 'font' || url.includes('.mp4')) {
          return route.abort();
        }
      }
    } catch {}
    return route.continue();
  });

  const bgMessageListeners = [];
  const bgConnectListeners = [];
  const bgAlarmListeners = [];

  await context.exposeBinding('__camPspyBridgeRpc', async ({ page }, msg) => {
    const tabId = page ? registerPage(page) : null;
    const sender = { tab: tabId ? { id: tabId, url: page.url() } : null };
    return await new Promise((resolve) => {
      let handledAsync = false;
      let settled = false;
      const done = (val) => {
        if (!settled) {
          settled = true;
          resolve(val);
        }
      };
      for (const fn of bgMessageListeners) {
        try {
          const ret = fn(msg, sender, done);
          if (ret === true) handledAsync = true;
        } catch (err) {
          done({ ok: false, error: String(err?.message || err) });
          return;
        }
      }
      if (!handledAsync && !settled) done({ ok: false, error: 'unhandled_message' });
    });
  });

  const contentBundle = buildContentBundle();
  await context.addInitScript({ content: contentBundle });

  // Inject into any already-open Pinterest tabs
  for (const p of context.pages()) {
    if (/^https:\/\/([a-z0-9-]+\.)?pinterest\.com\//i.test(p.url())) {
      await p.evaluate(contentBundle).catch(() => {});
    }
  }

  // MV3 chrome.* adapter for auto-pinterest-runtime.js + background.js
  globalThis.chrome = {
    runtime: {
      id: 'cam-pinterest-spy-host-v66',
      lastError: null,
      getManifest: () => manifest,
      getURL: (p) => (String(p || '').includes('diagnostics') ? 'http://127.0.0.1:4337/' : `http://127.0.0.1:4337/${p}`),
      onInstalled: { addListener: () => {} },
      onStartup: { addListener: () => {} },
      onConnect: { addListener: (fn) => bgConnectListeners.push(fn) },
      onMessage: { addListener: (fn) => bgMessageListeners.push(fn) }
    },
    action: { onClicked: { addListener: () => {} } },
    sidePanel: {
      setPanelBehavior: async () => {},
      open: async () => {}
    },
    storage: {
      local: {
        get: async () => ({}),
        set: async () => {}
      }
    },
    alarms: {
      create: async () => {},
      onAlarm: { addListener: (fn) => bgAlarmListeners.push(fn) }
    },
    declarativeNetRequest: {
      updateSessionRules: async ({ addRules = [] } = {}) => {
        const next = new Set();
        for (const r of addRules) {
          for (const id of r?.condition?.tabIds || []) next.add(id);
        }
        blockedTabIds = next;
      }
    },
    scripting: {
      executeScript: async ({ target }) => {
        const p = pagesById.get(target?.tabId);
        if (p && !p.isClosed()) await p.evaluate(contentBundle).catch(() => {});
      }
    },
    tabs: {
      query: async (q = {}) => {
        const out = [];
        for (const [id, p] of pagesById.entries()) {
          if (p.isClosed()) continue;
          const u = p.url();
          if (q.url) {
            const patterns = Array.isArray(q.url) ? q.url : [q.url];
            const matches = patterns.some((pat) =>
              pat.includes('pinterest.com') ? /^https:\/\/([a-z0-9-]+\.)?pinterest\.com\//i.test(u) : u.startsWith(pat.replace('*', ''))
            );
            if (!matches) continue;
          }
          out.push({ id, url: u, status: 'complete', active: true });
        }
        return out;
      },
      get: async (tabId) => {
        const p = pagesById.get(tabId);
        if (!p || p.isClosed()) throw new Error(`Tab ${tabId} closed`);
        return { id: tabId, url: p.url(), status: 'complete' };
      },
      create: async ({ url = 'https://www.pinterest.com/', active = false } = {}) => {
        const p = await context.newPage();
        const id = registerPage(p);
        await p.goto(url, { waitUntil: 'domcontentloaded', timeout: 30000 }).catch(() => {});
        if (active) await p.bringToFront().catch(() => {});
        return { id, url: p.url(), status: 'complete' };
      },
      update: async (tabId, { url, active } = {}) => {
        const p = pagesById.get(tabId);
        if (!p || p.isClosed()) throw new Error(`Tab ${tabId} closed`);
        if (url) {
          await p.goto(url, { waitUntil: 'domcontentloaded', timeout: 30000 }).catch(() => {});
        }
        if (active) await p.bringToFront().catch(() => {});
        return { id: tabId, url: p.url(), status: 'complete' };
      },
      sendMessage: async (tabId, msg) => {
        const p = pagesById.get(tabId);
        if (!p || p.isClosed()) throw new Error(`Tab ${tabId} closed`);
        await p
          .waitForFunction(() => typeof window.__camPspyDispatchToTab === 'function', null, {
            timeout: 6000
          })
          .catch(() => {});
        return await p.evaluate(
          (m) => (typeof window.__camPspyDispatchToTab === 'function' ? window.__camPspyDispatchToTab(m) : null),
          msg
        );
      }
    }
  };

  globalThis.importScripts = (relFile) => {
    const full = path.join(EXT_DIR, relFile);
    vm.runInThisContext(fs.readFileSync(full, 'utf8'), { filename: full });
  };

  const bgPath = path.join(EXT_DIR, 'background.js');
  vm.runInThisContext(fs.readFileSync(bgPath, 'utf8'), { filename: bgPath });

  // Connect live status push port so Right Dock receives <50ms state updates
  const virtualPort = {
    name: 'CAM_PINTEREST_SPY_STATUS_V1',
    onMessage: { addListener: () => {} },
    onDisconnect: { addListener: () => {} },
    postMessage: (payload) => {
      for (const p of pagesById.values()) {
        if (!p.isClosed() && /pinterest\.com/i.test(p.url())) {
          p.evaluate((pl) => window.__camPspyDeliverPort?.(pl), payload).catch(() => {});
        }
      }
    }
  };
  for (const fn of bgConnectListeners) {
    try {
      fn(virtualPort);
    } catch {}
  }

  // Periodic keepalive alarm (every 30s)
  const alarmInterval = setInterval(() => {
    for (const fn of bgAlarmListeners) {
      try {
        fn({ name: 'CAM_PINTEREST_SPY_KEEPALIVE_V1' });
      } catch {}
    }
  }, 30000);

  // Ensure initial Pinterest tab is open & visible with Right Dock
  const existingTabs = await globalThis.chrome.tabs.query({ url: 'https://www.pinterest.com/*' });
  if (!existingTabs.length) {
    const first = context.pages()[0];
    if (first && (first.url() === 'about:blank' || first.url().startsWith('chrome://'))) {
      await first.goto('https://www.pinterest.com/', { waitUntil: 'domcontentloaded', timeout: 30000 }).catch(() => {});
    } else {
      await globalThis.chrome.tabs.create({ url: 'https://www.pinterest.com/', active: true });
    }
  }

  if (AUTO_START && globalThis.CamPinterestRuntime) {
    // Wait up to 8s for local SQLite server 4337 to be online before starting scheduler
    for (let i = 0; i < 16; i++) {
      try {
        const r = await fetch('http://127.0.0.1:4337/api/pinterest-spy/health?probe=1');
        if (r.ok) break;
      } catch {}
      await new Promise((r) => setTimeout(r, 500));
    }
    await globalThis.CamPinterestRuntime.start();
    console.log(JSON.stringify({ event: 'auto_spy_started', summary: globalThis.CamPinterestRuntime.getSummary() }));
  }

  let shuttingDown = false;
  async function cleanup() {
    if (shuttingDown) return;
    shuttingDown = true;
    clearInterval(alarmInterval);
    try {
      sentinel.close();
    } catch {}
    try {
      await context.close();
    } catch {}
    process.exit(0);
  }

  context.on('close', () => {
    void cleanup();
  });
  process.on('SIGINT', () => void cleanup());
  process.on('SIGTERM', () => void cleanup());
}

void main().catch((err) => {
  console.error('CAM_PINTEREST_HOST_FATAL:', String(err?.stack || err));
  process.exit(1);
});
