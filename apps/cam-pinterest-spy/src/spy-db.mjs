/* Durable Node 24 SQLite WAL database for CAM Pinterest Spy.
 * Replaces JSON history files, Python log spools, and transient RAM deep-dive queues.
 */
import fs from 'node:fs';
import path from 'node:path';
import { DatabaseSync } from 'node:sqlite';
import { pinHistoryKey, pinimgAssetKey } from './pinterest-utils.mjs';

const nowIso = () => new Date().toISOString();

export function createPinterestSpyDb(root, customDbPath = '') {
  const file = customDbPath || path.join(root, 'data', 'cam-pinterest-spy.sqlite');
  fs.mkdirSync(path.dirname(file), { recursive: true });
  const db = new DatabaseSync(file);
  db.exec(`
    PRAGMA journal_mode = WAL;
    PRAGMA synchronous = FULL;
    PRAGMA busy_timeout = 5000;
    PRAGMA foreign_keys = ON;

    CREATE TABLE IF NOT EXISTS spy_meta (
      key TEXT PRIMARY KEY,
      value TEXT NOT NULL
    );

    CREATE TABLE IF NOT EXISTS spy_sessions (
      id TEXT PRIMARY KEY,
      revision INTEGER NOT NULL DEFAULT 1,
      status TEXT NOT NULL,
      active_lane TEXT,
      profile_scope TEXT NOT NULL DEFAULT 'all',
      tab_id INTEGER,
      detail_tab_id INTEGER,
      state_json TEXT NOT NULL,
      created_at TEXT NOT NULL,
      updated_at TEXT NOT NULL
    );

    CREATE TABLE IF NOT EXISTS pin_history (
      scope_type TEXT NOT NULL,
      scope_key TEXT NOT NULL,
      pin_key TEXT NOT NULL,
      asset_key TEXT NOT NULL DEFAULT '',
      first_seen_at TEXT NOT NULL,
      PRIMARY KEY (scope_type, scope_key, pin_key)
    );
    CREATE INDEX IF NOT EXISTS ix_pin_history_asset
      ON pin_history(scope_type, scope_key, asset_key)
      WHERE asset_key != '';

    CREATE TABLE IF NOT EXISTS expanded_seeds (
      scope_type TEXT NOT NULL,
      scope_key TEXT NOT NULL,
      pin_key TEXT NOT NULL,
      depth INTEGER NOT NULL DEFAULT 1,
      expanded_at TEXT NOT NULL,
      PRIMARY KEY (scope_type, scope_key, pin_key)
    );

    CREATE TABLE IF NOT EXISTS pin_observations (
      pin_key TEXT PRIMARY KEY,
      pin_id TEXT NOT NULL,
      image_url TEXT NOT NULL,
      asset_key TEXT NOT NULL,
      alt_text TEXT,
      context_text TEXT,
      lane TEXT NOT NULL,
      source_query TEXT,
      campaign_id TEXT,
      rendition_score INTEGER NOT NULL DEFAULT 0,
      is_picked INTEGER NOT NULL DEFAULT 0,
      first_seen_at TEXT NOT NULL,
      updated_at TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS ix_pin_obs_lane ON pin_observations(lane, updated_at DESC);

    CREATE TABLE IF NOT EXISTS quote_keywords (
      quote_norm TEXT PRIMARY KEY,
      quote TEXT NOT NULL,
      status TEXT NOT NULL DEFAULT 'pending_volume',
      priority_score REAL NOT NULL DEFAULT 0,
      priority_label TEXT NOT NULL DEFAULT 'low',
      search_volume INTEGER,
      competition TEXT,
      cpc_low REAL,
      cpc_high REAL,
      market_score REAL NOT NULL DEFAULT 0,
      market_opportunity INTEGER NOT NULL DEFAULT 0,
      picked_keyword INTEGER NOT NULL DEFAULT 0,
      source_pin_url TEXT,
      source_image_url TEXT,
      tm_risk TEXT NOT NULL DEFAULT 'not_checked',
      first_seen_at TEXT NOT NULL,
      updated_at TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS ix_quote_keywords_vol
      ON quote_keywords(search_volume DESC, updated_at DESC);
    CREATE INDEX IF NOT EXISTS ix_quote_keywords_status
      ON quote_keywords(status, updated_at DESC);

    CREATE TABLE IF NOT EXISTS deep_dive_queue (
      pin_key TEXT PRIMARY KEY,
      image_url TEXT NOT NULL,
      alt_text TEXT,
      root_pin_url TEXT NOT NULL,
      depth INTEGER NOT NULL DEFAULT 1,
      max_depth INTEGER NOT NULL DEFAULT 3,
      priority_score REAL NOT NULL DEFAULT 0,
      max_search_volume INTEGER NOT NULL DEFAULT 0,
      low_comp_volume INTEGER NOT NULL DEFAULT 0,
      market_score REAL NOT NULL DEFAULT 0,
      market_opportunity INTEGER NOT NULL DEFAULT 0,
      status TEXT NOT NULL DEFAULT 'queued',
      created_at TEXT NOT NULL,
      updated_at TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS ix_deep_dive_priority
      ON deep_dive_queue(status, market_opportunity DESC, market_score DESC, priority_score DESC);

    CREATE TABLE IF NOT EXISTS spy_keyword_tree (
      keyword_norm TEXT PRIMARY KEY,
      keyword TEXT NOT NULL,
      source_kind TEXT NOT NULL,
      parent_keyword TEXT,
      origin_pin_url TEXT,
      status TEXT NOT NULL DEFAULT 'discovered',
      score REAL NOT NULL DEFAULT 0,
      tm_risk TEXT NOT NULL DEFAULT 'not_checked',
      synced_to_cam INTEGER NOT NULL DEFAULT 0,
      first_seen_at TEXT NOT NULL,
      updated_at TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS ix_spy_tree_updated ON spy_keyword_tree(updated_at DESC);

    CREATE TABLE IF NOT EXISTS cap_stack_fingerprints (
      asset_key PRIMARY KEY,
      image_url TEXT NOT NULL,
      dhash_hex TEXT NOT NULL,
      r INTEGER NOT NULL,
      g INTEGER NOT NULL,
      b INTEGER NOT NULL,
      updated_at TEXT NOT NULL
    );

    CREATE TABLE IF NOT EXISTS remote_log_outbox (
      event_id TEXT PRIMARY KEY,
      workspace TEXT NOT NULL DEFAULT 'gatorhats',
      event_json TEXT NOT NULL,
      created_at_ms INTEGER NOT NULL
    );
    CREATE INDEX IF NOT EXISTS ix_remote_log_created
      ON remote_log_outbox(workspace, created_at_ms ASC);

    CREATE TABLE IF NOT EXISTS system_logs (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      event_id TEXT NOT NULL,
      at TEXT NOT NULL,
      level TEXT NOT NULL,
      lane TEXT NOT NULL,
      action TEXT NOT NULL,
      message TEXT NOT NULL,
      meta_json TEXT NOT NULL DEFAULT '{}'
    );
    CREATE INDEX IF NOT EXISTS ix_system_logs_at ON system_logs(id DESC);
  `);

  function inTx(fn) {
    db.exec('BEGIN IMMEDIATE');
    try {
      const res = fn();
      db.exec('COMMIT');
      return res;
    } catch (err) {
      try {
        db.exec('ROLLBACK');
      } catch {}
      throw err;
    }
  }

  // --- Sessions & Checkpoints (CAS fenced) ---
  const getLatestSessionStmt = db.prepare(
    'SELECT * FROM spy_sessions ORDER BY updated_at DESC, revision DESC LIMIT 1'
  );
  const getSessionByIdStmt = db.prepare('SELECT * FROM spy_sessions WHERE id = ?');
  const insertSessionStmt = db.prepare(`
    INSERT INTO spy_sessions (
      id, revision, status, active_lane, profile_scope, tab_id, detail_tab_id,
      state_json, created_at, updated_at
    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
  `);
  const updateSessionStmt = db.prepare(`
    UPDATE spy_sessions
       SET revision = ?, status = ?, active_lane = ?, profile_scope = ?,
           tab_id = ?, detail_tab_id = ?, state_json = ?, updated_at = ?
     WHERE id = ? AND revision = ?
  `);

  function getLatestSession() {
    const row = getLatestSessionStmt.get();
    if (!row) return null;
    let state = {};
    try {
      state = JSON.parse(row.state_json);
    } catch {}
    return {
      id: row.id,
      revision: row.revision,
      status: row.status,
      activeLane: row.active_lane,
      profileScope: row.profile_scope,
      tabId: row.tab_id,
      detailTabId: row.detail_tab_id,
      createdAt: row.created_at,
      updatedAt: row.updated_at,
      state
    };
  }

  function saveSessionCheckpoint(input) {
    return inTx(() => {
      const id = String(input.id || '').trim();
      if (!id) throw new Error('Session id is required');
      const at = nowIso();
      const existing = getSessionByIdStmt.get(id);
      const status = String(input.status || 'idle');
      const activeLane = input.activeLane ? String(input.activeLane) : null;
      const profileScope = String(input.profileScope || 'all');
      const tabId = Number.isInteger(input.tabId) ? input.tabId : null;
      const detailTabId = Number.isInteger(input.detailTabId) ? input.detailTabId : null;
      if (!existing) {
        const revision = Math.max(1, Number(input.revision) || 1);
        const statePayload = { ...(input.state || {}), id, revision, status, updatedAt: at };
        insertSessionStmt.run(
          id,
          revision,
          status,
          activeLane,
          profileScope,
          tabId,
          detailTabId,
          JSON.stringify(statePayload),
          at,
          at
        );
        return getLatestSession();
      }
      if (
        input.expectedRevision !== undefined &&
        Number(input.expectedRevision) !== existing.revision
      ) {
        const err = new Error(
          `Checkpoint revision conflict: expected ${input.expectedRevision}, actual ${existing.revision}`
        );
        err.code = 'CHECKPOINT_REVISION_CONFLICT';
        throw err;
      }
      const nextRev = existing.revision + 1;
      const statePayload = { ...(input.state || {}), id, revision: nextRev, status, updatedAt: at };
      const changes = updateSessionStmt.run(
        nextRev,
        status,
        activeLane,
        profileScope,
        tabId,
        detailTabId,
        JSON.stringify(statePayload),
        at,
        id,
        existing.revision
      ).changes;
      if (!changes) {
        const err = new Error('Concurrent checkpoint update conflict');
        err.code = 'CHECKPOINT_REVISION_CONFLICT';
        throw err;
      }
      return {
        id,
        revision: nextRev,
        status,
        activeLane,
        profileScope,
        tabId,
        detailTabId,
        createdAt: existing.created_at,
        updatedAt: at,
        state: statePayload
      };
    });
  }

  // --- Pin History & Deduplication ---
  const insertHistoryStmt = db.prepare(`
    INSERT INTO pin_history (scope_type, scope_key, pin_key, asset_key, first_seen_at)
    VALUES (?, ?, ?, ?, ?)
    ON CONFLICT(scope_type, scope_key, pin_key) DO UPDATE SET
      asset_key = CASE WHEN pin_history.asset_key = '' AND excluded.asset_key != ''
                       THEN excluded.asset_key ELSE pin_history.asset_key END
  `);
  const hasPinStmt = db.prepare(
    'SELECT 1 FROM pin_history WHERE scope_type = ? AND scope_key = ? AND pin_key = ? LIMIT 1'
  );
  const hasAssetStmt = db.prepare(
    "SELECT 1 FROM pin_history WHERE scope_type = ? AND scope_key = ? AND asset_key = ? AND asset_key != '' LIMIT 1"
  );

  function rememberPins(scopeType, scopeKeys, rows) {
    const keys = (Array.isArray(scopeKeys) ? scopeKeys : [scopeKeys])
      .map((k) => String(k || '').trim())
      .filter(Boolean);
    if (!keys.length || !Array.isArray(rows) || !rows.length) return 0;
    const at = nowIso();
    return inTx(() => {
      let added = 0;
      for (const raw of rows) {
        const pinUrl = typeof raw === 'string' ? raw : raw?.pin_url || raw?.pinUrl || '';
        const imgUrl = typeof raw === 'string' ? '' : raw?.image_url || raw?.imageUrl || '';
        const pinKey = pinHistoryKey(pinUrl);
        if (!pinKey) continue;
        const assetKey = imgUrl ? pinimgAssetKey(imgUrl) : String(raw?.asset_key || '').toLowerCase();
        for (const sk of keys) {
          const info = insertHistoryStmt.run(scopeType, sk, pinKey, assetKey || '', at);
          if (info.changes > 0) added++;
        }
      }
      return added;
    });
  }

  function isPinOrAssetSeen(scopeType, scopeKeys, pinUrl, imageUrl = '') {
    const keys = (Array.isArray(scopeKeys) ? scopeKeys : [scopeKeys])
      .map((k) => String(k || '').trim())
      .filter(Boolean);
    const pinKey = pinHistoryKey(pinUrl);
    const assetKey = imageUrl ? pinimgAssetKey(imageUrl) : '';
    for (const sk of keys) {
      if (pinKey && hasPinStmt.get(scopeType, sk, pinKey)) return true;
      if (assetKey && hasAssetStmt.get(scopeType, sk, assetKey)) return true;
    }
    return false;
  }

  // --- Expanded Seeds ---
  const upsertExpandedStmt = db.prepare(`
    INSERT INTO expanded_seeds (scope_type, scope_key, pin_key, depth, expanded_at)
    VALUES (?, ?, ?, ?, ?)
    ON CONFLICT(scope_type, scope_key, pin_key) DO UPDATE SET
      depth = MAX(expanded_seeds.depth, excluded.depth),
      expanded_at = excluded.expanded_at
  `);
  const hasExpandedStmt = db.prepare(
    'SELECT 1 FROM expanded_seeds WHERE scope_type = ? AND scope_key = ? AND pin_key = ? LIMIT 1'
  );

  function rememberExpandedSeed(scopeType, scopeKey, pinUrl, depth = 1) {
    const pinKey = pinHistoryKey(pinUrl);
    if (!pinKey || !scopeKey) return false;
    upsertExpandedStmt.run(scopeType, String(scopeKey), pinKey, Number(depth) || 1, nowIso());
    return true;
  }

  function isSeedExpanded(scopeType, scopeKey, pinUrl) {
    const pinKey = pinHistoryKey(pinUrl);
    if (!pinKey || !scopeKey) return false;
    return Boolean(hasExpandedStmt.get(scopeType, String(scopeKey), pinKey));
  }

  // --- Pin Observations Archive ---
  const upsertPinObsStmt = db.prepare(`
    INSERT INTO pin_observations (
      pin_key, pin_id, image_url, asset_key, alt_text, context_text, lane,
      source_query, campaign_id, rendition_score, is_picked, first_seen_at, updated_at
    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    ON CONFLICT(pin_key) DO UPDATE SET
      image_url = CASE WHEN excluded.rendition_score >= pin_observations.rendition_score AND excluded.image_url != ''
                       THEN excluded.image_url ELSE pin_observations.image_url END,
      asset_key = CASE WHEN excluded.asset_key != '' THEN excluded.asset_key ELSE pin_observations.asset_key END,
      alt_text = COALESCE(excluded.alt_text, pin_observations.alt_text),
      context_text = COALESCE(excluded.context_text, pin_observations.context_text),
      rendition_score = MAX(pin_observations.rendition_score, excluded.rendition_score),
      is_picked = MAX(pin_observations.is_picked, excluded.is_picked),
      updated_at = excluded.updated_at
  `);

  function recordPinObservations(rows, meta = {}) {
    if (!Array.isArray(rows) || !rows.length) return 0;
    const at = nowIso();
    return inTx(() => {
      let count = 0;
      for (const r of rows) {
        const pinKey = pinHistoryKey(r.pin_url || r.pinUrl || '');
        if (!pinKey) continue;
        const m = /\/pin\/([0-9]+)\//.exec(pinKey);
        const pinId = m ? m[1] : pinKey;
        const imageUrl = String(r.image_url || r.imageUrl || '').trim();
        const assetKey = pinimgAssetKey(imageUrl);
        upsertPinObsStmt.run(
          pinKey,
          pinId,
          imageUrl,
          assetKey,
          r.alt_text || r.altText || null,
          r.context_text || r.contextText || null,
          String(meta.lane || r.lane || 'spy'),
          meta.sourceQuery ? String(meta.sourceQuery).slice(0, 300) : null,
          meta.campaignId ? String(meta.campaignId).slice(0, 120) : null,
          Number(r.renditionScore || 0),
          r.isPicked ? 1 : 0,
          at,
          at
        );
        count++;
      }
      return count;
    });
  }

  // --- Stage 0 Quote Keywords ---
  const upsertQuoteStmt = db.prepare(`
    INSERT INTO quote_keywords (
      quote_norm, quote, status, priority_score, priority_label,
      search_volume, competition, cpc_low, cpc_high, market_score,
      market_opportunity, picked_keyword, source_pin_url, source_image_url,
      tm_risk, first_seen_at, updated_at
    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    ON CONFLICT(quote_norm) DO UPDATE SET
      status = CASE WHEN quote_keywords.status = 'verified' AND excluded.status = 'pending_volume'
                    THEN 'verified' ELSE excluded.status END,
      priority_score = MAX(quote_keywords.priority_score, excluded.priority_score),
      priority_label = CASE WHEN excluded.priority_score >= quote_keywords.priority_score
                            THEN excluded.priority_label ELSE quote_keywords.priority_label END,
      search_volume = COALESCE(excluded.search_volume, quote_keywords.search_volume),
      competition = COALESCE(excluded.competition, quote_keywords.competition),
      cpc_low = COALESCE(excluded.cpc_low, quote_keywords.cpc_low),
      cpc_high = COALESCE(excluded.cpc_high, quote_keywords.cpc_high),
      market_score = MAX(quote_keywords.market_score, excluded.market_score),
      market_opportunity = MAX(quote_keywords.market_opportunity, excluded.market_opportunity),
      picked_keyword = MAX(quote_keywords.picked_keyword, excluded.picked_keyword),
      source_pin_url = COALESCE(excluded.source_pin_url, quote_keywords.source_pin_url),
      source_image_url = COALESCE(excluded.source_image_url, quote_keywords.source_image_url),
      tm_risk = CASE WHEN excluded.tm_risk != 'not_checked' THEN excluded.tm_risk ELSE quote_keywords.tm_risk END,
      updated_at = excluded.updated_at
  `);
  const hasQuoteStmt = db.prepare('SELECT status FROM quote_keywords WHERE quote_norm = ?');
  const listPendingQuotesStmt = db.prepare(
    "SELECT quote, source_pin_url, source_image_url FROM quote_keywords WHERE status = 'pending_volume' ORDER BY updated_at ASC LIMIT ?"
  );

  function normalizeQuoteKey(q) {
    return String(q || '').trim().replace(/\s+/g, ' ').toLowerCase();
  }

  function isQuoteKnown(q) {
    const norm = normalizeQuoteKey(q);
    return norm ? Boolean(hasQuoteStmt.get(norm)) : false;
  }

  function upsertQuotes(entries) {
    if (!Array.isArray(entries) || !entries.length) return 0;
    const at = nowIso();
    return inTx(() => {
      let n = 0;
      for (const e of entries) {
        const quote = String(e.quote || '').trim().replace(/\s+/g, ' ').slice(0, 240);
        const norm = normalizeQuoteKey(quote);
        if (!norm) continue;
        upsertQuoteStmt.run(
          norm,
          quote,
          e.status || 'pending_volume',
          Number(e.priorityScore || 0),
          String(e.priorityLabel || 'low'),
          e.searchVolume != null ? Number(e.searchVolume) : null,
          e.competition ? String(e.competition) : null,
          e.cpcLow != null ? Number(e.cpcLow) : null,
          e.cpcHigh != null ? Number(e.cpcHigh) : null,
          Number(e.marketScore || 0),
          e.marketOpportunity ? 1 : 0,
          e.pickedKeyword ? 1 : 0,
          e.sourcePinUrl || null,
          e.sourceImageUrl || null,
          e.tmRisk || 'not_checked',
          at,
          at
        );
        n++;
      }
      return n;
    });
  }

  function getPendingVolumeQuotes(limit = 40) {
    return listPendingQuotesStmt.all(Math.max(1, Math.min(50, limit)));
  }

  // --- Deep-Dive Queue ---
  const enqueueDeepDiveStmt = db.prepare(`
    INSERT INTO deep_dive_queue (
      pin_key, image_url, alt_text, root_pin_url, depth, max_depth,
      priority_score, max_search_volume, low_comp_volume, market_score,
      market_opportunity, status, created_at, updated_at
    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'queued', ?, ?)
    ON CONFLICT(pin_key) DO UPDATE SET
      max_depth = MAX(deep_dive_queue.max_depth, excluded.max_depth),
      priority_score = MAX(deep_dive_queue.priority_score, excluded.priority_score),
      max_search_volume = MAX(deep_dive_queue.max_search_volume, excluded.max_search_volume),
      market_score = MAX(deep_dive_queue.market_score, excluded.market_score),
      market_opportunity = MAX(deep_dive_queue.market_opportunity, excluded.market_opportunity),
      updated_at = excluded.updated_at
  `);
  const claimDeepDiveStmt = db.prepare(`
    SELECT * FROM deep_dive_queue
     WHERE status = 'queued' AND depth <= max_depth
     ORDER BY market_opportunity DESC, market_score DESC, low_comp_volume DESC,
              max_search_volume DESC, priority_score DESC, depth ASC
     LIMIT ?
  `);
  const markDeepDiveStmt = db.prepare(
    'UPDATE deep_dive_queue SET status = ?, updated_at = ? WHERE pin_key = ?'
  );

  function enqueueDeepDiveSeed(seed) {
    const pinKey = pinHistoryKey(seed.pinUrl);
    if (!pinKey) return false;
    if (isSeedExpanded('keyword', 'deep', pinKey)) return false;
    const at = nowIso();
    enqueueDeepDiveStmt.run(
      pinKey,
      String(seed.imageUrl || ''),
      seed.altText || null,
      pinHistoryKey(seed.rootPinUrl || pinKey) || pinKey,
      Number(seed.depth || 1),
      Number(seed.maxDepth || 3),
      Number(seed.priorityScore || 0),
      Number(seed.maxSearchVolume || 0),
      Number(seed.lowCompVolume || 0),
      Number(seed.marketScore || 0),
      seed.marketOpportunity ? 1 : 0,
      at,
      at
    );
    return true;
  }

  function popDeepDiveSeeds(limit = 2) {
    const rows = claimDeepDiveStmt.all(Math.max(1, Math.min(10, limit)));
    return rows;
  }

  function completeDeepDiveSeed(pinUrl, status = 'done') {
    const pinKey = pinHistoryKey(pinUrl);
    if (!pinKey) return;
    inTx(() => {
      markDeepDiveStmt.run(status, nowIso(), pinKey);
      if (status === 'done') {
        rememberExpandedSeed('keyword', 'deep', pinKey, 1);
      }
    });
  }

  // --- Spy Keyword Tree (Autocomplete / Guided Chips / Manual Picks) ---
  const upsertSpyTreeStmt = db.prepare(`
    INSERT INTO spy_keyword_tree (
      keyword_norm, keyword, source_kind, parent_keyword, origin_pin_url,
      status, score, tm_risk, synced_to_cam, first_seen_at, updated_at
    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    ON CONFLICT(keyword_norm) DO UPDATE SET
      score = MAX(spy_keyword_tree.score, excluded.score),
      tm_risk = CASE WHEN excluded.tm_risk != 'not_checked' THEN excluded.tm_risk ELSE spy_keyword_tree.tm_risk END,
      synced_to_cam = MAX(spy_keyword_tree.synced_to_cam, excluded.synced_to_cam),
      updated_at = excluded.updated_at
  `);

  function upsertSpyKeywords(items) {
    if (!Array.isArray(items) || !items.length) return 0;
    const at = nowIso();
    return inTx(() => {
      let count = 0;
      for (const item of items) {
        const keyword = String(item.keyword || '').trim().replace(/\s+/g, ' ').slice(0, 200);
        const norm = keyword.toLowerCase();
        if (norm.length < 3) continue;
        upsertSpyTreeStmt.run(
          norm,
          keyword,
          String(item.sourceKind || 'autocomplete').slice(0, 50),
          item.parentKeyword ? String(item.parentKeyword).slice(0, 200) : null,
          item.originPinUrl ? pinHistoryKey(item.originPinUrl) || null : null,
          String(item.status || 'discovered'),
          Number(item.score || 1),
          String(item.tmRisk || 'not_checked'),
          item.syncedToCam ? 1 : 0,
          at,
          at
        );
        count++;
      }
      return count;
    });
  }

  // --- Cap Stack Fingerprints ---
  const getFpStmt = db.prepare('SELECT * FROM cap_stack_fingerprints WHERE asset_key = ?');
  const putFpStmt = db.prepare(`
    INSERT INTO cap_stack_fingerprints (asset_key, image_url, dhash_hex, r, g, b, updated_at)
    VALUES (?, ?, ?, ?, ?, ?, ?)
    ON CONFLICT(asset_key) DO UPDATE SET
      dhash_hex = excluded.dhash_hex, r = excluded.r, g = excluded.g, b = excluded.b, updated_at = excluded.updated_at
  `);

  function getFingerprint(imageUrlOrAssetKey) {
    const key = imageUrlOrAssetKey.includes('://')
      ? pinimgAssetKey(imageUrlOrAssetKey)
      : String(imageUrlOrAssetKey || '').toLowerCase();
    if (!key) return null;
    const row = getFpStmt.get(key);
    if (!row) return null;
    return { assetKey: row.asset_key, dhashHex: row.dhash_hex, rgb: [row.r, row.g, row.b] };
  }

  function saveFingerprints(rows) {
    if (!Array.isArray(rows) || !rows.length) return 0;
    const at = nowIso();
    return inTx(() => {
      let n = 0;
      for (const row of rows) {
        const key = row.assetKey || pinimgAssetKey(row.imageUrl || '');
        if (!key || !/^[0-9a-f]{16}$/i.test(String(row.dhashHex || ''))) continue;
        const [r, g, b] = Array.isArray(row.rgb) ? row.rgb : [0, 0, 0];
        putFpStmt.run(
          key.toLowerCase(),
          String(row.imageUrl || ''),
          String(row.dhashHex).toLowerCase(),
          Math.max(0, Math.min(255, Math.round(Number(r) || 0))),
          Math.max(0, Math.min(255, Math.round(Number(g) || 0))),
          Math.max(0, Math.min(255, Math.round(Number(b) || 0))),
          at
        );
        n++;
      }
      return n;
    });
  }

  // --- Remote Log Outbox & Local System Logs ---
  const putOutboxStmt = db.prepare(
    'INSERT OR IGNORE INTO remote_log_outbox (event_id, workspace, event_json, created_at_ms) VALUES (?, ?, ?, ?)'
  );
  const readOutboxStmt = db.prepare(
    'SELECT event_id, event_json FROM remote_log_outbox WHERE workspace = ? ORDER BY created_at_ms ASC LIMIT ?'
  );
  const delOutboxStmt = db.prepare('DELETE FROM remote_log_outbox WHERE event_id = ?');
  const pruneOutboxStmt = db.prepare('DELETE FROM remote_log_outbox WHERE created_at_ms < ?');
  const putSysLogStmt = db.prepare(`
    INSERT INTO system_logs (event_id, at, level, lane, action, message, meta_json)
    VALUES (?, ?, ?, ?, ?, ?, ?)
  `);
  const pruneSysLogStmt = db.prepare(
    'DELETE FROM system_logs WHERE id NOT IN (SELECT id FROM system_logs ORDER BY id DESC LIMIT 2500)'
  );

  function logEvent({ level = 'info', lane = 'system', action, message = '', meta = {}, remote = true, workspace = 'gatorhats' }) {
    const at = nowIso();
    const eventId = `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
    const safeAction = String(action || 'event').slice(0, 100);
    const safeMsg = String(message || '').slice(0, 400);
    putSysLogStmt.run(eventId, at, level, lane, safeAction, safeMsg, JSON.stringify(meta || {}));
    if (Math.random() < 0.03) pruneSysLogStmt.run();
    if (remote) {
      const remoteEvent = {
        event_id: eventId,
        event_type: safeAction,
        level: ['error', 'warning', 'info'].includes(level) ? level : 'info',
        occurred_at: at,
        payload: {
          ts: at,
          event: safeAction,
          scout_type: lane,
          ...meta
        }
      };
      putOutboxStmt.run(eventId, workspace, JSON.stringify(remoteEvent), Date.now());
    }
    return eventId;
  }

  function peekRemoteLogs(workspace = 'gatorhats', limit = 50) {
    pruneOutboxStmt.run(Date.now() - 10 * 86400 * 1000);
    return readOutboxStmt.all(workspace, limit).map((r) => ({
      eventId: r.event_id,
      event: JSON.parse(r.event_json)
    }));
  }

  function ackRemoteLogs(eventIds) {
    if (!Array.isArray(eventIds) || !eventIds.length) return;
    inTx(() => {
      for (const id of eventIds) delOutboxStmt.run(id);
    });
  }

  // --- Diagnostics Queries & Stats (O(log N) MAX(rowid) fast-path for 5M+ pin_history) ---
  let cachedHistoryPins = { value: 0, at: 0 };
  const maxHistoryRowidStmt = db.prepare('SELECT COALESCE(MAX(rowid), 0) AS n FROM pin_history');
  const exactHistoryCountStmt = db.prepare('SELECT COUNT(*) AS n FROM pin_history');
  function getStats() {
    const now = Date.now();
    if (!cachedHistoryPins.at || now - cachedHistoryPins.at > 60_000) {
      const approx = Number(maxHistoryRowidStmt.get()?.n || 0);
      const count = approx >= 50_000 ? approx : Number(exactHistoryCountStmt.get()?.n || 0);
      cachedHistoryPins = { value: count, at: now };
    }
    const counts = {
      historyPins: cachedHistoryPins.value,
      observedPins: Number(db.prepare('SELECT COUNT(*) AS n FROM pin_observations').get()?.n || 0),
      pickedPins: Number(
        db.prepare('SELECT COUNT(*) AS n FROM pin_observations WHERE is_picked = 1').get()?.n || 0
      ),
      quotesTotal: Number(db.prepare('SELECT COUNT(*) AS n FROM quote_keywords').get()?.n || 0),
      quotesVerified: Number(
        db.prepare("SELECT COUNT(*) AS n FROM quote_keywords WHERE status = 'verified'").get()?.n || 0
      ),
      quotesMarketOpportunity: Number(
        db.prepare('SELECT COUNT(*) AS n FROM quote_keywords WHERE market_opportunity = 1').get()?.n || 0
      ),
      quotesTmConflict: Number(
        db.prepare("SELECT COUNT(*) AS n FROM quote_keywords WHERE tm_risk = 'potential_conflict'").get()?.n || 0
      ),
      deepDiveQueued: Number(
        db.prepare("SELECT COUNT(*) AS n FROM deep_dive_queue WHERE status = 'queued'").get()?.n || 0
      ),
      keywordTreeTotal: Number(db.prepare('SELECT COUNT(*) AS n FROM spy_keyword_tree').get()?.n || 0),
      capStackFingerprints: Number(
        db.prepare('SELECT COUNT(*) AS n FROM cap_stack_fingerprints').get()?.n || 0
      ),
      outboxPending: Number(db.prepare('SELECT COUNT(*) AS n FROM remote_log_outbox').get()?.n || 0)
    };
    return counts;
  }

  function queryQuotes({ q = '', status = '', tmRisk = '', minVolume = 0, page = 1, pageSize = 50 } = {}) {
    const clauses = ['1=1'];
    const params = [];
    if (q.trim()) {
      clauses.push('(quote LIKE ? OR source_pin_url LIKE ?)');
      const like = `%${q.trim()}%`;
      params.push(like, like);
    }
    if (status.trim()) {
      clauses.push('status = ?');
      params.push(status.trim());
    }
    if (tmRisk.trim()) {
      clauses.push('tm_risk = ?');
      params.push(tmRisk.trim());
    }
    if (Number(minVolume) > 0) {
      clauses.push('COALESCE(search_volume, 0) >= ?');
      params.push(Number(minVolume));
    }
    const where = clauses.join(' AND ');
    const safeSize = Math.max(10, Math.min(500, Number(pageSize) || 50));
    const safePage = Math.max(1, Number(page) || 1);
    const offset = (safePage - 1) * safeSize;
    const total = Number(
      db.prepare(`SELECT COUNT(*) AS n FROM quote_keywords WHERE ${where}`).get(...params)?.n || 0
    );
    const items = db
      .prepare(
        `SELECT * FROM quote_keywords WHERE ${where}
          ORDER BY COALESCE(search_volume, -1) DESC, priority_score DESC, updated_at DESC
          LIMIT ? OFFSET ?`
      )
      .all(...params, safeSize, offset);
    return { total, page: safePage, pageSize: safeSize, items };
  }

  function queryPins({ q = '', lane = '', pickedOnly = false, page = 1, pageSize = 50 } = {}) {
    const clauses = ['1=1'];
    const params = [];
    if (q.trim()) {
      clauses.push('(pin_key LIKE ? OR COALESCE(alt_text, \'\') LIKE ? OR COALESCE(source_query, \'\') LIKE ?)');
      const like = `%${q.trim()}%`;
      params.push(like, like, like);
    }
    if (lane.trim()) {
      clauses.push('lane = ?');
      params.push(lane.trim());
    }
    if (pickedOnly) {
      clauses.push('is_picked = 1');
    }
    const where = clauses.join(' AND ');
    const safeSize = Math.max(10, Math.min(500, Number(pageSize) || 50));
    const safePage = Math.max(1, Number(page) || 1);
    const offset = (safePage - 1) * safeSize;
    const total = Number(
      db.prepare(`SELECT COUNT(*) AS n FROM pin_observations WHERE ${where}`).get(...params)?.n || 0
    );
    const items = db
      .prepare(
        `SELECT * FROM pin_observations WHERE ${where}
          ORDER BY updated_at DESC
          LIMIT ? OFFSET ?`
      )
      .all(...params, safeSize, offset);
    return { total, page: safePage, pageSize: safeSize, items };
  }

  function queryKeywordTree({ q = '', sourceKind = '', page = 1, pageSize = 50 } = {}) {
    const clauses = ['1=1'];
    const params = [];
    if (q.trim()) {
      clauses.push('(keyword LIKE ? OR COALESCE(parent_keyword, \'\') LIKE ?)');
      const like = `%${q.trim()}%`;
      params.push(like, like);
    }
    if (sourceKind.trim()) {
      clauses.push('source_kind = ?');
      params.push(sourceKind.trim());
    }
    const where = clauses.join(' AND ');
    const safeSize = Math.max(10, Math.min(500, Number(pageSize) || 50));
    const safePage = Math.max(1, Number(page) || 1);
    const offset = (safePage - 1) * safeSize;
    const total = Number(
      db.prepare(`SELECT COUNT(*) AS n FROM spy_keyword_tree WHERE ${where}`).get(...params)?.n || 0
    );
    const items = db
      .prepare(
        `SELECT * FROM spy_keyword_tree WHERE ${where}
          ORDER BY updated_at DESC, score DESC
          LIMIT ? OFFSET ?`
      )
      .all(...params, safeSize, offset);
    return { total, page: safePage, pageSize: safeSize, items };
  }

  function queryLogs(limit = 120) {
    return db
      .prepare('SELECT * FROM system_logs ORDER BY id DESC LIMIT ?')
      .all(Math.max(1, Math.min(500, Number(limit) || 120)));
  }

  function close() {
    try {
      db.close();
    } catch {}
  }

  return {
    file,
    db,
    inTx,
    getLatestSession,
    saveSessionCheckpoint,
    rememberPins,
    isPinOrAssetSeen,
    rememberExpandedSeed,
    isSeedExpanded,
    recordPinObservations,
    isQuoteKnown,
    upsertQuotes,
    getPendingVolumeQuotes,
    enqueueDeepDiveSeed,
    popDeepDiveSeeds,
    completeDeepDiveSeed,
    upsertSpyKeywords,
    getFingerprint,
    saveFingerprints,
    logEvent,
    peekRemoteLogs,
    ackRemoteLogs,
    getStats,
    queryQuotes,
    queryPins,
    queryKeywordTree,
    queryLogs,
    close
  };
}
