/* Read-only deployment & health verifier for CAM Pinterest Spy.
 * Checks Scheduled Task, Local SQLite API (4337), USPTO Trademark DB,
 * CAM VPS pairing connectivity (read-only diagnostics), and Chrome unpacked registration.
 */
import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { loadSpyConfig } from '../src/config.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const EXT_DIR = path.join(ROOT, 'extension');

function checkScheduledTask() {
  try {
    const out = execFileSync(
      'schtasks.exe',
      ['/Query', '/TN', 'CAM Pinterest Spy Supervisor', '/FO', 'LIST'],
      { encoding: 'utf8', windowsHide: true, timeout: 8000 }
    );
    return { installed: true, summary: out.trim().split(/\r?\n/).slice(0, 6).join(' | ') };
  } catch {
    return { installed: false, summary: null };
  }
}

function checkChromeExtensionRegistration() {
  const localAppData = process.env.LOCALAPPDATA || '';
  const userData = path.join(localAppData, 'Google', 'Chrome', 'User Data');
  const matches = [];
  const normExpected = path.normalize(EXT_DIR).toLowerCase();

  for (const prof of ['Default', 'Profile 1', 'Profile 2', 'Profile 3']) {
    for (const fn of ['Secure Preferences', 'Preferences']) {
      const fp = path.join(userData, prof, fn);
      if (!fs.existsSync(fp)) continue;
      try {
        const parsed = JSON.parse(fs.readFileSync(fp, 'utf8'));
        for (const [id, row] of Object.entries(parsed.extensions?.settings || {})) {
          if (row?.path && path.normalize(String(row.path)).toLowerCase() === normExpected) {
            matches.push({ profile: prof, extensionId: id, state: row.state, source: fn });
          }
        }
      } catch {}
    }
  }
  return { registered: matches.length > 0, matches, expectedPath: EXT_DIR };
}

async function checkCamReadonly(cfg, workspace) {
  const target = cfg[workspace];
  if (!target?.paired) return { paired: false, reachable: false };
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), 12000);
  try {
    const res = await fetch(
      `${cfg.baseUrl}/api/v1/realistic-review-ugc/scout-agents/${target.agentId}/diagnostics`,
      {
        headers: {
          Authorization: `Bearer ${target.token}`,
          'X-Scout-Version': cfg.clientVersion
        },
        signal: ctrl.signal
      }
    );
    const json = await res.json().catch(() => null);
    return {
      paired: true,
      reachable: res.ok,
      httpStatus: res.status,
      campaignsCount: Array.isArray(json?.campaigns) ? json.campaigns.length : null
    };
  } catch (err) {
    return { paired: true, reachable: false, error: String(err?.message || err).slice(0, 120) };
  } finally {
    clearTimeout(timer);
  }
}

async function main() {
  const cfg = loadSpyConfig(ROOT);
  const task = checkScheduledTask();
  const chromeExt = checkChromeExtensionRegistration();

  let localHealth = null;
  try {
    const res = await fetch('http://127.0.0.1:4337/api/pinterest-spy/health', { cache: 'no-store' });
    localHealth = await res.json();
  } catch (err) {
    localHealth = { ok: false, error: String(err?.message || err) };
  }

  const [camGator, camTikTok] = await Promise.all([
    checkCamReadonly(cfg, 'gatorhats'),
    checkCamReadonly(cfg, 'tiktokshop')
  ]);

  const report = {
    checkedAt: new Date().toISOString(),
    projectRoot: ROOT,
    clientVersion: cfg.clientVersion,
    scheduledTask: task,
    localServer4337: {
      online: localHealth?.ok === true,
      database: localHealth?.database || null,
      trademark: localHealth?.trademark || null,
      stats: localHealth?.stats || null
    },
    camConnectivity: {
      gatorhats: camGator,
      tiktokshop: camTikTok
    },
    chromeUnpackedExtension: chromeExt
  };

  console.log(JSON.stringify(report, null, 2));
  if (!report.localServer4337.online || !camGator.reachable) {
    process.exitCode = 1;
  }
}

void main();
