// services/qr.py equivalent: qrcode.make(data, box_size=8, border=4) -> 1-bit PNG (error correction M, auto version).
import qrcode from "qrcode-generator";

let CRC: Uint32Array | null = null;
function crc32(b: Uint8Array) {
  if (!CRC) { CRC = new Uint32Array(256); for (let n = 0; n < 256; n++) { let c = n; for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1; CRC[n] = c >>> 0; } }
  let c = ~0;
  for (let i = 0; i < b.length; i++) c = CRC[(c ^ b[i]) & 255] ^ (c >>> 8);
  return ~c >>> 0;
}
function chunk(type: string, data: Uint8Array) {
  const out = new Uint8Array(12 + data.length), dv = new DataView(out.buffer);
  dv.setUint32(0, data.length);
  for (let i = 0; i < 4; i++) out[4 + i] = type.charCodeAt(i);
  out.set(data, 8);
  dv.setUint32(8 + data.length, crc32(out.subarray(4, 8 + data.length)));
  return out;
}

export async function qrPng(data: string, box = 8, border = 4): Promise<Uint8Array> {
  const q = qrcode(0, "M");
  q.addData(data, "Byte");
  q.make();
  const n = q.getModuleCount(), size = (n + 2 * border) * box, rowBytes = Math.ceil(size / 8);
  const raw = new Uint8Array((rowBytes + 1) * size).fill(0xff);
  for (let y = 0; y < size; y++) {
    const base = y * (rowBytes + 1);
    raw[base] = 0; // filter: none
    const my = Math.floor(y / box) - border;
    if (my < 0 || my >= n) continue;
    for (let mx = 0; mx < n; mx++) {
      if (!q.isDark(my, mx)) continue;
      for (let x = (mx + border) * box, e = x + box; x < e; x++) raw[base + 1 + (x >> 3)] &= ~(0x80 >> (x & 7));
    }
  }
  const ihdr = new Uint8Array(13), dv = new DataView(ihdr.buffer);
  dv.setUint32(0, size); dv.setUint32(4, size); ihdr[8] = 1; ihdr[9] = 0; // 1-bit greyscale
  const z = new Uint8Array(await new Response(new Blob([raw]).stream().pipeThrough(new CompressionStream("deflate"))).arrayBuffer());
  const parts = [new Uint8Array([137, 80, 78, 71, 13, 10, 26, 10]), chunk("IHDR", ihdr), chunk("IDAT", z), chunk("IEND", new Uint8Array())];
  return new Uint8Array(await new Blob(parts).arrayBuffer());
}
