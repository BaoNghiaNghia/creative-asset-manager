/* Idempotent Historical Quotes & TMHunt Cache Seeder (+ Optional In-Memory Encrypted Pairing).
 * - Imports 1,931 cached Class 025 TMHunt terms into data/trademark.sqlite.
 * - Merges 11,917 historical verified quotes into data/cam-pinterest-spy.sqlite without
 *   overwriting existing search_volume / pin provenance.
 * - Screens all unchecked quotes against loaded trademark data.
 * - Optionally applies an AES-256-GCM pairing envelope keyed by the machine's existing
 *   local GatorHats scoutToken (never prints or logs tokens).
 */
import crypto from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';
import zlib from 'node:zlib';
import { fileURLToPath } from 'node:url';
import { loadSpyConfig, saveSpyConfigPatch } from '../src/config.mjs';
import { createPinterestSpyDb } from '../src/spy-db.mjs';
import { createTrademarkScreener } from '../src/trademark-screen.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const SEED_PATH = path.join(ROOT, 'scripts', 'seed-data', 'historical-quotes-tm.json.gz');

function parseArg(prefix) {
  const hit = process.argv.find((a) => a.startsWith(prefix));
  return hit ? hit.slice(prefix.length).trim() : '';
}

function applyOptionalPairingEnvelope() {
  const envArg = parseArg('--pair-envelope=');
  const tuneSlices = process.argv.includes('--tune-slices');
  const cfg = loadSpyConfig(ROOT);
  const patch = {};

  if (tuneSlices) {
    patch.keywordSettings = {
      ...cfg.keywordSettings,
      maxPinsPerCycle: 6,
      deepDiveSeedsPerCycle: 1,
      maxScrollBatches: 5
    };
  }

  let pairedTikTokShop = cfg.tiktokshop.paired;
  let tiktokshopAgentId = cfg.tiktokshop.agentId || null;

  if (envArg) {
    if (!cfg.gatorhats.token) {
      throw new Error('Local GatorHats token required to unlock pairing envelope');
    }
    const parts = envArg.split(':');
    if (parts.length !== 3) throw new Error('Invalid pairing envelope format');
    const [ivHex, tagHex, ctHex] = parts;
    const key = crypto.scryptSync(cfg.gatorhats.token, 'cam-pinspy-m2-pair-v1', 32);
    const decipher = crypto.createDecipheriv('aes-256-gcm', key, Buffer.from(ivHex, 'hex'));
    decipher.setAuthTag(Buffer.from(tagHex, 'hex'));
    const dec = Buffer.concat([
      decipher.update(Buffer.from(ctHex, 'hex')),
      decipher.final()
    ]).toString('utf8');
    const parsed = JSON.parse(dec);
    if (parsed?.tiktokshopAgentId && parsed?.tiktokshopToken) {
      patch.tiktokshopAgentId = String(parsed.tiktokshopAgentId).trim();
      patch.tiktokshopToken = String(parsed.tiktokshopToken).trim();
      pairedTikTokShop = true;
      tiktokshopAgentId = patch.tiktokshopAgentId;
    }
  }

  if (Object.keys(patch).length > 0) {
    const updated = saveSpyConfigPatch(ROOT, patch);
    pairedTikTokShop = updated.tiktokshop.paired;
    tiktokshopAgentId = updated.tiktokshop.agentId || null;
  }

  return { pairedTikTokShop, tiktokshopAgentId };
}

function main() {
  if (!fs.existsSync(SEED_PATH)) {
    throw new Error(`Missing seed bundle: ${SEED_PATH}`);
  }

  const pairInfo = applyOptionalPairingEnvelope();

  const raw = zlib.gunzipSync(fs.readFileSync(SEED_PATH)).toString('utf8');
  const payload = JSON.parse(raw);
  const terms = Array.isArray(payload.terms) ? payload.terms : [];
  const rawQuotes = Array.isArray(payload.quotes) ? payload.quotes : [];

  const tm = createTrademarkScreener(ROOT, '', { remoteEnabled: false });
  const spyDb = createPinterestSpyDb(ROOT);

  try {
    const importedTerms = tm.importCachedTerms(terms);

    const quoteEntries = rawQuotes.map((item) => {
      if (typeof item === 'string') {
        const tmRes = tm.screenKeyword(item);
        return {
          quote: item,
          status: 'verified',
          priorityScore: 0.75,
          priorityLabel: 'medium',
          tmRisk: tmRes.risk
        };
      }
      const tmRes = tm.screenKeyword(item.q);
      return {
        quote: item.q,
        status: item.s || 'verified',
        priorityScore: item.p ?? 0.75,
        priorityLabel: (item.p ?? 0.75) >= 0.78 ? 'high' : 'medium',
        searchVolume: item.v ?? null,
        competition: item.c ?? null,
        marketScore: item.ms ?? 0,
        marketOpportunity: Boolean(item.mo),
        pickedKeyword: Boolean(item.pk),
        tmRisk: tmRes.risk
      };
    });

    const upsertedQuotes = spyDb.upsertQuotes(quoteEntries);

    // Screen any remaining quotes in SQLite against the newly loaded TM cache
    const uncheckedRows = spyDb.db
      .prepare("SELECT quote_norm, quote FROM quote_keywords WHERE tm_risk = 'not_checked'")
      .all();
    const updStmt = spyDb.db.prepare('UPDATE quote_keywords SET tm_risk = ? WHERE quote_norm = ?');
    let newlyScreened = 0;
    let conflictsFound = 0;
    spyDb.db.exec('BEGIN IMMEDIATE');
    try {
      for (const r of uncheckedRows) {
        const res = tm.screenKeyword(r.quote);
        if (res.risk && res.risk !== 'not_checked') {
          updStmt.run(res.risk, r.quote_norm);
          newlyScreened++;
          if (res.risk === 'potential_conflict') conflictsFound++;
        }
      }
      spyDb.db.exec('COMMIT');
    } catch (err) {
      try {
        spyDb.db.exec('ROLLBACK');
      } catch {}
      throw err;
    }

    const tmStatus = tm.status();
    const dbStats = spyDb.getStats();

    console.log(
      JSON.stringify(
        {
          ok: true,
          importedTerms,
          upsertedQuotes,
          newlyScreened,
          conflictsFound,
          pairedTikTokShop: pairInfo.pairedTikTokShop,
          tiktokshopAgentId: pairInfo.tiktokshopAgentId,
          trademark: tmStatus,
          stats: dbStats
        },
        null,
        2
      )
    );
  } finally {
    tm.close();
    spyDb.close();
  }
}

main();
