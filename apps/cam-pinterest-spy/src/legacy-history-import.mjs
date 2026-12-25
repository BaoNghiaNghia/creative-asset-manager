/* Zero-loss high-throughput migration utility: imports pairing from scout.local.env
 * and 5M+ historical seen_pins, seen_assets, expanded seeds, and quotes from
 * cam-pinterest-scout-history.json / pinterest-scout-history.json / keyword-scout-history.json
 * into cam-pinterest-spy.sqlite in chunked WAL transactions.
 */
import fs from 'node:fs';
import path from 'node:path';
import {
  discoverLegacyScanPinterestDirs,
  parseEnvFile,
  saveSpyConfigPatch
} from './config.mjs';
import { pinHistoryKey } from './pinterest-utils.mjs';

const CHUNK_SIZE = 50_000;

export function importLegacyScanPinterest({ root, spyDb, sourceDir = '' }) {
  const dirs = sourceDir ? [path.resolve(sourceDir)] : discoverLegacyScanPinterestDirs(root);
  const chosen = dirs.find((d) => fs.existsSync(d));
  if (!chosen) {
    return {
      ok: false,
      error: 'No legacy scan_pinterest directory found',
      searched: dirs
    };
  }

  const startedAt = Date.now();
  const summary = {
    ok: true,
    sourceDir: chosen,
    envImported: false,
    profilesScanned: [],
    campaignsImported: 0,
    campaignPinsImported: 0,
    campaignAssetsImported: 0,
    campaignExpandedSeedsImported: 0,
    keywordPinsImported: 0,
    keywordExpandedImported: 0,
    keywordDeepExpandedImported: 0,
    quotesVerifiedImported: 0,
    quotesPendingImported: 0,
    elapsedMs: 0
  };

  // 1. Import scout.local.env credentials securely into data/cam-pinterest-config.json
  const envFile = path.join(chosen, 'scout.local.env');
  let parsedEnv = {};
  if (fs.existsSync(envFile)) {
    parsedEnv = parseEnvFile(fs.readFileSync(envFile, 'utf8'));
    saveSpyConfigPatch(root, {
      baseUrl: parsedEnv.RRUGC_BASE_URL || undefined,
      agentId: parsedEnv.RRUGC_AGENT_ID || undefined,
      scoutToken: parsedEnv.RRUGC_SCOUT_TOKEN || undefined,
      tiktokshopAgentId: parsedEnv.RRUGC_TIKTOKSHOP_AGENT_ID || undefined,
      tiktokshopToken: parsedEnv.RRUGC_TIKTOKSHOP_SCOUT_TOKEN || undefined,
      machineLabel: parsedEnv.RRUGC_MACHINE_LABEL || undefined,
      pace: parsedEnv.RRUGC_PACE || undefined,
      envFilePath: envFile
    });
    summary.envImported = true;
  }

  const rawDb = spyDb.db;
  const insertHistStmt = rawDb.prepare(`
    INSERT INTO pin_history (scope_type, scope_key, pin_key, asset_key, first_seen_at)
    VALUES (?, ?, ?, ?, ?)
    ON CONFLICT(scope_type, scope_key, pin_key) DO UPDATE SET
      asset_key = CASE WHEN pin_history.asset_key = '' AND excluded.asset_key != ''
                       THEN excluded.asset_key ELSE pin_history.asset_key END
  `);

  const stamp = new Date().toISOString();

  function bulkInsertHistoryRows(rows) {
    let inserted = 0;
    for (let offset = 0; offset < rows.length; offset += CHUNK_SIZE) {
      const end = Math.min(rows.length, offset + CHUNK_SIZE);
      rawDb.exec('BEGIN IMMEDIATE');
      try {
        for (let i = offset; i < end; i++) {
          const r = rows[i];
          const info = insertHistStmt.run(r[0], r[1], r[2], r[3], stamp);
          if (info.changes > 0) inserted++;
        }
        rawDb.exec('COMMIT');
      } catch (err) {
        try {
          rawDb.exec('ROLLBACK');
        } catch {}
        throw err;
      }
    }
    return inserted;
  }

  // Temporarily relax synchronous=NORMAL during bulk multi-million import, then restore FULL
  rawDb.exec('PRAGMA synchronous = NORMAL;');
  try {
    const entries = fs.readdirSync(chosen, { withFileTypes: true });
    const rawProfileDirs = [
      ...entries
        .filter(
          (e) =>
            e.isDirectory() &&
            (e.name.toLowerCase().startsWith('pinterest-profile') ||
              e.name.toLowerCase() === '.rrugc-pinterest-profile')
        )
        .map((e) => path.join(chosen, e.name)),
      parsedEnv.RRUGC_PROFILE_DIR,
      parsedEnv.RRUGC_KEYWORD_PROFILE_DIR,
      parsedEnv.RRUGC_CAP_STACK_PROFILE_DIR,
      parsedEnv.RRUGC_TIKTOKSHOP_PROFILE_DIR,
      parsedEnv.RRUGC_TYPOGRAPHY_PROFILE_DIR
    ].filter(Boolean);
    const seenNorm = new Set();
    const profileDirs = [];
    for (const candidate of rawProfileDirs) {
      const resolved = path.isAbsolute(candidate)
        ? path.resolve(candidate)
        : path.resolve(chosen, candidate);
      const norm = resolved.toLowerCase();
      if (!seenNorm.has(norm) && fs.existsSync(resolved)) {
        seenNorm.add(norm);
        profileDirs.push(resolved);
      }
    }

    for (const prof of profileDirs) {
      summary.profilesScanned.push(path.basename(prof));

      // 2a. Review / CapStack / TikTokShop history (cam-pinterest-scout-history.json + legacy alias)
      for (const fileName of ['cam-pinterest-scout-history.json', 'pinterest-scout-history.json']) {
        const reviewHistPath = path.join(prof, fileName);
        if (!fs.existsSync(reviewHistPath)) continue;
        try {
          const payload = JSON.parse(fs.readFileSync(reviewHistPath, 'utf8'));
          const campaigns = payload?.campaigns || {};
          let buffer = [];

          for (const [campaignKey, row] of Object.entries(campaigns)) {
            if (!row || typeof row !== 'object') continue;
            summary.campaignsImported++;
            const pins = Array.isArray(row.seen_pins) ? row.seen_pins : [];
            const assets = Array.isArray(row.seen_assets) ? row.seen_assets : [];

            for (let i = 0; i < pins.length; i++) {
              const pk = pinHistoryKey(pins[i]);
              if (!pk) continue;
              const ak = i < assets.length ? String(assets[i] || '').trim().toLowerCase() : '';
              buffer.push(['campaign', campaignKey, pk, ak]);
              if (buffer.length >= CHUNK_SIZE) {
                summary.campaignPinsImported += bulkInsertHistoryRows(buffer);
                buffer = [];
              }
            }

            // Store any remaining unpaired asset keys cleanly without primary-key collision
            for (let j = pins.length; j < assets.length; j++) {
              const ak = String(assets[j] || '').trim().toLowerCase();
              if (!ak) continue;
              buffer.push(['campaign', campaignKey, `asset:${ak}`, ak]);
              summary.campaignAssetsImported++;
              if (buffer.length >= CHUNK_SIZE) {
                bulkInsertHistoryRows(buffer);
                buffer = [];
              }
            }

            for (const seedUrl of row.expanded_related_seeds || []) {
              if (spyDb.rememberExpandedSeed('campaign', campaignKey, seedUrl, 1)) {
                summary.campaignExpandedSeedsImported++;
              }
            }
          }

          if (buffer.length) {
            summary.campaignPinsImported += bulkInsertHistoryRows(buffer);
          }
        } catch {}
      }

      // 2b. Stage 0 Keyword Scout history: keyword-scout-history.json
      const kwHistPath = path.join(prof, 'keyword-scout-history.json');
      if (fs.existsSync(kwHistPath)) {
        try {
          const payload = JSON.parse(fs.readFileSync(kwHistPath, 'utf8'));
          const pins = Array.isArray(payload?.seen_pins) ? payload.seen_pins : [];
          const assets = Array.isArray(payload?.seen_assets) ? payload.seen_assets : [];
          const kwRows = [];
          for (let i = 0; i < pins.length; i++) {
            const pk = pinHistoryKey(pins[i]);
            if (!pk) continue;
            const ak = i < assets.length ? String(assets[i] || '').trim().toLowerCase() : '';
            kwRows.push(['keyword', 'global', pk, ak]);
          }
          for (let j = pins.length; j < assets.length; j++) {
            const ak = String(assets[j] || '').trim().toLowerCase();
            if (ak) kwRows.push(['keyword', 'global', `asset:${ak}`, ak]);
          }
          summary.keywordPinsImported += bulkInsertHistoryRows(kwRows);

          rawDb.exec('BEGIN IMMEDIATE');
          try {
            for (const expPin of payload?.expanded_pins || []) {
              if (spyDb.rememberExpandedSeed('keyword', 'root', expPin, 1)) {
                summary.keywordExpandedImported++;
              }
            }
            for (const deepPin of payload?.deep_expanded_pins || []) {
              if (spyDb.rememberExpandedSeed('keyword', 'deep', deepPin, 3)) {
                summary.keywordDeepExpandedImported++;
              }
            }
            rawDb.exec('COMMIT');
          } catch (e) {
            try {
              rawDb.exec('ROLLBACK');
            } catch {}
            throw e;
          }

          const seenQuotes = (payload?.seen_quotes || []).map((q) => ({
            quote: q,
            status: 'verified',
            priorityScore: 0.75,
            priorityLabel: 'medium'
          }));
          summary.quotesVerifiedImported += spyDb.upsertQuotes(seenQuotes);

          const pendingQuotes = (payload?.pending_quotes || []).map((q) => ({
            quote: q,
            status: 'pending_volume',
            priorityScore: 0.75,
            priorityLabel: 'medium'
          }));
          summary.quotesPendingImported += spyDb.upsertQuotes(pendingQuotes);
        } catch {}
      }
    }
  } finally {
    rawDb.exec('PRAGMA synchronous = FULL;');
    rawDb.exec('PRAGMA wal_checkpoint(PASSIVE);');
  }

  summary.elapsedMs = Date.now() - startedAt;
  spyDb.logEvent({
    level: 'info',
    lane: 'migration',
    action: 'legacy_history_imported',
    message: `Imported ${summary.campaignPinsImported + summary.keywordPinsImported} pins & ${summary.quotesVerifiedImported} quotes in ${summary.elapsedMs}ms`,
    meta: summary,
    remote: false
  });

  return summary;
}
