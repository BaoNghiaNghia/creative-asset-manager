/* Local configuration & scout.local.env reader.
 * Bearer tokens stay strictly in Node memory/disk and are never sent to Chrome.
 */
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { CLIENT_VERSION, SCOUT_PACES } from './pinterest-utils.mjs';

export const DEFAULT_LANES = Object.freeze({
  review: true,
  keyword: true,
  cap_stack: true,
  tiktokshop: true
});

export function parseEnvFile(text) {
  const out = {};
  for (const rawLine of String(text || '').split(/\r?\n/)) {
    const line = rawLine.trim();
    if (!line || line.startsWith('#')) continue;
    const idx = line.indexOf('=');
    if (idx < 1) continue;
    const key = line.slice(0, idx).trim();
    let val = line.slice(idx + 1).trim();
    if (
      val.length >= 2 &&
      ((val.startsWith('"') && val.endsWith('"')) || (val.startsWith("'") && val.endsWith("'")))
    ) {
      val = val.slice(1, -1);
    }
    out[key] = val;
  }
  return out;
}

export function discoverLegacyScanPinterestDirs(root) {
  const candidates = [
    process.env.CAM_LEGACY_SCAN_PINTEREST_DIR,
    path.join(root, 'scan_pinterest'),
    path.resolve(root, '..', '..'),
    'D:\\Bot_Tool_Auto_Game\\scan_pinterest',
    'D:\\Desify_Agentic\\scan_pinterest',
    'D:\\scan_pinterest',
    'C:\\Bot_Tool_Auto_Game\\scan_pinterest'
  ].filter(Boolean);
  const uniq = [];
  for (const c of candidates) {
    const resolved = path.resolve(c);
    const hasMarkers =
      fs.existsSync(path.join(resolved, 'scout.local.env')) ||
      fs.existsSync(path.join(resolved, 'apps', 'rrugc_scout', 'scout.py'));
    if (!uniq.includes(resolved) && hasMarkers) uniq.push(resolved);
  }
  return uniq;
}

export function loadSpyConfig(root, customConfigPath = '') {
  const dataDir = path.join(root, 'data');
  fs.mkdirSync(dataDir, { recursive: true });
  const configPath = customConfigPath || path.join(dataDir, 'cam-pinterest-config.json');

  let saved = {};
  if (fs.existsSync(configPath)) {
    try {
      const raw = fs.readFileSync(configPath, 'utf8').replace(/^\uFEFF/, '');
      saved = JSON.parse(raw) || {};
    } catch {
      saved = {};
    }
  }

  // Fallback read from scout.local.env if tokens were not imported into JSON yet.
  let envVars = {};
  const envCandidates = [
    process.env.CAM_SCOUT_ENV_FILE,
    saved.envFilePath,
    path.join(dataDir, 'scout.local.env'),
    ...discoverLegacyScanPinterestDirs(root).map((d) => path.join(d, 'scout.local.env'))
  ].filter(Boolean);

  let loadedEnvFile = '';
  for (const candidate of envCandidates) {
    if (fs.existsSync(candidate)) {
      try {
        envVars = parseEnvFile(fs.readFileSync(candidate, 'utf8'));
        loadedEnvFile = candidate;
        break;
      } catch {}
    }
  }

  const baseUrl = String(
    saved.baseUrl || envVars.RRUGC_BASE_URL || 'https://creative-assets.ddns.net'
  )
    .trim()
    .replace(/\/+$/, '');
  const agentId = String(saved.agentId || envVars.RRUGC_AGENT_ID || '').trim();
  const scoutToken = String(saved.scoutToken || envVars.RRUGC_SCOUT_TOKEN || '').trim();
  const tiktokshopAgentId = String(
    saved.tiktokshopAgentId || envVars.RRUGC_TIKTOKSHOP_AGENT_ID || ''
  ).trim();
  const tiktokshopToken = String(
    saved.tiktokshopToken || envVars.RRUGC_TIKTOKSHOP_SCOUT_TOKEN || ''
  ).trim();
  const machineLabel = String(
    saved.machineLabel || envVars.RRUGC_MACHINE_LABEL || os.hostname() || 'WINDOWS-SPY'
  )
    .trim()
    .slice(0, 160);
  const paceRaw = String(saved.pace || envVars.RRUGC_PACE || 'careful')
    .trim()
    .toLowerCase();
  const pace = SCOUT_PACES[paceRaw] ? paceRaw : 'careful';

  const enabledLanes = {
    review: saved.enabledLanes?.review ?? DEFAULT_LANES.review,
    keyword: saved.enabledLanes?.keyword ?? DEFAULT_LANES.keyword,
    cap_stack: saved.enabledLanes?.cap_stack ?? DEFAULT_LANES.cap_stack,
    tiktokshop: saved.enabledLanes?.tiktokshop ?? DEFAULT_LANES.tiktokshop
  };

  const profileScope = ['all', 'gatorhats', 'tiktokshop'].includes(saved.profileScope)
    ? saved.profileScope
    : 'all';

  const isAllowedBase =
    baseUrl.startsWith('https://') ||
    (process.env.CAM_ALLOW_INSECURE_TEST_MOCK === '1' &&
      baseUrl.startsWith('http://127.0.0.1:'));
  return {
    configPath,
    loadedEnvFile,
    clientVersion: CLIENT_VERSION,
    baseUrl,
    machineLabel,
    pace,
    profileScope,
    pairedExtensionId: String(saved.pairedExtensionId || '').trim(),
    managedBrowserHost: Boolean(saved.managedBrowserHost),
    managedChromeProfileDir: String(saved.managedChromeProfileDir || '').trim(),
    pushResearchSignals: saved.pushResearchSignals !== false,
    pinOverlayEnabled: saved.pinOverlayEnabled !== false,
    keywordSettings: {
      seedQuery: String(saved.keywordSettings?.seedQuery || 'Saying Trucker hat').trim(),
      relatedPerPin: Math.max(0, Math.min(100, Number(saved.keywordSettings?.relatedPerPin ?? 60))),
      deepDiveRelatedPerPin: Math.max(
        0,
        Math.min(200, Number(saved.keywordSettings?.deepDiveRelatedPerPin ?? 150))
      ),
      deepDiveSeedsPerCycle: Math.max(
        1,
        Math.min(10, Number(saved.keywordSettings?.deepDiveSeedsPerCycle ?? 2))
      ),
      deepDiveMinSearchVolume: Math.max(
        0,
        Number(saved.keywordSettings?.deepDiveMinSearchVolume ?? 1000)
      ),
      deepDiveStyleMaxDepth: Math.max(
        1,
        Math.min(5, Number(saved.keywordSettings?.deepDiveStyleMaxDepth ?? 3))
      ),
      deepDiveMarketMaxDepth: Math.max(
        1,
        Math.min(6, Number(saved.keywordSettings?.deepDiveMarketMaxDepth ?? 4))
      ),
      maxPinsPerCycle: Math.max(1, Math.min(60, Number(saved.keywordSettings?.maxPinsPerCycle ?? 18))),
      maxScrollBatches: Math.max(1, Math.min(25, Number(saved.keywordSettings?.maxScrollBatches ?? 8)))
    },
    enabledLanes,
    gatorhats: {
      agentId,
      token: scoutToken,
      paired: Boolean(agentId && scoutToken && isAllowedBase)
    },
    tiktokshop: {
      agentId: tiktokshopAgentId,
      token: tiktokshopToken,
      paired: Boolean(tiktokshopAgentId && tiktokshopToken && isAllowedBase)
    }
  };
}

export function sanitizeConfigForClient(cfg) {
  return {
    clientVersion: cfg.clientVersion,
    baseUrl: cfg.baseUrl,
    machineLabel: cfg.machineLabel,
    pace: cfg.pace,
    profileScope: cfg.profileScope,
    pairedExtensionId: cfg.pairedExtensionId || null,
    pushResearchSignals: cfg.pushResearchSignals,
    pinOverlayEnabled: cfg.pinOverlayEnabled,
    keywordSettings: cfg.keywordSettings,
    enabledLanes: cfg.enabledLanes,
    loadedEnvFile: cfg.loadedEnvFile ? path.basename(cfg.loadedEnvFile) : null,
    gatorhats: {
      paired: cfg.gatorhats.paired,
      agentId: cfg.gatorhats.agentId || null
    },
    tiktokshop: {
      paired: cfg.tiktokshop.paired,
      agentId: cfg.tiktokshop.agentId || null
    }
  };
}

export function saveSpyConfigPatch(root, patch = {}, customConfigPath = '') {
  const current = loadSpyConfig(root, customConfigPath);
  const configPath = current.configPath;
  let disk = {};
  if (fs.existsSync(configPath)) {
    try {
      disk = JSON.parse(fs.readFileSync(configPath, 'utf8').replace(/^\uFEFF/, '')) || {};
    } catch {
      disk = {};
    }
  }

  if (typeof patch.baseUrl === 'string' && patch.baseUrl.trim().startsWith('https://')) {
    disk.baseUrl = patch.baseUrl.trim().replace(/\/+$/, '');
  }
  if (typeof patch.machineLabel === 'string' && patch.machineLabel.trim()) {
    disk.machineLabel = patch.machineLabel.trim().slice(0, 160);
  }
  if (typeof patch.pace === 'string' && SCOUT_PACES[patch.pace]) {
    disk.pace = patch.pace;
  }
  if (['all', 'gatorhats', 'tiktokshop'].includes(patch.profileScope)) {
    disk.profileScope = patch.profileScope;
  }
  if (typeof patch.pairedExtensionId === 'string') {
    disk.pairedExtensionId = patch.pairedExtensionId.trim();
  }
  if (typeof patch.managedBrowserHost === 'boolean') {
    disk.managedBrowserHost = patch.managedBrowserHost;
  }
  if (typeof patch.managedChromeProfileDir === 'string') {
    disk.managedChromeProfileDir = patch.managedChromeProfileDir.trim();
  }
  if (typeof patch.pushResearchSignals === 'boolean') {
    disk.pushResearchSignals = patch.pushResearchSignals;
  }
  if (typeof patch.pinOverlayEnabled === 'boolean') {
    disk.pinOverlayEnabled = patch.pinOverlayEnabled;
  }
  if (patch.enabledLanes && typeof patch.enabledLanes === 'object') {
    disk.enabledLanes = {
      ...(disk.enabledLanes || current.enabledLanes),
      ...Object.fromEntries(
        Object.entries(patch.enabledLanes)
          .filter(([k]) => ['review', 'keyword', 'cap_stack', 'tiktokshop'].includes(k))
          .map(([k, v]) => [k, Boolean(v)])
      )
    };
  }
  if (patch.keywordSettings && typeof patch.keywordSettings === 'object') {
    disk.keywordSettings = {
      ...(disk.keywordSettings || current.keywordSettings),
      ...patch.keywordSettings
    };
  }
  // Credentials update (from local import or operator pairing form, never echoed back).
  if (typeof patch.agentId === 'string' && patch.agentId.trim()) {
    disk.agentId = patch.agentId.trim();
  }
  if (typeof patch.scoutToken === 'string' && patch.scoutToken.trim()) {
    disk.scoutToken = patch.scoutToken.trim();
  }
  if (typeof patch.tiktokshopAgentId === 'string' && patch.tiktokshopAgentId.trim()) {
    disk.tiktokshopAgentId = patch.tiktokshopAgentId.trim();
  }
  if (typeof patch.tiktokshopToken === 'string' && patch.tiktokshopToken.trim()) {
    disk.tiktokshopToken = patch.tiktokshopToken.trim();
  }
  if (typeof patch.envFilePath === 'string' && patch.envFilePath.trim()) {
    disk.envFilePath = patch.envFilePath.trim();
  }

  const tmp = `${configPath}.tmp`;
  fs.writeFileSync(tmp, JSON.stringify(disk, null, 2), 'utf8');
  fs.renameSync(tmp, configPath);
  return loadSpyConfig(root, configPath);
}
