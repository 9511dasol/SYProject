/**
 * app/icon.svg 로 app/favicon.ico 를 다시 만든다. 로고를 바꾼 뒤 한 번 실행한다.
 *
 *   node scripts/generate-favicon.mjs
 *
 * 최신 브라우저는 icon.svg 를 쓰지만, `<link>` 를 안 읽고 /favicon.ico 를 바로 찾는
 * 클라이언트(구형 브라우저 · 일부 메신저 · RSS 리더)를 위해 ico 도 둔다.
 * ICO 안에 PNG 를 그대로 담는 형식(Windows Vista 이후 표준)이라 sharp 만 있으면 된다.
 */
import { readFile, writeFile } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';
import sharp from 'sharp';

const SIZES = [16, 32, 48];
const appDir = new URL('../app/', import.meta.url);

const svg = await readFile(new URL('icon.svg', appDir));
const pngs = await Promise.all(
  SIZES.map((px) => sharp(svg, { density: 384 }).resize(px, px).png().toBuffer()),
);

// ICONDIR(6바이트) + ICONDIRENTRY(16바이트 × n) + PNG 본문들
const header = Buffer.alloc(6);
header.writeUInt16LE(0, 0); // reserved
header.writeUInt16LE(1, 2); // type: icon
header.writeUInt16LE(pngs.length, 4);

let offset = 6 + 16 * pngs.length;
const entries = pngs.map((png, i) => {
  const px = SIZES[i];
  const entry = Buffer.alloc(16);
  entry.writeUInt8(px >= 256 ? 0 : px, 0); // width
  entry.writeUInt8(px >= 256 ? 0 : px, 1); // height
  entry.writeUInt8(0, 2); // palette
  entry.writeUInt8(0, 3); // reserved
  entry.writeUInt16LE(1, 4); // color planes
  entry.writeUInt16LE(32, 6); // bits per pixel
  entry.writeUInt32LE(png.length, 8);
  entry.writeUInt32LE(offset, 12);
  offset += png.length;
  return entry;
});

const out = fileURLToPath(new URL('favicon.ico', appDir));
await writeFile(out, Buffer.concat([header, ...entries, ...pngs]));
console.log(`favicon.ico 생성: ${SIZES.join(', ')}px → ${out}`);
