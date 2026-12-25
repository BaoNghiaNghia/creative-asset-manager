/* USPTO Wordmark & TMHunt Class 025 SQLite Screener for Pinterest Quotes & Keywords.
 * - Maintains an owned WAL SQLite DB at data/trademark.sqlite (or explicitPath for tests)
 *   containing both offline `tm_marks` and 7-day cached Class 025 `tmhunt_terms`.
 * - Automatically seeds from sibling CAM-Etsy-Spy / CAM Etsy Spy Product `trademark.sqlite` if present.
 * - Supports synchronous `screenKeyword(kw)` (0ms SQLite lookup) AND conservative async
 *   `screenKeywordAsync(kw)` (1 serialized batch POST per 2.5s with circuit breaker).
 * - Partial data never produces a "safe" verdict; returns potential_conflict, review,
 *   no_match_in_loaded_data, or not_checked.
 */
import fs from 'node:fs';
import path from 'node:path';
import { DatabaseSync } from 'node:sqlite';

export const TMHUNT_SEARCH_URL = 'http://www.tmhunt.com/search.php';
export const TMHUNT_AS_OF = '2026-07-24';
const TERM_TTL_MS = 7 * 86_400_000;
const MAX_UPSTREAM_TERMS = 12;

const APPAREL_RE =
  /\b(?:t-?shirts?|tee|shirts?|sweatshirts?|hoodies?|hats?|caps?|trucker|snapback|embroidered|baseball|unisex|apparel|graphic|dad\s+hat|visor|beanie)\b/gi;
const BLANK_SUPPLIER_RE =
  /\b(?:comfort\s+colou?rs?|gildan|bella\s*\+?\s*canvas|yupoong|flexfit|richardson\s*112|richardson|otto\s+cap)\b/gi;

const GENERIC_WORDS = new Set([
  'shirt', 'shirts', 'tshirt', 'tee', 'hoodie', 'hoodies', 'sweatshirt',
  'hat', 'hats', 'cap', 'caps', 'trucker', 'snapback', 'baseball', 'embroidered',
  'graphic', 'design', 'unisex', 'trending', 'gift', 'gifts', 'apparel', 'saying',
  'funny', 'vintage', 'retro', 'mens', 'womens', 'for', 'the', 'and', 'with',
  'new', 'custom', 'in', 'on', 'of', 'a', 'an', 'to'
]);

export function normalizeMark(value) {
  return String(value || '')
    .normalize('NFKD')
    .replace(/[\u0300-\u036f]/g, '')
    .toLowerCase()
    .replace(/&/g, ' and ')
    .replace(/[^a-z0-9]+/g, ' ')
    .trim()
    .replace(/\s+/g, ' ')
    .slice(0, 220);
}

export function stripBlankSuppliers(value) {
  return String(value || '').replace(BLANK_SUPPLIER_RE, ' ');
}

export function containsBlankSupplier(value) {
  BLANK_SUPPLIER_RE.lastIndex = 0;
  return BLANK_SUPPLIER_RE.test(String(value || ''));
}

function meaningfulWords(text) {
  return normalizeMark(stripBlankSuppliers(text))
    .split(' ')
    .filter((w) => w && !GENERIC_WORDS.has(w));
}

export function candidatePhrases(keyword) {
  const stripped = stripBlankSuppliers(keyword);
  const whole = normalizeMark(stripped);
  const clean = normalizeMark(stripped.replace(APPAREL_RE, ' '));
  const words = clean.split(' ').filter(Boolean);
  const out = new Set();
  if (meaningfulWords(whole).length && whole.split(' ').length <= 6) out.add(whole);
  if (meaningfulWords(clean).length && clean.split(' ').length <= 6) out.add(clean);
  for (let n = Math.min(words.length, 5); n >= 2; n--) {
    for (let i = 0; i + n <= words.length && i < 6; i++) {
      const slice = words.slice(i, i + n);
      if (slice.some((t) => !GENERIC_WORDS.has(t))) out.add(slice.join(' '));
    }
  }
  for (const w of words.filter((x) => x.length >= 5 && !GENERIC_WORDS.has(x)).slice(0, 4)) {
    out.add(w);
  }
  return [...out].filter((s) => s.length >= 3).slice(0, 16);
}

export function discoverSiblingTrademarkDbPaths(root) {
  const candidates = [
    path.resolve(root, '..', 'CAM-Etsy-Spy', 'data', 'trademark.sqlite'),
    path.resolve(root, '..', 'CAM Etsy Spy Product', 'data', 'trademark.sqlite'),
    'D:\\CAM Etsy Spy Product\\data\\trademark.sqlite'
  ];
  const found = [];
  for (const p of candidates) {
    const res = path.resolve(p);
    if (!found.includes(res) && fs.existsSync(res)) found.push(res);
  }
  return found;
}

export function discoverTrademarkDbPath(root) {
  if (process.env.CAM_TM_DB_PATH) return path.resolve(process.env.CAM_TM_DB_PATH);
  return path.join(root, 'data', 'trademark.sqlite');
}

function parseTmhuntRawRow(item) {
  if (Array.isArray(item) && item.length >= 3) {
    const serial = String(item[0] || '').trim();
    const mark = String(item[1] || '').trim().slice(0, 200);
    if (!/^\d{6,11}$/.test(serial) || !mark) return null;
    const st = String(item[2] || '').trim().toUpperCase();
    return {
      serialNumber: serial,
      markText: mark,
      liveStatus: ['LIVE', 'DEAD'].includes(st) ? st : 'UNKNOWN',
      type: String(item[3] || '').trim().slice(0, 35),
      filedOn: String(item[4] || '').trim().slice(0, 35),
      registeredOn: String(item[5] || '').trim().slice(0, 40)
    };
  }
  if (item && typeof item === 'object' && item.serialNumber && item.markText) {
    return {
      serialNumber: String(item.serialNumber).trim(),
      markText: String(item.markText).trim().slice(0, 200),
      liveStatus: String(item.liveStatus || 'UNKNOWN').toUpperCase(),
      type: String(item.type || ''),
      filedOn: String(item.filedOn || ''),
      registeredOn: String(item.registeredOn || '')
    };
  }
  return null;
}

export function createTrademarkScreener(root, explicitPath = '', options = {}) {
  const dbPath = explicitPath ? path.resolve(explicitPath) : discoverTrademarkDbPath(root);
  const fetchImpl = options.fetchImpl || fetch;
  const minIntervalMs = Number(options.minIntervalMs ?? 2500);
  const requestTimeoutMs = Number(options.requestTimeoutMs ?? 9000);
  const remoteEnabled =
    options.remoteEnabled !== undefined
      ? Boolean(options.remoteEnabled)
      : process.env.CAM_ALLOW_INSECURE_TEST_MOCK !== '1' &&
        process.env.CAM_DISABLE_TMHUNT_REMOTE !== '1';

  let db = null;
  let readOnlyMode = false;
  let seededSiblings = false;
  let remoteTail = Promise.resolve();
  let lastRemoteAt = 0;
  let breakerUntil = 0;

  function ensureOpen() {
    if (db) return true;
    if (!dbPath) return false;
    try {
      fs.mkdirSync(path.dirname(dbPath), { recursive: true });
      db = new DatabaseSync(dbPath);
      readOnlyMode = false;
      db.exec(`
        PRAGMA journal_mode = WAL;
        PRAGMA synchronous = NORMAL;
        PRAGMA busy_timeout = 5000;
        CREATE TABLE IF NOT EXISTS tm_marks (
          id INTEGER PRIMARY KEY,
          serial_number TEXT UNIQUE NOT NULL,
          mark_text TEXT NOT NULL,
          mark_norm TEXT NOT NULL,
          registration_number TEXT,
          status_code TEXT,
          live_status TEXT NOT NULL,
          classes TEXT NOT NULL DEFAULT '025',
          goods TEXT NOT NULL DEFAULT '',
          filing_date TEXT
        );
        CREATE INDEX IF NOT EXISTS ix_tm_marks_norm ON tm_marks(mark_norm);
        CREATE TABLE IF NOT EXISTS tmhunt_terms (
          term_norm TEXT NOT NULL,
          mode TEXT NOT NULL,
          rows_json TEXT NOT NULL,
          fetched_at TEXT NOT NULL,
          source_as_of TEXT NOT NULL,
          PRIMARY KEY (term_norm, mode)
        );
      `);
      if (!seededSiblings && !explicitPath) {
        seededSiblings = true;
        seedFromSiblings();
      }
      return true;
    } catch {
      try {
        if (fs.existsSync(dbPath)) {
          db = new DatabaseSync(dbPath, { readOnly: true });
          readOnlyMode = true;
          return true;
        }
      } catch {}
      db = null;
      return false;
    }
  }

  function seedFromSiblings() {
    if (!db || readOnlyMode) return;
    const currentTerms = Number(
      db.prepare('SELECT COUNT(*) AS n FROM tmhunt_terms').get()?.n || 0
    );
    if (currentTerms > 0) return;
    for (const sibPath of discoverSiblingTrademarkDbPaths(root)) {
      if (path.resolve(sibPath) === path.resolve(dbPath)) continue;
      let sib = null;
      try {
        sib = new DatabaseSync(sibPath, { readOnly: true });
        const hasTerms = sib
          .prepare("SELECT 1 FROM sqlite_master WHERE type='table' AND name='tmhunt_terms'")
          .get();
        if (hasTerms) {
          const rows = sib
            .prepare('SELECT term_norm, mode, rows_json, fetched_at, source_as_of FROM tmhunt_terms')
            .all();
          if (rows.length) {
            const ins = db.prepare(
              `INSERT OR IGNORE INTO tmhunt_terms (term_norm, mode, rows_json, fetched_at, source_as_of)
               VALUES (?, ?, ?, ?, ?)`
            );
            db.exec('BEGIN IMMEDIATE');
            try {
              for (const r of rows) {
                ins.run(r.term_norm, r.mode, r.rows_json, r.fetched_at, r.source_as_of);
              }
              db.exec('COMMIT');
            } catch {
              try {
                db.exec('ROLLBACK');
              } catch {}
            }
          }
        }
      } catch {
      } finally {
        try {
          sib?.close();
        } catch {}
      }
    }
  }

  function getCounts() {
    if (!ensureOpen()) return { usptoMarks: 0, cachedTerms: 0 };
    let usptoMarks = 0;
    let cachedTerms = 0;
    try {
      usptoMarks = Number(db.prepare('SELECT COUNT(*) AS n FROM tm_marks').get()?.n || 0);
    } catch {}
    try {
      cachedTerms = Number(db.prepare('SELECT COUNT(*) AS n FROM tmhunt_terms').get()?.n || 0);
    } catch {}
    return { usptoMarks, cachedTerms };
  }

  function importCachedTerms(terms = []) {
    if (!ensureOpen() || readOnlyMode || !Array.isArray(terms) || !terms.length) return 0;
    const ins = db.prepare(
      `INSERT INTO tmhunt_terms (term_norm, mode, rows_json, fetched_at, source_as_of)
       VALUES (?, ?, ?, ?, ?)
       ON CONFLICT(term_norm, mode) DO UPDATE SET
         rows_json = excluded.rows_json,
         fetched_at = excluded.fetched_at,
         source_as_of = excluded.source_as_of`
    );
    let count = 0;
    db.exec('BEGIN IMMEDIATE');
    try {
      for (const t of terms) {
        if (!t?.term_norm || !t?.rows_json) continue;
        ins.run(
          String(t.term_norm),
          String(t.mode || 'exactMatch'),
          typeof t.rows_json === 'string' ? t.rows_json : JSON.stringify(t.rows_json),
          String(t.fetched_at || new Date().toISOString()),
          String(t.source_as_of || TMHUNT_AS_OF)
        );
        count++;
      }
      db.exec('COMMIT');
    } catch (err) {
      try {
        db.exec('ROLLBACK');
      } catch {}
      throw err;
    }
    return count;
  }

  function screenKeyword(keyword) {
    const norm = normalizeMark(stripBlankSuppliers(keyword));
    if (!norm) {
      return { risk: 'not_checked', matches: [], totalMatches: 0, dbPath: dbPath || null };
    }
    if (!ensureOpen()) {
      return { risk: 'not_checked', matches: [], totalMatches: 0, dbPath: dbPath || null };
    }
    const { usptoMarks, cachedTerms } = getCounts();
    if (usptoMarks <= 0 && cachedTerms <= 0) {
      return { risk: 'not_checked', matches: [], totalMatches: 0, dbPath: dbPath || null };
    }

    try {
      const phrases = candidatePhrases(keyword);
      if (!phrases.length) {
        return {
          risk: 'no_match_in_loaded_data',
          matches: [],
          totalMatches: 0,
          dbPath
        };
      }

      const placeholders = phrases.map(() => '?').join(',');
      const bySerial = new Map();

      // 1. Check offline USPTO tm_marks table
      if (usptoMarks > 0) {
        const exactRows = db
          .prepare(
            `SELECT serial_number, mark_text, mark_norm, registration_number, status_code,
                    live_status, classes, goods, filing_date
               FROM tm_marks
              WHERE mark_norm IN (${placeholders})
              LIMIT 40`
          )
          .all(...phrases);

        for (const m of exactRows) {
          if (containsBlankSupplier(m.mark_text)) continue;
          const s = normalizeMark(m.mark_text);
          const exact = norm === s;
          const phraseExact = phrases.includes(s);
          const included = s.length >= 4 && ` ${norm} `.includes(` ${s} `);
          if (!exact && !phraseExact && !included) continue;
          const classes = String(m.classes || '');
          const goods = String(m.goods || '');
          const isLive = String(m.live_status || '').toLowerCase() === 'live';
          const related =
            classes.split(',').includes('025') ||
            /\b(shirts?|t-shirts?|hoodies?|hats?|caps?|headwear|clothing|apparel|sweatshirts?)\b/i.test(
              goods
            );
          const relevance = exact ? 100 : phraseExact ? Math.min(96, 76 + Math.min(15, s.length)) : 72;
          const score = Math.min(100, relevance + (related ? 5 : 0) + (isLive ? 5 : 0));
          const risk =
            isLive && (related || relevance >= 92) && score >= 80
              ? 'potential_conflict'
              : 'review';
          bySerial.set(String(m.serial_number), {
            serialNumber: String(m.serial_number),
            markText: m.mark_text,
            registrationNumber: m.registration_number || null,
            liveStatus: isLive ? 'live' : String(m.live_status || 'unknown').toLowerCase(),
            classes,
            relatedApparel: related,
            similarity: score,
            risk,
            url: `https://tsdr.uspto.gov/#caseNumber=${encodeURIComponent(
              m.serial_number
            )}&caseSearchType=US_APPLICATION&caseType=DEFAULT&searchType=statusSearch`
          });
        }
      }

      // 2. Check cached Class 025 tmhunt_terms table
      let cachedPhraseHits = 0;
      if (cachedTerms > 0) {
        let termRows = [];
        try {
          termRows = db
            .prepare(
              `SELECT term_norm, rows_json, fetched_at
                 FROM tmhunt_terms
                WHERE mode = 'exactMatch' AND term_norm IN (${placeholders})`
            )
            .all(...phrases);
        } catch {}
        cachedPhraseHits = termRows.length;
        for (const tr of termRows) {
          let parsed = [];
          try {
            parsed = JSON.parse(tr.rows_json || '[]');
          } catch {}
          for (const rawItem of parsed) {
            const item = parseTmhuntRawRow(rawItem);
            if (!item || containsBlankSupplier(item.markText)) continue;
            if (bySerial.has(item.serialNumber)) continue;
            const s = normalizeMark(item.markText);
            if (!s || !` ${norm} `.includes(` ${s} `)) continue;
            const exact = norm === s;
            const isLive = item.liveStatus === 'LIVE';
            const relevance = exact ? 100 : Math.min(96, 78 + Math.min(15, s.length));
            const score = Math.min(100, relevance + 5 + (isLive ? 5 : 0));
            const risk = isLive && score >= 80 ? 'potential_conflict' : 'review';
            bySerial.set(item.serialNumber, {
              serialNumber: item.serialNumber,
              markText: item.markText,
              registrationNumber: item.registeredOn || null,
              liveStatus: isLive ? 'live' : item.liveStatus.toLowerCase(),
              classes: '025',
              relatedApparel: true,
              similarity: score,
              risk,
              url: `https://tsdr.uspto.gov/#caseNumber=${encodeURIComponent(
                item.serialNumber
              )}&caseType=SERIAL_NO&searchType=statusSearch`
            });
          }
        }
      }

      const matches = [...bySerial.values()].sort((a, b) => b.similarity - a.similarity);
      if (matches.length > 0) {
        const topRisk = matches.some((m) => m.risk === 'potential_conflict')
          ? 'potential_conflict'
          : 'review';
        return {
          risk: topRisk,
          matches: matches.slice(0, 8),
          totalMatches: matches.length,
          dbPath
        };
      }

      // Only declare no_match_in_loaded_data if offline USPTO marks exist OR all candidate phrases were checked
      const fullyChecked = usptoMarks > 0 || cachedPhraseHits >= phrases.length;
      return {
        risk: fullyChecked ? 'no_match_in_loaded_data' : 'not_checked',
        matches: [],
        totalMatches: 0,
        dbPath
      };
    } catch {
      return { risk: 'not_checked', matches: [], totalMatches: 0, dbPath };
    }
  }

  function fetchRemoteBatch(terms) {
    const job = async () => {
      if (!remoteEnabled || readOnlyMode) return null;
      if (Date.now() < breakerUntil) return null;
      const waitMs = Math.max(0, lastRemoteAt + minIntervalMs - Date.now());
      if (waitMs > 0) await new Promise((r) => setTimeout(r, waitMs));
      lastRemoteAt = Date.now();

      const body = new URLSearchParams({
        query: JSON.stringify(terms.join('\n')),
        searchType: 'exactMatch'
      });
      const ctrl = new AbortController();
      const timer = setTimeout(() => ctrl.abort(), requestTimeoutMs);
      try {
        const res = await fetchImpl(TMHUNT_SEARCH_URL, {
          method: 'POST',
          headers: {
            'Content-Type': 'application/x-www-form-urlencoded; charset=UTF-8',
            'X-Requested-With': 'XMLHttpRequest'
          },
          body: body.toString(),
          signal: ctrl.signal
        });
        if (!res.ok) {
          breakerUntil = Date.now() + ([403, 429].includes(res.status) ? 20 * 60_000 : 2 * 60_000);
          return null;
        }
        const text = await res.text();
        if (text.length > 2_000_000) return null;
        const rawRows = JSON.parse(text);
        if (!Array.isArray(rawRows) || rawRows.length > 5000) return null;
        return rawRows.map(parseTmhuntRawRow).filter(Boolean);
      } catch {
        breakerUntil = Date.now() + 90_000;
        return null;
      } finally {
        clearTimeout(timer);
      }
    };
    const queued = remoteTail.then(job, job);
    remoteTail = queued.catch(() => null);
    return queued;
  }

  async function screenKeywordAsync(keyword) {
    if (!ensureOpen()) return screenKeyword(keyword);
    const precheck = screenKeyword(keyword);
    if (precheck.risk === 'potential_conflict') return precheck;
    if (!remoteEnabled || readOnlyMode || Date.now() < breakerUntil) {
      return precheck;
    }

    const phrases = candidatePhrases(keyword);
    if (!phrases.length) return screenKeyword(keyword);

    const getStmt = db.prepare(
      "SELECT fetched_at FROM tmhunt_terms WHERE term_norm = ? AND mode = 'exactMatch'"
    );
    const missing = phrases.filter((p) => {
      const row = getStmt.get(p);
      if (!row?.fetched_at) return true;
      const age = Date.now() - Date.parse(row.fetched_at);
      return !Number.isFinite(age) || age > TERM_TTL_MS;
    });

    if (missing.length > 0) {
      const batch = missing.slice(0, MAX_UPSTREAM_TERMS);
      const rows = await fetchRemoteBatch(batch);
      if (Array.isArray(rows) && db && !readOnlyMode) {
        const at = new Date().toISOString();
        const putStmt = db.prepare(
          `INSERT INTO tmhunt_terms (term_norm, mode, rows_json, fetched_at, source_as_of)
           VALUES (?, 'exactMatch', ?, ?, ?)
           ON CONFLICT(term_norm, mode) DO UPDATE SET
             rows_json = excluded.rows_json,
             fetched_at = excluded.fetched_at,
             source_as_of = excluded.source_as_of`
        );
        db.exec('BEGIN IMMEDIATE');
        try {
          for (const term of batch) {
            const matched = rows.filter((r) => normalizeMark(r.markText) === term);
            putStmt.run(term, JSON.stringify(matched), at, TMHUNT_AS_OF);
          }
          db.exec('COMMIT');
        } catch {
          try {
            db.exec('ROLLBACK');
          } catch {}
        }
      }
    }

    return screenKeyword(keyword);
  }

  function status() {
    const connected = ensureOpen();
    const { usptoMarks, cachedTerms } = connected
      ? getCounts()
      : { usptoMarks: 0, cachedTerms: 0 };
    const markCount = usptoMarks + cachedTerms;
    return {
      connected,
      dbPath: dbPath || null,
      markCount,
      usptoMarks,
      cachedTerms,
      remoteEnabled,
      coverage: connected && markCount > 0 ? 'partial' : 'unavailable'
    };
  }

  function close() {
    try {
      db?.close();
    } catch {}
    db = null;
  }

  return { screenKeyword, screenKeywordAsync, importCachedTerms, status, close };
}
