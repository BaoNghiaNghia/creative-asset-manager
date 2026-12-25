/* Register a per-user Windows Task Scheduler watchdog for CAM Pinterest Spy (127.0.0.1:4337).
 * Runs every minute and self-deduplicates via sentinel port 4338, matching CAM Etsy Spy Product.
 */
import { execFileSync } from 'node:child_process';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const taskName = 'CAM Pinterest Spy Supervisor';
const nodeExe = process.execPath;
const runner = path.join(root, 'scripts', 'server-supervisor.mjs');
const command = `"${nodeExe}" "${runner}"`;

function callSchtasks(args) {
  const out = execFileSync('schtasks.exe', args, {
    encoding: 'utf8',
    windowsHide: true,
    timeout: 16000
  });
  return String(out).trim().slice(0, 900);
}

try {
  console.log('SCHEDULED_TASK:', taskName);
  console.log('EXECUTABLE:', nodeExe);
  console.log(
    'TASK_CREATE:',
    callSchtasks(['/Create', '/SC', 'MINUTE', '/MO', '1', '/TN', taskName, '/TR', command, '/F'])
  );
  console.log('TASK_RUN:', callSchtasks(['/Run', '/TN', taskName]));
  console.log('TASK_QUERY:\n' + callSchtasks(['/Query', '/TN', taskName, '/FO', 'LIST']));
  console.log('TASK_INSTALL_OK');
} catch (error) {
  console.error(
    'TASK_INSTALL_FAILED',
    String(error?.stderr || error?.message || error).slice(0, 1000)
  );
  process.exitCode = 1;
}
