/* CLI tool to import scout.local.env pairing & historical Pin/Quote JSONs from scan_pinterest. */
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { importLegacyScanPinterest } from '../src/legacy-history-import.mjs';
import { createPinterestSpyDb } from '../src/spy-db.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const customSource = process.argv[2] ? path.resolve(process.argv[2]) : '';

const spyDb = createPinterestSpyDb(ROOT);
try {
  const report = importLegacyScanPinterest({ root: ROOT, spyDb, sourceDir: customSource });
  console.log(JSON.stringify(report, null, 2));
  process.exitCode = report.ok ? 0 : 1;
} finally {
  spyDb.close();
}
