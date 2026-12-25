/* Machine 2 (DESKTOP-KLNUCK8) CAM-Keyword-Scout pairing & log-recovery importer.
 * Recovers CAM Agent pairing via CAM-Keyword-Scout's Python runner (in-memory, zero token output)
 * and rebuilds seen pins, expanded seeds, and verified quotes from keyword-scout.jsonl* & keyword-output.log
 * after keyword-scout-history.json suffered null-byte corruption.
 */
import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { saveSpyConfigPatch } from '../src/config.mjs';
import { pinHistoryKey } from '../src/pinterest-utils.mjs';
import { createPinterestSpyDb } from '../src/spy-db.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const KW_ROOT = path.resolve(ROOT, '..', 'CAM-Keyword-Scout');

function main() {
  if (!fs.existsSync(KW_ROOT)) {
    console.error(JSON.stringify({ ok: false, error: `Missing ${KW_ROOT}` }));
    process.exit(1);
  }

  const pyExe = path.join(KW_ROOT, 'python', 'python.exe');
  const appDir = path.join(KW_ROOT, 'app');
  const profileDir = path.join(KW_ROOT, 'pinterest-profile-keyword');

  let pairedAgentId = null;
  if (fs.existsSync(pyExe) && fs.existsSync(path.join(appDir, 'runner.py'))) {
    const raw = execFileSync(
      pyExe,
      [
        '-c',
        'import sys,json; sys.path.insert(0, sys.argv[1]); import runner; print(json.dumps(runner.config()))',
        appDir
      ],
      { cwd: KW_ROOT, encoding: 'utf8', windowsHide: true, timeout: 15000 }
    );
    const parsed = JSON.parse(raw.trim());
    if (parsed?.id && parsed?.token) {
      pairedAgentId = String(parsed.id).trim();
      saveSpyConfigPatch(ROOT, {
        agentId: pairedAgentId,
        scoutToken: String(parsed.token).trim(),
        managedBrowserHost: true,
        managedChromeProfileDir: profileDir
      });
    }
  }

  const spyDb = createPinterestSpyDb(ROOT);
  const pinsSet = new Set();
  const rootSeedsSet = new Set();
  const deepSeedsSet = new Set();
  const quotesMap = new Map();

  // 1. Recover from keyword-output.log
  const outLog = path.join(KW_ROOT, 'keyword-output.log');
  if (fs.existsSync(outLog)) {
    const text = fs.readFileSync(outLog, 'utf8');
    for (const line of text.split(/\r?\n/)) {
      for (const m of line.matchAll(/https:\/\/www\.pinterest\.com\/pin\/\d+\/?/g)) {
        const pk = pinHistoryKey(m[0]);
        if (pk) pinsSet.add(pk);
      }
      const rootM = /^root_pin=(https:\/\/www\.pinterest\.com\/pin\/\d+\/?)/.exec(line);
      if (rootM) {
        const pk = pinHistoryKey(rootM[1]);
        if (pk) rootSeedsSet.add(pk);
      }
      const deepM = /^deep_dive pin=(https:\/\/www\.pinterest\.com\/pin\/\d+\/?)/.exec(line);
      if (deepM) {
        const pk = pinHistoryKey(deepM[1]);
        if (pk) deepSeedsSet.add(pk);
      }
      const qM = /^quote=(.+?)\s+volume=(\d+)\/mo\b/.exec(line);
      if (qM) {
        const q = qM[1].trim();
        if (q) {
          quotesMap.set(q.toLowerCase(), {
            quote: q,
            status: 'verified',
            searchVolume: Number(qM[2] || 0),
            priorityScore: 0.9,
            priorityLabel: 'high'
          });
        }
      }
    }
  }

  // 2. Recover from pinterest-profile-keyword/logs/keyword-scout.jsonl*
  const logsDir = path.join(profileDir, 'logs');
  if (fs.existsSync(logsDir)) {
    for (const name of fs.readdirSync(logsDir)) {
      if (!name.startsWith('keyword-scout.jsonl')) continue;
      const fp = path.join(logsDir, name);
      const text = fs.readFileSync(fp, 'utf8');
      for (const line of text.split(/\r?\n/)) {
        if (!line) continue;
        for (const m of line.matchAll(/https:\/\/www\.pinterest\.com\/pin\/\d+\/?/g)) {
          const pk = pinHistoryKey(m[0]);
          if (pk) pinsSet.add(pk);
        }
        try {
          const obj = JSON.parse(line);
          const q = obj?.quote || obj?.payload?.quote || obj?.data?.quote;
          if (typeof q === 'string' && q.trim().length >= 3) {
            const clean = q.trim();
            const vol = obj?.search_volume ?? obj?.volume ?? obj?.payload?.search_volume ?? null;
            if (!quotesMap.has(clean.toLowerCase()) || vol != null) {
              quotesMap.set(clean.toLowerCase(), {
                quote: clean,
                status: 'verified',
                searchVolume: vol != null ? Number(vol) : null,
                priorityScore: 0.85,
                priorityLabel: 'high'
              });
            }
          }
        } catch {}
      }
    }
  }

  const pinsArr = [...pinsSet];
  const addedPins = spyDb.rememberPins('keyword', ['global'], pinsArr);
  let addedRootSeeds = 0;
  for (const s of rootSeedsSet) {
    if (spyDb.rememberExpandedSeed('keyword', 'root', s, 1)) addedRootSeeds++;
  }
  let addedDeepSeeds = 0;
  for (const s of deepSeedsSet) {
    if (spyDb.rememberExpandedSeed('keyword', 'deep', s, 2)) addedDeepSeeds++;
  }
  const addedQuotes = spyDb.upsertQuotes([...quotesMap.values()]);
  const stats = spyDb.getStats();
  spyDb.close();

  console.log(
    JSON.stringify(
      {
        ok: true,
        pairedAgentId,
        managedChromeProfileDir: profileDir,
        recoveredUniquePins: pinsArr.length,
        addedPins,
        addedRootSeeds,
        addedDeepSeeds,
        recoveredQuotes: quotesMap.size,
        addedQuotes,
        dbStats: stats
      },
      null,
      2
    )
  );
}

main();
