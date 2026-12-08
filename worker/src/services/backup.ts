// Port of services/backup.py on D1 + R2. A backup is a checksummed ZIP (STORE method) holding manifest.json,
// one JSON file per table (data/<table>.json = {"columns": [...], "rows": [[...]]}; D1 has no SQLite file to copy,
// so table rows replace the Flask "demo.sqlite" member) and the private uploads (uploads/<name>).
// Archives live privately in the FILES bucket under backups/ (never public). SECRET_KEY is never included;
// MFA secrets, reset tokens and auth attempts are redacted exactly like the Python snapshot.
// Restore validates the archive, snapshots first, then replaces every table's rows in ONE atomic D1 batch.
import { APP_VERSION, Ctx, isIntegrityError } from "../core/app";
import { nowIso, sha256Hex, utcnow } from "../core/util";

export const SCHEMA_VERSION = 1;
export const FORMAT = "ichemc-demo-backup";
const STORAGE = "d1-json-tables";
// Worker memory is 128 MB and archives are handled in memory, so limits are lower than the Flask reference (100 MiB / 512 MiB).
export const MAX_FILES = 2000, MAX_TOTAL = 64 * 1024 * 1024, MAX_ONE = 16 * 1024 * 1024;
const NAME_OK = /^uploads\/[A-Za-z0-9][A-Za-z0-9._-]{0,100}$/;
const DATA_OK = /^data\/[a-z_][a-z0-9_]{0,62}\.json$/;
const REQUIRED_TABLES = ["users", "events", "registrations", "submissions", "articles", "audit_events", "files", "schema_version"];
export const BACKUP_PREFIX = "backups/";
const UPLOADS = "uploads/";
const CHUNK_JSON = 900_000; // keep each bound JSON parameter well under D1's 2 MB value limit

export class BackupError extends Error {}

// ---------------- minimal ZIP (STORE writer, STORE/DEFLATE reader) ----------------
const CRC_TABLE = (() => {
  const t = new Uint32Array(256);
  for (let n = 0; n < 256; n++) {
    let c = n;
    for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
    t[n] = c >>> 0;
  }
  return t;
})();
export function crc32(d: Uint8Array): number {
  let c = 0xffffffff;
  for (let i = 0; i < d.length; i++) c = CRC_TABLE[(c ^ d[i]) & 0xff] ^ (c >>> 8);
  return (c ^ 0xffffffff) >>> 0;
}

export function zipStore(entries: [string, Uint8Array][], when = new Date()): Uint8Array {
  const enc = new TextEncoder();
  const time = (when.getUTCHours() << 11) | (when.getUTCMinutes() << 5) | (when.getUTCSeconds() >> 1);
  const date = ((when.getUTCFullYear() - 1980) << 9) | ((when.getUTCMonth() + 1) << 5) | when.getUTCDate();
  const locals: Uint8Array[] = [], central: Uint8Array[] = [];
  let off = 0;
  for (const [name, data] of entries) {
    const nb = enc.encode(name), crc = crc32(data);
    const lh = new Uint8Array(30 + nb.length), v = new DataView(lh.buffer);
    v.setUint32(0, 0x04034b50, true); v.setUint16(4, 20, true); v.setUint16(6, 0x0800, true); v.setUint16(8, 0, true);
    v.setUint16(10, time, true); v.setUint16(12, date, true); v.setUint32(14, crc, true);
    v.setUint32(18, data.length, true); v.setUint32(22, data.length, true); v.setUint16(26, nb.length, true); v.setUint16(28, 0, true);
    lh.set(nb, 30);
    const ch = new Uint8Array(46 + nb.length), w = new DataView(ch.buffer);
    w.setUint32(0, 0x02014b50, true); w.setUint16(4, (3 << 8) | 20, true); w.setUint16(6, 20, true); w.setUint16(8, 0x0800, true);
    w.setUint16(10, 0, true); w.setUint16(12, time, true); w.setUint16(14, date, true); w.setUint32(16, crc, true);
    w.setUint32(20, data.length, true); w.setUint32(24, data.length, true); w.setUint16(28, nb.length, true);
    w.setUint32(38, (0o100644 << 16) >>> 0, true); w.setUint32(42, off, true);
    ch.set(nb, 46);
    locals.push(lh, data); central.push(ch);
    off += lh.length + data.length;
  }
  const cdSize = central.reduce((s, x) => s + x.length, 0);
  const eocd = new Uint8Array(22), e = new DataView(eocd.buffer);
  e.setUint32(0, 0x06054b50, true); e.setUint16(8, entries.length, true); e.setUint16(10, entries.length, true);
  e.setUint32(12, cdSize, true); e.setUint32(16, off, true);
  return concat([...locals, ...central, eocd]);
}

function concat(parts: Uint8Array[]): Uint8Array {
  const out = new Uint8Array(parts.reduce((s, p) => s + p.length, 0));
  let o = 0;
  for (const p of parts) { out.set(p, o); o += p.length; }
  return out;
}

interface ZipEntry { name: string; method: number; csize: number; size: number; attr: number; off: number; flags: number }
function zipEntries(buf: Uint8Array): ZipEntry[] {
  const bad = () => { throw new BackupError("Not a valid ZIP archive."); };
  if (buf.length < 22) bad();
  const v = new DataView(buf.buffer, buf.byteOffset, buf.byteLength);
  let eo = -1;
  for (let i = buf.length - 22; i >= Math.max(0, buf.length - 22 - 65535); i--) if (v.getUint32(i, true) === 0x06054b50) { eo = i; break; }
  if (eo < 0) bad();
  const count = v.getUint16(eo + 10, true), cdOff = v.getUint32(eo + 16, true);
  if (count > MAX_FILES) throw new BackupError("Archive has too many entries.");
  const dec = new TextDecoder();
  const out: ZipEntry[] = [];
  let p = cdOff;
  for (let i = 0; i < count; i++) {
    if (p + 46 > buf.length || v.getUint32(p, true) !== 0x02014b50) bad();
    const nl = v.getUint16(p + 28, true), xl = v.getUint16(p + 30, true), cl = v.getUint16(p + 32, true);
    if (p + 46 + nl > buf.length) bad();
    out.push({ name: dec.decode(buf.subarray(p + 46, p + 46 + nl)), flags: v.getUint16(p + 8, true), method: v.getUint16(p + 10, true),
      csize: v.getUint32(p + 20, true), size: v.getUint32(p + 24, true), attr: v.getUint32(p + 38, true), off: v.getUint32(p + 42, true) });
    p += 46 + nl + xl + cl;
  }
  return out;
}

async function zipRead(buf: Uint8Array, e: ZipEntry): Promise<Uint8Array> {
  const bad = () => { throw new BackupError("Not a valid ZIP archive."); };
  const v = new DataView(buf.buffer, buf.byteOffset, buf.byteLength);
  if (e.flags & 1 || e.off + 30 > buf.length || v.getUint32(e.off, true) !== 0x04034b50) bad();
  const start = e.off + 30 + v.getUint16(e.off + 26, true) + v.getUint16(e.off + 28, true);
  if (start + e.csize > buf.length) bad();
  const raw = buf.subarray(start, start + e.csize);
  if (e.method === 0) return raw;
  if (e.method !== 8) bad();
  const r = new Blob([raw]).stream().pipeThrough(new DecompressionStream("deflate-raw" as any)).getReader();
  const parts: Uint8Array[] = [];
  let n = 0;
  try {
    for (;;) {
      const { done, value } = await r.read();
      if (done) break;
      n += value.length;
      if (n > MAX_ONE) throw new BackupError("Archive expands beyond the size limit.");
      parts.push(value);
    }
  } catch (err) {
    if (err instanceof BackupError) throw err;
    bad();
  }
  return concat(parts);
}

// ---------------- create ----------------
const p2 = (n: number) => String(n).padStart(2, "0");
const json = (o: any) => new TextEncoder().encode(JSON.stringify(o));

/** {table: [columns]} in creation order, excluding SQLite/D1 internal tables. */
async function tableColumns(c: Ctx): Promise<Map<string, string[]>> {
  const rows = await c.q(`SELECT m.name AS t, p.name AS c FROM sqlite_master m JOIN pragma_table_info(m.name) p
    WHERE m.type = 'table' AND m.name NOT LIKE 'sqlite\\_%' ESCAPE '\\' AND m.name NOT LIKE '\\_cf\\_%' ESCAPE '\\' AND m.name <> 'd1_migrations'
    ORDER BY m.rowid, p.cid`);
  const out = new Map<string, string[]>();
  for (const r of rows) (out.get(r.t) || out.set(r.t, []).get(r.t)!).push(r.c);
  return out;
}

async function listKeys(c: Ctx, prefix: string): Promise<{ key: string; size: number }[]> {
  const out: { key: string; size: number }[] = [];
  let cursor: string | undefined;
  do {
    const l = await c.env.FILES.list({ prefix, cursor });
    for (const o of l.objects) out.push({ key: o.key, size: o.size });
    cursor = l.truncated ? l.cursor : undefined;
  } while (cursor);
  return out;
}

/** Returns [filename, sha256 of zip]. Secret key, logs, MFA secrets and reset tokens are never included. */
export async function createBackup(c: Ctx, label = "manual"): Promise<[string, string]> {
  const t = utcnow();
  const stamp = `${t.getUTCFullYear()}${p2(t.getUTCMonth() + 1)}${p2(t.getUTCDate())}-${p2(t.getUTCHours())}${p2(t.getUTCMinutes())}${p2(t.getUTCSeconds())}`;
  let name = `ichemc-${label}-${stamp}.zip`, n = 1;
  while (await c.env.FILES.head(BACKUP_PREFIX + name)) { n++; name = `ichemc-${label}-${stamp}-${n}.zip`; }

  const tables = await tableColumns(c);
  const names = [...tables.keys()];
  const res = await c.batch(names.map((tb) => [`SELECT * FROM "${tb}"`, []] as [string, any[]]));
  const files: [string, Uint8Array][] = [];
  names.forEach((tb, i) => {
    const cols = tables.get(tb)!;
    let rows = (res[i].results as any[]).map((r) => cols.map((col) => r[col] ?? null));
    if (tb === "users") {
      const s = cols.indexOf("mfa_secret"), e = cols.indexOf("mfa_enabled");
      rows = rows.map((r) => { r[s] = null; r[e] = 0; return r; });
    }
    if (tb === "password_resets" || tb === "auth_attempts") rows = [];
    files.push([`data/${tb}.json`, json({ columns: cols, rows })]);
  });
  let total = files.reduce((a, [, v]) => a + v.length, 0);
  for (const o of await listKeys(c, UPLOADS)) {
    if (!NAME_OK.test(o.key)) continue;
    total += o.size;
    if (total > MAX_TOTAL) throw new BackupError("Backup would exceed the 64 MiB in-memory limit of the hosted demo.");
    const obj = await c.env.FILES.get(o.key);
    if (obj) files.push([o.key, new Uint8Array(await obj.arrayBuffer())]);
  }
  const listed: Record<string, { sha256: string; size: number }> = {};
  for (const [k, v] of files) listed[k] = { sha256: await sha256Hex(v), size: v.length };
  const manifest = { format: FORMAT, schema_version: SCHEMA_VERSION, app_version: APP_VERSION, created_at: nowIso(), storage: STORAGE, files: listed };
  const zip = zipStore([["manifest.json", new TextEncoder().encode(JSON.stringify(manifest, null, 1))], ...files]);
  const checksum = await sha256Hex(zip);
  await c.env.FILES.put(BACKUP_PREFIX + name, zip, { httpMetadata: { contentType: "application/zip" } });
  return [name, checksum];
}

/** Backup archive names (sorted), private bucket listing. */
export async function listBackups(c: Ctx): Promise<string[]> {
  return (await listKeys(c, BACKUP_PREFIX)).map((o) => o.key.slice(BACKUP_PREFIX.length)).filter((k) => k.endsWith(".zip") && !k.includes("/")).sort();
}
export async function getBackup(c: Ctx, name: string): Promise<R2ObjectBody | null> {
  return c.env.FILES.get(BACKUP_PREFIX + name);
}

// ---------------- validate ----------------
interface Staged { tables: Map<string, { columns: string[]; rows: any[][] }>; uploads: Map<string, Uint8Array> }
const pyRepr = (s: string) => "'" + s.replace(/\\/g, "\\\\").replace(/'/g, "\\'") + "'";

async function stage(c: Ctx, buf: Uint8Array): Promise<Staged> {
  const infos = zipEntries(buf);
  const names = new Set<string>();
  for (const i of infos) {
    const n = i.name;
    if (n !== "manifest.json" && !DATA_OK.test(n) && !NAME_OK.test(n)) throw new BackupError(`Unexpected path in archive: ${pyRepr([...n].slice(0, 60).join(""))}`);
    if (((i.attr >>> 16) & 0o170000) === 0o120000 || names.has(n)) throw new BackupError("Symlinks and duplicate entries are not allowed.");
    if (i.size > MAX_ONE) throw new BackupError("An archive member is too large.");
    names.add(n);
  }
  if (infos.reduce((s, i) => s + i.size, 0) > MAX_TOTAL) throw new BackupError("Archive expands beyond the size limit.");
  if (!names.has("manifest.json") || ![...names].some((n) => DATA_OK.test(n))) throw new BackupError("Archive is missing manifest.json or table data.");
  let man: any;
  try { man = JSON.parse(new TextDecoder().decode(await zipRead(buf, infos.find((i) => i.name === "manifest.json")!))); }
  catch (e) { if (e instanceof BackupError) throw e; throw new BackupError("manifest.json is corrupt."); }
  if (!man || man.format !== FORMAT || man.schema_version !== SCHEMA_VERSION || man.storage !== STORAGE) throw new BackupError("Unsupported backup format or schema version.");
  const listed = man.files && typeof man.files === "object" ? man.files : {};
  const want = new Set([...names].filter((n) => n !== "manifest.json"));
  if (Object.keys(listed).length !== want.size || !Object.keys(listed).every((k) => want.has(k))) throw new BackupError("Manifest does not match the archive contents.");

  const out: Staged = { tables: new Map(), uploads: new Map() };
  let total = 0;
  const corrupt = () => { throw new BackupError("The database inside the archive is corrupt."); };
  for (const n of Object.keys(listed)) {
    const data = await zipRead(buf, infos.find((i) => i.name === n)!);
    total += data.length;
    if (data.length > MAX_ONE || total > MAX_TOTAL) throw new BackupError("Archive expands beyond the size limit.");
    if ((await sha256Hex(data)) !== listed[n]?.sha256) throw new BackupError(`Checksum mismatch for ${n}.`);
    if (NAME_OK.test(n)) { out.uploads.set(n.slice(UPLOADS.length), data); continue; }
    let t: any;
    try { t = JSON.parse(new TextDecoder().decode(data)); } catch { corrupt(); }
    if (!t || !Array.isArray(t.columns) || !Array.isArray(t.rows) || !t.rows.every((r: any) => Array.isArray(r) && r.length === t.columns.length)) corrupt();
    out.tables.set(n.slice(5, -5), t);
  }
  // Stand-in for PRAGMA integrity_check / table list / schema version on the staged SQLite file.
  const current = await tableColumns(c);
  const failed = () => { throw new BackupError("The database inside the archive failed integrity checks."); };
  if (current.size !== out.tables.size || !REQUIRED_TABLES.every((t) => out.tables.has(t))) failed();
  for (const [t, d] of out.tables) {
    const cols = current.get(t);
    if (!cols || !d.columns.every((x) => typeof x === "string" && cols.includes(x)) || new Set(d.columns).size !== d.columns.length) failed();
  }
  const sv = out.tables.get("schema_version")!, vi = sv.columns.indexOf("version");
  const ver = vi < 0 || !sv.rows.length ? null : Math.max(...sv.rows.map((r) => Number(r[vi])));
  if (ver !== SCHEMA_VERSION) failed();
  return out;
}

// ---------------- restore ----------------
async function setMaintenance(c: Ctx, on: boolean) {
  if (on) await c.ex("INSERT INTO settings (key, value) VALUES ('maintenance', '1') ON CONFLICT(key) DO UPDATE SET value = excluded.value");
  else await c.ex("DELETE FROM settings WHERE key = 'maintenance'");
}

/**
 * Validate, snapshot, swap atomically, clear secrets. Returns the snapshot name. Raises BackupError if the archive is refused
 * (nothing changed). With `audit`, the backup.restore row is appended inside the same batch when the actor still exists.
 */
export async function restore(c: Ctx, buf: Uint8Array, opts: { label?: string; audit?: { actor: any; entityId: string } } = {}): Promise<string> {
  const st = await stage(c, buf);
  const [snap] = await createBackup(c, opts.label || "pre-restore");
  await setMaintenance(c, true);
  try {
    const existing = new Set((await listKeys(c, UPLOADS)).map((o) => o.key.slice(UPLOADS.length)));
    const added: string[] = [];
    for (const [n, data] of st.uploads) {
      if (!existing.has(n)) added.push(n);
      await c.env.FILES.put(UPLOADS + n, data);
    }
    const triggers = await c.q("SELECT name, sql FROM sqlite_master WHERE type = 'trigger' AND sql IS NOT NULL ORDER BY rowid");
    const names = [...st.tables.keys()];
    const stmts: [string, any[]][] = [["PRAGMA defer_foreign_keys = ON", []]];
    // audit_events is append-only via triggers: drop and recreate them inside the same atomic batch
    for (const t of triggers) stmts.push([`DROP TRIGGER IF EXISTS "${t.name}"`, []]);
    for (const t of [...names].reverse()) stmts.push([`DELETE FROM "${t}"`, []]);
    for (const t of names) {
      const { columns, rows } = st.tables.get(t)!;
      if (!rows.length || !columns.length) continue;
      const sql = `INSERT INTO "${t}" (${columns.map((x) => `"${x}"`).join(", ")}) SELECT ${columns.map((_, i) => `json_extract(value, '$[${i}]')`).join(", ")} FROM json_each(?)`;
      let chunk: any[][] = [], size = 2;
      for (const r of rows) {
        const len = JSON.stringify(r).length + 1;
        if (chunk.length && size + len > CHUNK_JSON) { stmts.push([sql, [JSON.stringify(chunk)]]); chunk = []; size = 2; }
        chunk.push(r); size += len;
      }
      if (chunk.length) stmts.push([sql, [JSON.stringify(chunk)]]);
    }
    for (const t of triggers) stmts.push([t.sql, []]);
    stmts.push(["DELETE FROM password_resets", []]); // revoke reset links
    stmts.push(["UPDATE users SET mfa_secret = NULL, mfa_enabled = 0", []]); // force MFA re-enrolment
    stmts.push(["INSERT INTO settings (key, value) VALUES ('maintenance', '1') ON CONFLICT(key) DO UPDATE SET value = excluded.value", []]);
    if (opts.audit) {
      stmts.push([`INSERT INTO audit_events (actor_id, action, entity_type, entity_id, result, summary, created_at)
        SELECT ?, 'backup.restore', 'backup', ?, 'ok', ?, ? WHERE EXISTS (SELECT 1 FROM users WHERE id = ?)`,
        [opts.audit.actor, opts.audit.entityId, `pre-restore snapshot ${snap}`.slice(0, 300), nowIso(), opts.audit.actor]]);
    }
    try {
      await c.batch(stmts);
    } catch (e) {
      if (added.length) await c.env.FILES.delete(added.map((n) => UPLOADS + n));
      if (isIntegrityError(e)) throw new BackupError("The database inside the archive failed integrity checks.");
      throw e;
    }
    const stale = [...existing].filter((n) => !st.uploads.has(n)).map((n) => UPLOADS + n);
    for (let i = 0; i < stale.length; i += 1000) await c.env.FILES.delete(stale.slice(i, i + 1000));
    return snap;
  } finally {
    await setMaintenance(c, false);
  }
}
