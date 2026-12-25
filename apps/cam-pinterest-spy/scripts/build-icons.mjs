/* Dependency-free 8-bit RGBA PNG icon generator for CAM Pinterest Spy MV3 Extension. */
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import zlib from 'node:zlib';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const ICON_DIR = path.join(ROOT, 'extension', 'icons');

const CRC_TABLE = new Uint32Array(256);
for (let n = 0; n < 256; n++) {
  let c = n;
  for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
  CRC_TABLE[n] = c >>> 0;
}

function crc32(buf) {
  let c = 0xffffffff;
  for (let i = 0; i < buf.length; i++) c = CRC_TABLE[(c ^ buf[i]) & 0xff] ^ (c >>> 8);
  return (c ^ 0xffffffff) >>> 0;
}

function pngChunk(type, data) {
  const len = Buffer.alloc(4);
  len.writeUInt32BE(data.length, 0);
  const typeBuf = Buffer.from(type, 'ascii');
  const crcBuf = Buffer.alloc(4);
  crcBuf.writeUInt32BE(crc32(Buffer.concat([typeBuf, data])), 0);
  return Buffer.concat([len, typeBuf, data, crcBuf]);
}

function encodeRgbaPng(size, drawPixel) {
  const stride = size * 4 + 1;
  const raw = Buffer.alloc(stride * size);
  for (let y = 0; y < size; y++) {
    const rowStart = y * stride;
    raw[rowStart] = 0; // Filter type 0
    for (let x = 0; x < size; x++) {
      const [r, g, b, a] = drawPixel(x, y, size);
      const o = rowStart + 1 + x * 4;
      raw[o] = r;
      raw[o + 1] = g;
      raw[o + 2] = b;
      raw[o + 3] = a;
    }
  }
  const ihdr = Buffer.alloc(13);
  ihdr.writeUInt32BE(size, 0);
  ihdr.writeUInt32BE(size, 4);
  ihdr[8] = 8; // 8-bit
  ihdr[9] = 6; // RGBA
  const sig = Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]);
  return Buffer.concat([
    sig,
    pngChunk('IHDR', ihdr),
    pngChunk('IDAT', zlib.deflateSync(raw, { level: 9 })),
    pngChunk('IEND', Buffer.alloc(0))
  ]);
}

function drawPinSpyIcon(x, y, size) {
  const nx = (x + 0.5) / size;
  const ny = (y + 0.5) / size;

  // Rounded square mask
  const margin = 0.06;
  const radius = 0.22;
  const cx = Math.max(margin + radius, Math.min(1 - margin - radius, nx));
  const cy = Math.max(margin + radius, Math.min(1 - margin - radius, ny));
  const cornerDist = Math.hypot(nx - cx, ny - cy);
  if (
    nx < margin ||
    nx > 1 - margin ||
    ny < margin ||
    ny > 1 - margin ||
    cornerDist > radius
  ) {
    return [0, 0, 0, 0];
  }

  // Rich crimson-plum gradient background
  let r = Math.round(52 + 135 * (1 - ny) + 35 * nx);
  let g = Math.round(14 + 28 * (1 - ny));
  let b = Math.round(38 + 68 * ny);

  // Inner radar / pin ring
  const dx = nx - 0.48;
  const dy = ny - 0.45;
  const d = Math.hypot(dx, dy);

  // White bold Pin circle + needle stem
  const ring = d >= 0.14 && d <= 0.25;
  const stem = Math.abs(nx - 0.44 - (ny - 0.55) * 0.22) <= 0.048 && ny >= 0.46 && ny <= 0.80;
  if (ring || stem) {
    return [255, 245, 249, 255];
  }

  // Emerald spy radar badge in bottom-right
  const bdx = nx - 0.74;
  const bdy = ny - 0.74;
  const bd = Math.hypot(bdx, bdy);
  if (bd <= 0.14) {
    return [62, 232, 165, 255];
  }

  return [Math.min(255, r), Math.min(255, g), Math.min(255, b), 255];
}

export function buildIcons() {
  fs.mkdirSync(ICON_DIR, { recursive: true });
  for (const size of [16, 32, 48, 128]) {
    const png = encodeRgbaPng(size, drawPinSpyIcon);
    fs.writeFileSync(path.join(ICON_DIR, `icon${size}.png`), png);
  }
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128">
  <rect x="8" y="8" width="112" height="112" rx="26" fill="#7c1942"/>
  <circle cx="61" cy="57" r="24" fill="none" stroke="#fff5f9" stroke-width="13"/>
  <path d="M55 62 L49 101" stroke="#fff5f9" stroke-width="12" stroke-linecap="round"/>
  <circle cx="95" cy="95" r="17" fill="#3ee8a5"/>
</svg>`;
  fs.writeFileSync(path.join(ICON_DIR, 'icon.svg'), svg, 'utf8');
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  buildIcons();
  console.log('Generated CAM Pinterest Spy icons (16, 32, 48, 128 px + SVG).');
}
