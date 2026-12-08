// Minimal ReportLab-platypus-style PDF writer for Workers (no font embedding: standard Helvetica, WinAnsi).
// Mirrors services/pdfs.py: A4, 18/18/16/18 mm margins, 6pt frame padding, Title/Heading2/BodyText styles,
// grid tables with repeated header row, proportional images, footer "notice | title" + "Page n" on every page.
import AFM from "../gen/afm.json";

export const mm = 72 / 25.4;
const A4: [number, number] = [595.2755905511812, 841.8897637795277];
export type Style = { font: "Helvetica" | "Helvetica-Bold"; size: number; leading: number; before: number; after: number; center?: boolean; color?: [number, number, number] };
const MAROON: [number, number, number] = [0x3d / 255, 0, 0];
export const H1: Style = { font: "Helvetica-Bold", size: 20, leading: 24, before: 0, after: 6, center: true, color: MAROON };
export const H2: Style = { font: "Helvetica-Bold", size: 14, leading: 18, before: 12, after: 6, color: MAROON };
export const BODY: Style = { font: "Helvetica", size: 10, leading: 14, before: 6, after: 0 };
export const CELL: Style = { font: "Helvetica", size: 9, leading: 11, before: 6, after: 0 };

export type Flow =
  | { t: "p"; text: string; style: Style }
  | { t: "sp"; h: number }
  | { t: "img"; png: Uint8Array; w: number; h: number; proportional?: boolean }
  | { t: "table"; rows: any[][]; widths?: number[] | null; header: boolean }
  | { t: "pb" };
export const P = (text: any, style: Style = BODY): Flow => ({ t: "p", text: String(text ?? ""), style });
export const Spacer = (_w: number, h: number): Flow => ({ t: "sp", h });
export const PageBreak = (): Flow => ({ t: "pb" });
export const Image = (png: Uint8Array, w: number, h: number, proportional = false): Flow => ({ t: "img", png, w, h, proportional });
export const Table = (rows: any[][], widths: number[] | null = null, header = true): Flow => ({ t: "table", rows, widths, header });

// ---- WinAnsi encoding ----
const CP1252_HI: Record<number, number> = { 0x20ac: 0x80, 0x201a: 0x82, 0x192: 0x83, 0x201e: 0x84, 0x2026: 0x85, 0x2020: 0x86, 0x2021: 0x87, 0x2c6: 0x88, 0x2030: 0x89, 0x160: 0x8a, 0x2039: 0x8b, 0x152: 0x8c, 0x17d: 0x8e, 0x2018: 0x91, 0x2019: 0x92, 0x201c: 0x93, 0x201d: 0x94, 0x2022: 0x95, 0x2013: 0x96, 0x2014: 0x97, 0x2dc: 0x98, 0x2122: 0x99, 0x161: 0x9a, 0x203a: 0x9b, 0x153: 0x9c, 0x17e: 0x9e, 0x178: 0x9f };
function winansi(s: string): number[] {
  const out: number[] = [];
  for (const ch of s) {
    const cp = ch.codePointAt(0)!;
    if (cp === 9) out.push(32);
    else if ((cp >= 32 && cp < 127) || (cp >= 0xa0 && cp <= 0xff)) out.push(cp);
    else out.push(CP1252_HI[cp] ?? 63); // '?' like a missing glyph
  }
  return out;
}
const width = (codes: number[], font: string, size: number) => codes.reduce((a, c) => a + (AFM as any)[font][c], 0) * size / 1000;
const pdfStr = (codes: number[]) => "(" + codes.map((c) => (c === 40 || c === 41 || c === 92 ? "\\" + String.fromCharCode(c) : c < 32 || c > 126 ? "\\" + c.toString(8).padStart(3, "0") : String.fromCharCode(c))).join("") + ")";

function wrapLines(text: string, st: Style, maxW: number): number[][] {
  const lines: number[][] = [];
  for (const raw of text.split("\n")) {
    const words = raw.split(/[ \t\r]+/).filter(Boolean).map(winansi);
    let cur: number[] = [];
    for (const w of words) {
      const trial = cur.length ? [...cur, 32, ...w] : w;
      if (cur.length && width(trial, st.font, st.size) > maxW) { lines.push(cur); cur = w; } else cur = trial;
    }
    lines.push(cur);
  }
  return lines;
}

// ---- PNG -> PDF image XObject (IDAT passed through with PNG predictors) ----
function parsePng(png: Uint8Array) {
  const dv = new DataView(png.buffer, png.byteOffset, png.byteLength);
  let off = 8, w = 0, h = 0, depth = 8, ctype = 0, plte: Uint8Array | null = null;
  const idat: Uint8Array[] = [];
  while (off < png.length) {
    const len = dv.getUint32(off), type = String.fromCharCode(...png.subarray(off + 4, off + 8)), data = png.subarray(off + 8, off + 8 + len);
    if (type === "IHDR") { w = dv.getUint32(off + 8); h = dv.getUint32(off + 12); depth = data[8]; ctype = data[9]; if (data[12]) throw new Error("interlaced PNG"); }
    else if (type === "PLTE") plte = data;
    else if (type === "IDAT") idat.push(data);
    off += 12 + len;
  }
  if (ctype === 4 || ctype === 6) throw new Error("PNG with alpha is not supported in PDFs");
  const colors = ctype === 2 ? 3 : 1;
  const all = new Uint8Array(idat.reduce((a, b) => a + b.length, 0));
  let p = 0; for (const b of idat) { all.set(b, p); p += b.length; }
  const cs = ctype === 2 ? "/DeviceRGB" : ctype === 3 ? `[/Indexed /DeviceRGB ${plte!.length / 3 - 1} <${[...plte!].map((x) => x.toString(16).padStart(2, "0")).join("")}>]` : "/DeviceGray";
  return { w, h, dict: `/Type /XObject /Subtype /Image /Width ${w} /Height ${h} /ColorSpace ${cs} /BitsPerComponent ${depth} /Filter /FlateDecode /DecodeParms << /Predictor 15 /Colors ${colors} /BitsPerComponent ${depth} /Columns ${w} >>`, data: all };
}

async function deflate(s: string): Promise<Uint8Array> {
  const b = Uint8Array.from(s, (c) => c.charCodeAt(0));
  return new Uint8Array(await new Response(new Blob([b]).stream().pipeThrough(new CompressionStream("deflate"))).arrayBuffer());
}

const NOTICE = "LOCAL DEMO - FICTIONAL DATA. Not an official IChemC document.";

export async function build(story: Flow[], title: string, footer = NOTICE): Promise<Uint8Array> {
  const PAD = 6, X0 = 18 * mm + PAD, W = A4[0] - 36 * mm - 2 * PAD, TOP = A4[1] - 16 * mm - PAD, BOTTOM = 18 * mm + PAD;
  const pages: string[] = [];
  const images: { dict: string; data: Uint8Array }[] = [];
  const imgCache = new Map<Uint8Array, number>();
  let ops: string[] = [], y = TOP, atTop = true;
  const newPage = () => { pages.push(ops.join("\n")); ops = []; y = TOP; atTop = true; };
  const text = (codes: number[], x: number, yy: number, st: Style) => {
    const [r, g, b] = st.color || [0, 0, 0];
    ops.push(`BT /${st.font === "Helvetica" ? "F1" : "F2"} ${st.size} Tf ${r.toFixed(3)} ${g.toFixed(3)} ${b.toFixed(3)} rg ${x.toFixed(2)} ${yy.toFixed(2)} Td ${pdfStr(codes)} Tj ET`);
  };
  const paraHeight = (f: Flow & { t: "p" }, w: number) => wrapLines(f.text, f.style, w).length * f.style.leading;
  const drawPara = (f: Flow & { t: "p" }, x: number, top: number, w: number) => {
    let yy = top;
    for (const line of wrapLines(f.text, f.style, w)) {
      yy -= f.style.leading;
      const lx = f.style.center ? x + (w - width(line, f.style.font, f.style.size)) / 2 : x;
      if (line.length) text(line, lx, yy + (f.style.leading - f.style.size) / 2 + f.style.size * 0.2, f.style);
    }
  };
  const imageRef = (png: Uint8Array) => {
    if (!imgCache.has(png)) { const im = parsePng(png); images.push(im); imgCache.set(png, images.length - 1); }
    return imgCache.get(png)!;
  };

  for (const f of story) {
    if (f.t === "pb") { if (!atTop || ops.length) newPage(); continue; }
    if (f.t === "sp") { if (y - f.h < BOTTOM) newPage(); else { y -= f.h; } atTop = false; continue; }
    if (f.t === "p") {
      const h = paraHeight(f, W), before = atTop ? 0 : f.style.before;
      if (y - before - h < BOTTOM && !atTop) newPage();
      y -= atTop ? 0 : f.style.before;
      drawPara(f, X0, y, W); y -= h + f.style.after; atTop = false; continue;
    }
    if (f.t === "img") {
      const idx = imageRef(f.png), im = parsePng(f.png);
      let w = f.w, h = f.h;
      if (f.proportional) { const s = Math.min(f.w / im.w, f.h / im.h); w = im.w * s; h = im.h * s; }
      if (y - h < BOTTOM && !atTop) newPage();
      ops.push(`q ${w.toFixed(2)} 0 0 ${h.toFixed(2)} ${(X0 + (W - w) / 2).toFixed(2)} ${(y - h).toFixed(2)} cm /Im${idx} Do Q`);
      y -= h; atTop = false; continue;
    }
    // table
    const ncol = Math.max(...f.rows.map((r) => r.length));
    const widths = f.widths || Array(ncol).fill(W / ncol);
    const tw = widths.reduce((a, b) => a + b, 0), tx = X0 + (W - tw) / 2;
    const cell = (v: any): Flow & { t: "p" } => (v && v.t === "p" ? v : P(v, CELL)) as any;
    const rowH = (r: any[]) => Math.max(...r.map((v, i) => paraHeight(cell(v), widths[i] - 12))) + 6;
    const drawRow = (r: any[], isHeader: boolean) => {
      const h = rowH(r);
      if (isHeader) ops.push(`0.945 0.894 0.894 rg ${tx.toFixed(2)} ${(y - h).toFixed(2)} ${tw.toFixed(2)} ${h.toFixed(2)} re f`);
      let x = tx;
      r.forEach((v, i) => { drawPara(cell(v), x + 6, y - 3, widths[i] - 12); x += widths[i]; });
      ops.push(`0.4 w 0.827 0.827 0.827 RG ${tx.toFixed(2)} ${(y - h).toFixed(2)} ${tw.toFixed(2)} ${h.toFixed(2)} re S`);
      x = tx;
      for (let i = 0; i < widths.length - 1; i++) { x += widths[i]; ops.push(`${x.toFixed(2)} ${y.toFixed(2)} m ${x.toFixed(2)} ${(y - h).toFixed(2)} l S`); }
      y -= h; atTop = false;
    };
    if (!atTop) y -= 0;
    f.rows.forEach((r, i) => {
      if (y - rowH(r) < BOTTOM && !atTop) { newPage(); if (f.header && i > 0) drawRow(f.rows[0], true); }
      drawRow(r, f.header && i === 0);
    });
  }
  newPage();
  if (pages.length > 1 && pages[pages.length - 1] === "") pages.pop();

  // ---- serialise ----
  const objs: (string | Uint8Array)[][] = [];
  const add = (...parts: (string | Uint8Array)[]) => { objs.push(parts); return objs.length; };
  const info = add(`<< /Title ${pdfStr(winansi(title))} /Author (IChemC local demo) /Producer (ichemc-worker) >>`);
  const f1 = add("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>");
  const f2 = add("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>");
  const imgIds = images.map((im) => add(`<< ${im.dict} /Length ${im.data.length} >>\nstream\n`, im.data, "\nendstream"));
  const pagesId = objs.length + 1 + pages.length * 2;
  const pageIds: number[] = [];
  const grey = { font: "Helvetica" as const, size: 8, leading: 10, before: 0, after: 0, color: [0.502, 0.502, 0.502] as [number, number, number] };
  for (let i = 0; i < pages.length; i++) {
    ops = [];
    text(winansi(`${footer}  |  ${title}`), 18 * mm, 10 * mm, grey);
    const right = winansi(`Page ${i + 1}`);
    text(right, A4[0] - 18 * mm - width(right, "Helvetica", 8), 10 * mm, grey);
    const z = await deflate(pages[i] + "\n" + ops.join("\n"));
    const cid = add(`<< /Length ${z.length} /Filter /FlateDecode >>\nstream\n`, z, "\nendstream");
    const xo = imgIds.map((id, k) => `/Im${k} ${id} 0 R`).join(" ");
    pageIds.push(add(`<< /Type /Page /Parent ${pagesId} 0 R /MediaBox [0 0 ${A4[0].toFixed(4)} ${A4[1].toFixed(4)}] /Contents ${cid} 0 R /Resources << /Font << /F1 ${f1} 0 R /F2 ${f2} 0 R >> /XObject << ${xo} >> >> >>`));
  }
  add(`<< /Type /Pages /Kids [${pageIds.map((p) => `${p} 0 R`).join(" ")}] /Count ${pageIds.length} >>`);
  const catalog = add(`<< /Type /Catalog /Pages ${pagesId} 0 R >>`);

  const enc = (s: string) => Uint8Array.from(s, (c) => c.charCodeAt(0) & 255);
  const chunks: Uint8Array[] = [enc("%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")];
  let pos = chunks[0].length;
  const offsets: number[] = [];
  objs.forEach((parts, i) => {
    offsets.push(pos);
    for (const p of [`${i + 1} 0 obj\n`, ...parts, "\nendobj\n"]) { const b = typeof p === "string" ? enc(p) : p; chunks.push(b); pos += b.length; }
  });
  const xref = `xref\n0 ${objs.length + 1}\n0000000000 65535 f \n` + offsets.map((o) => `${String(o).padStart(10, "0")} 00000 n \n`).join("") +
    `trailer\n<< /Size ${objs.length + 1} /Root ${catalog} 0 R /Info ${info} 0 R >>\nstartxref\n${pos}\n%%EOF\n`;
  chunks.push(enc(xref));
  return new Uint8Array(await new Blob(chunks).arrayBuffer());
}
