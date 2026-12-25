/* Single-instance Windows supervisor for CAM Pinterest Spy Local Server (port 4337).
 * Holds sentinel port 4338 on 127.0.0.1, restarts server on crashes, never touches Chrome or deletes SQLite.
 */
import { spawn } from 'node:child_process';
import fs from 'node:fs';
import net from 'node:net';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const DATA = path.join(ROOT, 'data');
const LOG_FILE = path.join(DATA, 'logs', 'cam-pinterest-supervisor.log');
const CONTROL_PORT = Number(process.env.CAM_PINTEREST_SUPERVISOR_PORT || 4338);
const HTTP_PORT = Number(process.env.PORT || 4337);

fs.mkdirSync(path.dirname(LOG_FILE), { recursive: true });

function log(label, msg = '') {
  const line = `${new Date().toISOString()} [${label}] ${String(msg)
    .replace(/[\r\n]+/g, ' ')
    .slice(0, 900)}\r\n`;
  try {
    if (fs.existsSync(LOG_FILE) && fs.statSync(LOG_FILE).size > 3 * 1024 * 1024) {
      try {
        fs.rmSync(`${LOG_FILE}.1`, { force: true });
      } catch {}
      try {
        fs.renameSync(LOG_FILE, `${LOG_FILE}.1`);
      } catch {}
    }
    fs.appendFileSync(LOG_FILE, line);
  } catch {}
}

const sentinel = net.createServer();
try {
  await new Promise((resolve, reject) => {
    sentinel.once('error', reject);
    sentinel.listen(CONTROL_PORT, '127.0.0.1', resolve);
  });
} catch (err) {
  if (err?.code === 'EADDRINUSE') {
    console.log('CAM Pinterest Spy supervisor already active on 127.0.0.1:' + CONTROL_PORT);
    process.exit(0);
  }
  throw err;
}

log('supervisor', `Started PID=${process.pid} node=${process.execPath}`);
console.log(`CAM Pinterest Spy Supervisor active -> http://127.0.0.1:${HTTP_PORT}/`);

let child = null;
let closing = false;
let failStreak = 0;

function spawnServer() {
  if (child || closing) return;
  const proc = spawn(process.execPath, [path.join(ROOT, 'src', 'server.mjs')], {
    cwd: ROOT,
    windowsHide: true,
    env: { ...process.env, PORT: String(HTTP_PORT) },
    stdio: ['ignore', 'pipe', 'pipe']
  });
  child = proc;
  log('server_start', `PID=${proc.pid}`);
  proc.stdout?.on('data', (d) => log('stdout', d));
  proc.stderr?.on('data', (d) => log('stderr', d));
  proc.once('exit', (code, sig) => {
    if (child === proc) child = null;
    log('server_exit', `code=${code} signal=${sig}`);
  });
}

async function probeHealth() {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), 5000);
  try {
    const res = await fetch(`http://127.0.0.1:${HTTP_PORT}/api/pinterest-spy/health?probe=1`, {
      signal: ctrl.signal,
      cache: 'no-store'
    });
    if (!res.ok) return false;
    const body = await res.json();
    return body?.ok === true && body?.storage === 'sqlite';
  } catch {
    return false;
  } finally {
    clearTimeout(timer);
  }
}

spawnServer();

const watchTimer = setInterval(async () => {
  if (closing) return;
  if (!child) {
    spawnServer();
    return;
  }
  const ok = await probeHealth();
  if (ok) {
    failStreak = 0;
  } else {
    failStreak++;
    if (failStreak >= 3 && child) {
      log('watchdog', '3 failed health probes; restarting local server');
      failStreak = 0;
      try {
        child.kill();
      } catch {}
    }
  }
}, 10000);

function shutdown() {
  closing = true;
  clearInterval(watchTimer);
  try {
    sentinel.close();
  } catch {}
  if (child) {
    try {
      child.kill();
    } catch {}
  }
  process.exit(0);
}

process.on('SIGINT', shutdown);
process.on('SIGTERM', shutdown);
