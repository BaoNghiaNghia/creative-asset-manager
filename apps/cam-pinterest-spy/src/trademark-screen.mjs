/* Read-only USPTO Trademark SQLite screener for Pinterest Quotes & Keywords.
 * Auto-connects to local data/trademark.sqlite or sibling CAM Etsy Spy Product DB.
 * Partial data never produces a "safe" verdict; returns potential_conflict, review,
 * no_match_in_loaded_data, or not_checked.
 */
import fs from 'node:fs';
import path from 'node:path';
import { DatabaseSync } from 'node:sqlite';

const APPAREL_RE = /\b(?:t-?shirts?|tee|shirts?|sweatshirts?|hoodies?|hats?|caps?|trucker|snapback|embroidered|baseball|unisex|apparel|graphic)\b/gi;
const GENERIC_WORDS = new Set([
  'shirt', 'shirts', 'tshirt', 'tee', 'hoodie', 'hoodies', 'sweatshirt',
  'hat', 'hats', 'cap', 'caps', 'trucker', 'snapback', 'baseball', 'embroidered',
  'graphic', 'design', 'unisex', 'trending', 'gift', 'gifts', 'apparel',
  'for', 'the', 'and', 'with', 'new', 'custom', 'in', 'on', 'of', 'a', 'an', 'to'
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

function meaningfulWords(text) {
  return normalizeMark(text)
    .split(' ')
    .filter((w) => w && !GENERIC_WORDS.has(w));
}

export function candidatePhrases(keyword) {
  const whole = normalizeMark(keyword);
  const clean = normalizeMark(String(keyword || '').replace(APPAREL_RE, ' '));
  const words = clean.split(' ').filter(Boolean);
  const out = new Set();
  if (meaningfulWords(whole).length) out.add(whole);
  if (meaningfulWords(clean).length) out.add(clean);
  for (let n = Math.min(words.length, 5); n >= 2; n--) {
    for (let i = 0; i + n <= words.length && i < 6; i++) {
      const slice = words.slice(i, i + n);
      if (slice.some((t) => !GENERIC_WORDS.has(t))) out.add(slice.join(' '));
    }
  }
  for (const w of words.filter((x) => x.length >= 5 && !GENERIC_WORDS.has(x)).slice(0, 4)) {
    out.add(w);
  }
  return [...out].filter((s) => s.length >= 3).slice(0, 20);
}

export function discoverTrademarkDbPath(root) {
  const candidates = [
    process.env.CAM_TM_DB_PATH,
    path.join(root, 'data', 'trademark.sqlite'),
    path.resolve(root, '..', 'CAM-Etsy-Spy', 'data', 'trademark.sqlite'),
    path.resolve(root, '..', 'CAM Etsy Spy Product', 'data', 'trademark.sqlite'),
    'D:\\CAM Etsy Spy Product\\data\\trademark.sqlite'
  ].filter(Boolean);
  for (const p of candidates) {
    if (fs.existsSync(p)) return path.resolve(p);
  }
  return '';
}

export function createTrademarkScreener(root, explicitPath = '') {
  const dbPath = explicitPath || discoverTrademarkDbPath(root);
  let db = null;
  let markCount = 0;

  function ensureOpen() {
    if (db) return true;
    if (!dbPath || !fs.existsSync(dbPath)) return false;
    try {
      db = new DatabaseSync(dbPath, { readOnly: true });
      const row = db.prepare('SELECT COUNT(*) AS n FROM tm_marks').get();
      markCount = Number(row?.n || 0);
      return true;
    } catch {
      db = null;
      markCount = 0;
      return false;
    }
  }

  function screenKeyword(keyword) {
    const norm = normalizeMark(keyword);
    if (!norm) {
      return { risk: 'not_checked', matches: [], totalMatches: 0, dbPath: dbPath || null };
    }
    if (!ensureOpen() || markCount <= 0) {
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
      const exactRows = db
        .prepare(
          `SELECT serial_number, mark_text, mark_norm, registration_number, status_code,
                  live_status, classes, goods, filing_date
             FROM tm_marks
            WHERE mark_norm IN (${placeholders})
            LIMIT 40`
        )
        .all(...phrases);

      const matches = [];
      for (const m of exactRows) {
        const s = normalizeMark(m.mark_text);
        const exact = norm === s;
        const phraseExact = phrases.includes(s);
        const included = s.length >= 4 && ` ${norm} `.includes(` ${s} `);
        if (!exact && !phraseExact && !included) continue;
        const classes = String(m.classes || '');
        const goods = String(m.goods || '');
        const related =
          classes.split(',').includes('025') ||
          /\b(shirts?|t-shirts?|hoodies?|hats?|caps?|headwear|clothing|apparel|sweatshirts?)\b/i.test(
            goods
          );
        const relevance = exact ? 100 : phraseExact ? Math.min(96, 76 + Math.min(15, s.length)) : 72;
        const score = Math.min(100, relevance + (related ? 5 : 0) + (m.live_status === 'live' ? 5 : 0));
        const risk =
          m.live_status === 'live' && (related || relevance >= 92) && score >= 80
            ? 'potential_conflict'
            : 'review';
        matches.push({
          serialNumber: m.serial_number,
          markText: m.mark_text,
          registrationNumber: m.registration_number,
          liveStatus: m.live_status,
          classes,
          relatedApparel: related,
          similarity: score,
          risk,
          url: `https://tsdr.uspto.gov/#caseNumber=${encodeURIComponent(
            m.serial_number
          )}&caseSearchType=US_APPLICATION&caseType=DEFAULT&searchType=statusSearch`
        });
      }

      matches.sort((a, b) => b.similarity - a.similarity);
      const topRisk = matches.some((m) => m.risk === 'potential_conflict')
        ? 'potential_conflict'
        : matches.length > 0
          ? 'review'
          : 'no_match_in_loaded_data';
      return {
        risk: topRisk,
        matches: matches.slice(0, 8),
        totalMatches: matches.length,
        dbPath
      };
    } catch {
      return { risk: 'not_checked', matches: [], totalMatches: 0, dbPath };
    }
  }

  function status() {
    const connected = ensureOpen();
    return {
      connected,
      dbPath: dbPath || null,
      markCount,
      coverage: connected && markCount > 0 ? 'partial' : 'unavailable'
    };
  }

  function close() {
    try {
      db?.close();
    } catch {}
    db = null;
  }

  return { screenKeyword, status, close };
}
