// Port of services/files.py: validated uploads in a private R2 bucket under opaque names, permission-checked reads.
import { abort, Ctx, sendFile } from "../core/app";
import { nowIso, sha256Hex, uuidHex } from "../core/util";

export const MAX_BYTES = 10 * 1024 * 1024;
export const MIME: Record<string, string> = { pdf: "application/pdf", png: "image/png", jpg: "image/jpeg", jpeg: "image/jpeg" };
const ACTIVE_PDF_MARKERS = ["/JavaScript", "/JS ", "/JS(", "/Launch", "/EmbeddedFile"];
const PREFIX = "uploads/";

export class UploadError extends Error {}

const WIN_DEVICES = new Set(["CON", "PRN", "AUX", "NUL", ...[1, 2, 3, 4, 5, 6, 7, 8, 9].flatMap((i) => [`COM${i}`, `LPT${i}`])]);
/** werkzeug.utils.secure_filename */
export function secureFilename(name: string): string {
  let s = (name || "").normalize("NFKD").replace(/[^\x00-\x7f]/g, "");
  s = s.replace(/[/\\]/g, " ");
  s = s.trim().split(/\s+/).join("_").replace(/[^A-Za-z0-9_.-]/g, "").replace(/^[._]+|[._]+$/g, "");
  if (s && WIN_DEVICES.has(s.split(".")[0].toUpperCase())) s = "_" + s;
  return s;
}

const latin1 = (b: Uint8Array) => { let s = ""; for (let i = 0; i < b.length; i += 65536) s += String.fromCharCode(...b.subarray(i, i + 65536)); return s; };

/** Structural image check standing in for PIL Image.verify(). */
function imageOk(d: Uint8Array, ext: string): boolean {
  try {
    if (ext === "png") {
      const dv = new DataView(d.buffer, d.byteOffset, d.byteLength);
      let off = 8, sawIhdr = false;
      while (off + 12 <= d.length) {
        const len = dv.getUint32(off), type = String.fromCharCode(...d.subarray(off + 4, off + 8));
        if (off + 12 + len > d.length) return false;
        if (off === 8 && (type !== "IHDR" || len !== 13)) return false;
        if (type === "IHDR") { sawIhdr = dv.getUint32(off + 8) > 0 && dv.getUint32(off + 12) > 0; }
        if (type === "IEND") return sawIhdr;
        off += 12 + len;
      }
      return false;
    }
    // JPEG: walk markers up to start-of-scan, require a frame header
    let i = 2, sof = false;
    while (i + 4 <= d.length) {
      if (d[i] !== 0xff) return false;
      const m = d[i + 1];
      if (m === 0xd8 || (m >= 0xd0 && m <= 0xd7) || m === 0x01 || m === 0xff) { i += m === 0xff ? 1 : 2; continue; }
      const len = (d[i + 2] << 8) | d[i + 3];
      if (len < 2) return false;
      if (m >= 0xc0 && m <= 0xcf && m !== 0xc4 && m !== 0xc8 && m !== 0xcc) sof = ((d[i + 5] << 8) | d[i + 6]) > 0 && ((d[i + 7] << 8) | d[i + 8]) > 0;
      if (m === 0xda) return sof;
      i += 2 + len;
    }
    return false;
  } catch { return false; }
}

function validate(data: Uint8Array, ext: string) {
  if (!data.length) throw new UploadError("The file is empty.");
  if (data.length > MAX_BYTES) throw new UploadError("The file is larger than 10 MiB.");
  if (ext === "pdf") {
    if (latin1(data.subarray(0, 5)) !== "%PDF-" || !latin1(data.subarray(Math.max(0, data.length - 2048))).includes("%%EOF"))
      throw new UploadError("The file is not a valid PDF.");
    const all = latin1(data);
    if (ACTIVE_PDF_MARKERS.some((m) => all.includes(m))) throw new UploadError("PDFs with scripts or embedded files are not accepted.");
  } else {
    const sig = ext === "png" ? [0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a] : [0xff, 0xd8, 0xff];
    if (!sig.every((b, i) => data[i] === b)) throw new UploadError("The file content does not match its extension.");
    if (!imageOk(data, ext)) throw new UploadError("The image could not be decoded.");
  }
}

export async function saveBytes(c: Ctx, data: Uint8Array, originalName: string, purpose: string, ownerId: any, kinds = ["pdf"]): Promise<number> {
  const name = secureFilename(originalName || "") || "upload";
  const ext = name.includes(".") ? name.split(".").pop()!.toLowerCase() : "";
  if (!kinds.includes(ext)) throw new UploadError("Allowed file types: " + kinds.map((k) => k.toUpperCase()).join(", ") + ".");
  validate(data, ext);
  const storage = `${uuidHex()}.${ext}`;
  await c.env.FILES.put(PREFIX + storage, data, { httpMetadata: { contentType: MIME[ext] }, onlyIf: { etagDoesNotMatch: "*" } });
  const r = await c.ex("INSERT INTO files (storage_name, original_name, mime, byte_size, sha256, owner_id, purpose, created_at) VALUES (?,?,?,?,?,?,?,?)",
    [storage, name.slice(0, 120), MIME[ext], data.length, await sha256Hex(data), ownerId, purpose, nowIso()]);
  return r.lastrowid;
}

/** request.files entry -> saved file id. Mirrors save_upload (reads at most MAX_BYTES + 1). */
export async function saveUpload(c: Ctx, fs: File, purpose: string, ownerId: any, kinds = ["pdf"]) {
  if (fs.size > MAX_BYTES) throw new UploadError("The file is larger than 10 MiB.");
  return saveBytes(c, new Uint8Array(await fs.arrayBuffer()), fs.name, purpose, ownerId, kinds);
}

/** Remove an uploaded object (compensation when a later step of the same request fails). */
export async function deleteStored(c: Ctx, fileId: number) {
  const f = await c.q1("SELECT storage_name FROM files WHERE id = ?", [fileId]);
  if (f) { await c.env.FILES.delete(PREFIX + f.storage_name); await c.ex("DELETE FROM files WHERE id = ?", [fileId]); }
}

export async function readBytes(c: Ctx, row: any): Promise<Uint8Array> {
  if (!/^[0-9a-f]{32}\.(pdf|png|jpg|jpeg)$/.test(row.storage_name)) abort(404);
  const o = await c.env.FILES.get(PREFIX + row.storage_name);
  if (!o) abort(404);
  return new Uint8Array(await o!.arrayBuffer());
}

export async function sendFileRow(c: Ctx, f: any) {
  if (!/^[0-9a-f]{32}\.(pdf|png|jpg|jpeg)$/.test(f.storage_name)) abort(404);
  const o = await c.env.FILES.get(PREFIX + f.storage_name);
  if (!o) abort(404);
  return sendFile(o!.body, { mimetype: f.mime, downloadName: f.original_name, asAttachment: false });
}

export async function countStored(c: Ctx): Promise<{ n: number; bytes: number; names: Set<string> }> {
  let n = 0, bytes = 0, cursor: string | undefined;
  const names = new Set<string>();
  do {
    const l = await c.env.FILES.list({ prefix: PREFIX, cursor });
    for (const o of l.objects) { n++; bytes += o.size; names.add(o.key.slice(PREFIX.length)); }
    cursor = l.truncated ? l.cursor : undefined;
  } while (cursor);
  return { n, bytes, names };
}

/** Object-level permission for a files row (same rules as files.can_read). */
export async function canRead(c: Ctx, f: any): Promise<boolean> {
  const fid = f.id, user = c.user, roles = c.roles;
  if (await c.q1(`SELECT 1 FROM articles a LEFT JOIN issues i ON i.id = a.issue_id LEFT JOIN journals j ON j.id = i.journal_id
           WHERE a.approved_file_id = ? AND a.state = 'published' AND (a.event_id IS NOT NULL OR (i.state = 'published' AND j.published = 1))`, [fid])) return true;
  if (await c.q1("SELECT 1 FROM guidelines WHERE file_id = ? AND published = 1", [fid])) return true;
  if (!user) return false;
  if (f.owner_id === user.id || roles.has("editor") || roles.has("admin")) return true;
  const sub = await c.q1(`SELECT s.id, s.owner_id, mv.id AS vid FROM manuscript_versions mv JOIN submissions s ON s.id = mv.submission_id WHERE mv.file_id = ?
              UNION SELECT s.id, s.owner_id, sf.version_id FROM supporting_files sf JOIN submissions s ON s.id = sf.submission_id WHERE sf.file_id = ?`, [fid, fid]);
  if (!sub) return false;
  if (sub.owner_id === user.id) return true;
  return !!(await c.q1("SELECT 1 FROM review_assignments WHERE version_id = ? AND reviewer_id = ? AND state = 'accepted'", [sub.vid, user.id]));
}
