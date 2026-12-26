/* Register a console-free per-user Windows Task Scheduler watchdog for CAM Pinterest Spy (127.0.0.1:4337).
 * Uses wscript.exe //B //NoLogo with WindowStyle=0 so no black node.exe console window ever flashes,
 * runs every minute, and self-deduplicates via sentinel port 4338.
 */
import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const dataDir = path.join(root, 'data');
fs.mkdirSync(dataDir, { recursive: true });

const taskName = 'CAM Pinterest Spy Supervisor';
const nodeExe = process.execPath;
const runner = path.join(root, 'scripts', 'server-supervisor.mjs');
const wscriptExe = path.join(process.env.SystemRoot || 'C:\\Windows', 'System32', 'wscript.exe');
const vbsPath = path.join(dataDir, 'cam-pinterest-supervisor.vbs');

const chromeCandidates = [
  path.join(process.env.ProgramFiles || 'C:\\Program Files', 'Google', 'Chrome', 'Application', 'chrome.exe'),
  path.join(process.env['ProgramFiles(x86)'] || 'C:\\Program Files (x86)', 'Google', 'Chrome', 'Application', 'chrome.exe')
];
const chromeExe = chromeCandidates.find((p) => fs.existsSync(p)) || null;

const rawCmd = `"${nodeExe}" "${runner}"`;
const vbsContent = [
  'Option Explicit',
  'Dim shell, rc',
  'Set shell = CreateObject("WScript.Shell")',
  `rc = shell.Run("${rawCmd.replace(/"/g, '""')}", 0, True)`,
  'WScript.Quit rc',
  ''
].join('\r\n');

fs.writeFileSync(vbsPath, Buffer.from('\uFEFF' + vbsContent, 'utf16le'));

const trCommand = fs.existsSync(wscriptExe)
  ? `"${wscriptExe}" //B //NoLogo "${vbsPath}"`
  : rawCmd;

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
  console.log('NODE_EXECUTABLE:', nodeExe);
  console.log('CHROME_EXECUTABLE:', chromeExe || 'MISSING');
  console.log('CONSOLE_FREE_LAUNCHER:', vbsPath);
  console.log(
    'TASK_CREATE:',
    callSchtasks(['/Create', '/SC', 'MINUTE', '/MO', '1', '/TN', taskName, '/TR', trCommand, '/F'])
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
