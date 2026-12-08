// Hosted one-click demo personas. Each persona session gets its own short-lived SQLite Durable Object seeded from
// seed/seed.sql plus its own R2 prefix, swapped in as c.env.DB / c.env.FILES. The shared D1 database (real accounts,
// hosted settings) and other visitors' sandboxes are never reachable from a persona session.
import { DurableObject } from "cloudflare:workers";
import SCHEMA from "../../migrations/0001_schema.sql";
import SEED from "../../seed/seed.sql";
import type { Ctx, Env } from "../core/app";
import { addMinutes, iso, sha256Hex, tokenHex, utcnow } from "../core/util";

export const SANDBOX_TTL_S = 2 * 3600;
const SEED_PREFIX = "demo-seed/"; // read-only copies of seed/files, uploaded out of band
const MAX_NEW_PER_10MIN = 10;
const PERSONA_SQL = `SELECT u.id, u.display_name, u.persona_label, GROUP_CONCAT(r.role) AS roles FROM users u
  LEFT JOIN user_roles r ON r.user_id = u.id WHERE u.is_seeded_persona = 1 AND u.active = 1 GROUP BY u.id ORDER BY u.id`;

// DO SQL rejects statement text over 100 kB: run the seed in chunks cut where an INSERT starts at a line start
// (seed_export.py writes one INSERT per line start; no string value contains such a line).
const SEED_CHUNKS = SEED.split(/\n(?=INSERT INTO ")/).reduce((acc: string[], st: string) => {
  if (acc.length && acc[acc.length - 1].length + st.length < 60_000) acc[acc.length - 1] += "\n" + st; else acc.push(st);
  return acc;
}, []);

type Stmt = [string, any[]];
export class DemoSandbox extends DurableObject<Env> {
  private async init() { // sync check + seed, so concurrent calls cannot double-seed
    if (this.ctx.storage.sql.exec("SELECT 1 FROM sqlite_master WHERE name = 'users'").toArray().length) return;
    const sql = this.ctx.storage.sql;
    this.ctx.storage.transactionSync(() => { sql.exec(SCHEMA); for (const chunk of SEED_CHUNKS) sql.exec(chunk); });
    await this.ctx.storage.setAlarm(Date.now() + SANDBOX_TTL_S * 1000);
  }
  // Same result shape as D1 (results/meta, or raw rows). A call is one transaction, like a D1 batch.
  async run(stmts: Stmt[], raw = false) {
    await this.init();
    const sql = this.ctx.storage.sql;
    return this.ctx.storage.transactionSync(() => stmts.map(([s, a]) => {
      const cur = sql.exec(s, ...a);
      const rows = raw ? cur.raw().toArray() : cur.toArray();
      const m = sql.exec("SELECT changes() AS c, last_insert_rowid() AS r").one() as any;
      return { results: rows, success: true, meta: { changes: m.c, last_row_id: m.r } };
    }));
  }
  async reset() { await this.wipe(); await this.init(); }
  async alarm() { await this.wipe(); }
  private async wipe() {
    const p = `demo/${this.ctx.id.toString()}/`;
    for (let cur: string | undefined; ;) {
      const l = await this.env.FILES.list({ prefix: p, cursor: cur });
      if (l.objects.length) await this.env.FILES.delete(l.objects.map((o) => o.key));
      if (!l.truncated) break;
      cur = l.cursor;
    }
    await this.ctx.storage.deleteAll();
  }
}

const stubFor = (env: Env, name: string) => env.SANDBOX!.get(env.SANDBOX!.idFromName(name)) as any;

function sandboxDb(stub: any): D1Database {
  const stmt = (sql: string, args: any[] = []): any => ({
    sql, args, bind: (...a: any[]) => stmt(sql, a),
    all: async () => (await stub.run([[sql, args]]))[0],
    run: async () => (await stub.run([[sql, args]]))[0],
    first: async () => (await stub.run([[sql, args]]))[0].results[0] ?? null,
    raw: async () => (await stub.run([[sql, args]], true))[0].results,
  });
  return { prepare: (sql: string) => stmt(sql), batch: (ss: any[]) => stub.run(ss.map((s) => [s.sql, s.args])) } as any;
}

function sandboxFiles(bucket: R2Bucket, p: string): R2Bucket {
  const strip = (o: R2Object, pre: string) => ({ key: o.key.slice(pre.length), size: o.size, uploaded: o.uploaded, etag: o.etag });
  return {
    get: async (k: string, o?: any) => (await bucket.get(p + k, o)) ?? bucket.get(SEED_PREFIX + k, o),
    head: async (k: string) => (await bucket.head(p + k)) ?? bucket.head(SEED_PREFIX + k),
    put: (k: string, v: any, o?: any) => bucket.put(p + k, v, o),
    delete: (k: string | string[]) => bucket.delete(Array.isArray(k) ? k.map((x) => p + x) : p + k),
    list: async (o: any = {}) => {
      const l = await bucket.list({ ...o, prefix: p + (o.prefix || "") });
      const objects = l.objects.map((x) => strip(x, p));
      // shortcut: seed files are appended on the last page only (27 objects), fine while seed/files stays < 1000.
      if (!l.truncated) objects.push(...(await bucket.list({ prefix: SEED_PREFIX + (o.prefix || "") })).objects.map((x) => strip(x, SEED_PREFIX)));
      return { objects, truncated: l.truncated, cursor: (l as any).cursor, delimitedPrefixes: [] };
    },
  } as any;
}

export const demoEnabled = (c: Ctx) => !!c.env.SANDBOX;

/** Route a signed-in persona request to the session's sandbox; drops expired sandbox sessions.
 *  Signed-out visitors keep their workspace id (so switching back reuses it) but browse the shared public data. */
export function useSandbox(c: Ctx, force = false) {
  const { sbx, sbx_exp } = c.session;
  if (!sbx || !c.env.SANDBOX || c.sandbox) return;
  if (!(Number(sbx_exp) > Date.now() / 1000)) { c.clearSession(); return; }
  if (!c.session.uid && !force) return;
  const stub = stubFor(c.env, sbx);
  c.env = { ...c.env, DB: sandboxDb(stub), FILES: sandboxFiles(c.env.FILES, `demo/${stub.id.toString()}/`) };
  c.sandbox = stub;
}

/** Sandbox for a persona click: keep the visitor's own live sandbox, otherwise create one (throttled per IP). */
export async function claimSandbox(c: Ctx): Promise<{ sbx: string; sbx_exp: number } | null> {
  const kept = keptSandbox(c);
  if (kept) return kept; // persona switch inside one visit: same workspace, no new-visitor quota
  const digest = await sha256Hex("sandbox:" + (c.header("CF-Connecting-IP") || "local"));
  const since = iso(addMinutes(utcnow(), -10));
  const n = (await c.q1("SELECT COUNT(*) AS n FROM auth_attempts WHERE identity_digest = ? AND action = 'demo_sandbox' AND failed_at > ?", [digest, since])).n;
  if (n >= MAX_NEW_PER_10MIN) return null;
  await c.ex("INSERT INTO auth_attempts (identity_digest, action, failed_at) VALUES (?, 'demo_sandbox', ?)", [digest, iso(utcnow())]);
  return { sbx: tokenHex(16), sbx_exp: Math.floor(Date.now() / 1000) + SANDBOX_TTL_S };
}

/** The visitor's live workspace id from the signed session, if any (never from form input). */
export function keptSandbox(c: Ctx) {
  const { sbx, sbx_exp } = c.session;
  return sbx && Number(sbx_exp) > Date.now() / 1000 ? { sbx: String(sbx), sbx_exp: Number(sbx_exp) } : null;
}

let personaCache: any[] | null = null;
/** Persona menu: the visitor's sandbox if any, else a pristine template sandbox (seed data only, never written). */
export async function personaList(c: Ctx) {
  if (c.sandbox) return c.q(PERSONA_SQL);
  return (personaCache ||= (await stubFor(c.env, "persona-template").run([[PERSONA_SQL, []]]))[0].results);
}
