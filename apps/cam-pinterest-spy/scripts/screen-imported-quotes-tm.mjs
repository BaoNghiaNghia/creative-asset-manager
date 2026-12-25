/* Batch USPTO Trademark screener for unchecked quotes in cam-pinterest-spy.sqlite. */
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { createPinterestSpyDb } from '../src/spy-db.mjs';
import { createTrademarkScreener } from '../src/trademark-screen.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const spyDb = createPinterestSpyDb(ROOT);
const tm = createTrademarkScreener(ROOT);

try {
  const st = tm.status();
  console.log('Trademark DB:', JSON.stringify(st));
  if (st.connected && st.markCount > 0) {
    const t0 = Date.now();
    const rows = spyDb.db
      .prepare("SELECT quote_norm, quote FROM quote_keywords WHERE tm_risk = 'not_checked'")
      .all();
    const upd = spyDb.db.prepare('UPDATE quote_keywords SET tm_risk = ? WHERE quote_norm = ?');
    let conflicts = 0;
    let reviews = 0;
    let clean = 0;
    spyDb.db.exec('BEGIN IMMEDIATE');
    try {
      for (const r of rows) {
        const res = tm.screenKeyword(r.quote);
        upd.run(res.risk, r.quote_norm);
        if (res.risk === 'potential_conflict') conflicts++;
        else if (res.risk === 'review') reviews++;
        else clean++;
      }
      spyDb.db.exec('COMMIT');
    } catch (err) {
      try {
        spyDb.db.exec('ROLLBACK');
      } catch {}
      throw err;
    }
    console.log(
      JSON.stringify({
        screened: rows.length,
        conflicts,
        reviews,
        clean,
        elapsedMs: Date.now() - t0
      })
    );
  }
} finally {
  tm.close();
  spyDb.close();
}
