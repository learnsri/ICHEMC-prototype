// Request runtime replacing Flask: routing from the reference url_map, signed-cookie session, Flask-WTF-style CSRF,
// flash messages, Jinja templates (precompiled Nunjucks), D1 helpers and the same error pages/headers as ichemc/__init__.py.
import nunjucks from "nunjucks/browser/nunjucks-slim.js";
import ROUTES from "../gen/routes.json";
import MEDIA from "../gen/media.json";
import TEMPLATES from "../gen/templates.js";
import { demoEnabled, personaList } from "../services/sandbox";
import { b64url, b64urlDecode, escapeHtml, fmtDate, fmtDt, hmacSha256, money, nowIso, paragraphs, timingSafeEqual, tokenHex, utcToInput } from "./util";

export const APP_VERSION = "1.0.0-demo";
export const MAX_CONTENT_LENGTH = 10 * 1024 * 1024;
const SESSION_LIFETIME_S = 8 * 3600;

export interface Env {
  DB: D1Database;
  FILES: R2Bucket;
  ASSETS: Fetcher;
  SECRET_KEY: string;
  SANDBOX?: DurableObjectNamespace; // per-visitor demo persona sandboxes (services/sandbox.ts)
  ALLOWED_HOSTS?: string;
  PERSONA_SWITCH?: string; // "1" only in local test config: enables the main-DB baseline reset
}

export class HttpError extends Error {
  constructor(public code: number, public description = "") { super(`HTTP ${code}`); }
}
export const abort = (code: number, description = ""): never => { throw new HttpError(code, description); };
export const isIntegrityError = (e: any) => /constraint failed|SQLITE_CONSTRAINT/i.test(String(e?.message || e));

// ---------------- routing (same rules/endpoints as Flask) ----------------
type Handler = (c: Ctx, p: Record<string, any>) => Promise<Response | string> | Response | string;
const handlers: Record<string, Handler> = {};
export function route(endpoint: string, h: Handler) { handlers[endpoint] = h; }
export const registeredEndpoints = () => Object.keys(handlers);

interface Rule { endpoint: string; rule: string; methods: string[]; re: RegExp; conv: [string, string][] }
const RULES: Rule[] = (ROUTES as any[]).map((r) => {
  const conv: [string, string][] = [];
  const re = r.rule.replace(/[.*+?^${}()|[\]\\]/g, "\\$&").replace(/<(?:(\w+):)?(\w+)>/g, (_: string, t: string, n: string) => {
    conv.push([n, t || "string"]);
    return t === "int" ? "(\\d+)" : t === "path" ? "([^/].*?)" : "([^/]+)";
  });
  return { ...r, re: new RegExp("^" + re + "$"), conv };
});
// Werkzeug-like match order: fewer converters first, path converters last, longer static text first.
const weight = (r: Rule) => [r.conv.length, r.conv.some(([, t]) => t === "path") ? 1 : 0, -r.rule.replace(/<[^>]+>/g, "").length];
RULES.sort((a, b) => { const x = weight(a), y = weight(b); return x[0] - y[0] || x[1] - y[1] || x[2] - y[2]; });
// url_for: like Werkzeug, try the endpoint's rules with the most arguments first; use the first whose arguments are all given.
const BY_ENDPOINT = new Map<string, Rule[]>();
for (const r of RULES) (BY_ENDPOINT.get(r.endpoint) || BY_ENDPOINT.set(r.endpoint, []).get(r.endpoint)!).push(r);
for (const l of BY_ENDPOINT.values()) l.sort((a, b) => b.conv.length - a.conv.length);

const QUOTE_SAFE = new Set("!$&'()*+,/:;=@".split(""));
function quotePath(v: string, safe = QUOTE_SAFE) {
  return [...new TextEncoder().encode(v)].map((b) => {
    const ch = String.fromCharCode(b);
    return /[A-Za-z0-9_.~-]/.test(ch) || safe.has(ch) ? ch : "%" + b.toString(16).toUpperCase().padStart(2, "0");
  }).join("");
}
const QS_SAFE = new Set("!$'()*,/:;?@".split(""));
const quotePlus = (v: string) => quotePath(v, QS_SAFE).replace(/%20/g, "+");

export function urlFor(endpoint: string, params: Record<string, any> = {}): string {
  const { __keywords, _anchor, _external, ...args } = params || {};
  if (endpoint === "public.media" && MEDIA.v) args.v ??= MEDIA.v; // new images get new URLs, so cached placeholders are never reused
  if (endpoint === "static") return "/static/" + quotePath(String(args.filename));
  const cands = BY_ENDPOINT.get(endpoint);
  if (!cands) throw new Error("url_for: unknown endpoint " + endpoint);
  const r = cands.find((x) => x.conv.every(([n]) => args[n] !== undefined && args[n] !== null)) || cands[cands.length - 1];
  const used = new Set<string>();
  const path = r.rule.replace(/<(?:(\w+):)?(\w+)>/g, (_: string, t: string, n: string) => {
    used.add(n);
    if (args[n] === undefined || args[n] === null) throw new Error(`url_for(${endpoint}) missing ${n}`);
    return t === "path" ? quotePath(String(args[n])) : quotePath(String(args[n]), new Set("!$&'()*+,:;=@".split("")));
  });
  const q = Object.entries(args).filter(([k, v]) => !used.has(k) && v !== null && v !== undefined)
    .map(([k, v]) => `${quotePlus(k)}=${quotePlus(v === true ? "True" : v === false ? "False" : String(v))}`);
  return path + (q.length ? "?" + q.join("&") : "") + (_anchor ? "#" + quotePath(String(_anchor)) : "");
}

// ---------------- request context ----------------
export class Multi {
  constructor(private m: Map<string, string[]> = new Map()) {}
  static fromEntries(it: Iterable<[string, string]>) { const x = new Multi(); for (const [k, v] of it) x.add(k, v); return x; }
  add(k: string, v: string) { (this.m.get(k) || this.m.set(k, []).get(k)!).push(v); }
  get(k: string, d: any = undefined): any { const v = this.m.get(k); return v && v.length ? v[0] : d; }
  getlist(k: string): string[] { return this.m.get(k) || []; }
  has(k: string) { return this.m.has(k); }
  keys() { return [...this.m.keys()]; }
  toObject() { const o: Record<string, string> = {}; for (const [k, v] of this.m) o[k] = v[0]; return o; }
}

export class Ctx {
  url: URL;
  method: string;
  args: Multi;
  form = new Multi();
  files = new Map<string, File[]>();
  json: any = null;
  session: Record<string, any> = {};
  sessionModified = false;
  user: any = null;
  roles = new Set<string>();
  mfaPending = false;
  endpoint = "";
  g: Record<string, any> = {}; // per-request cache, like flask.g
  maintenance = false;
  sandbox: any = null; // set when this session runs in a demo persona sandbox
  constructor(public req: Request, public env: Env, public ectx: ExecutionContext) {
    this.url = new URL(req.url);
    this.method = req.method === "HEAD" ? "GET" : req.method;
    this.args = Multi.fromEntries(this.url.searchParams.entries());
  }
  get path() { return this.url.pathname; }
  get fullPath() { return this.url.pathname + "?" + this.url.search.replace(/^\?/, ""); }
  get isHttps() { return this.url.protocol === "https:"; }
  header(n: string) { return this.req.headers.get(n); }
  file(name: string): File | undefined { return (this.files.get(name) || [])[0]; }
  wantsJson() { return (this.header("content-type") || "").includes("application/json") || this.header("X-Requested-With") === "fetch"; }

  // --- db (D1). Statements autocommit; multi-statement atomic writes use batch(). ---
  async q(sql: string, args: any[] = []): Promise<any[]> { return (await this.env.DB.prepare(sql).bind(...args.map(nb)).all()).results as any[]; }
  async q1(sql: string, args: any[] = []): Promise<any> { return (await this.env.DB.prepare(sql).bind(...args.map(nb)).first()) ?? null; }
  async ex(sql: string, args: any[] = []): Promise<{ lastrowid: number; changes: number }> {
    const r = await this.env.DB.prepare(sql).bind(...args.map(nb)).run();
    return { lastrowid: Number(r.meta.last_row_id), changes: Number(r.meta.changes) };
  }
  async batch(stmts: [string, any[]][]) {
    if (!stmts.length) return [];
    return this.env.DB.batch(stmts.map(([s, a]) => this.env.DB.prepare(s).bind(...a.map(nb))));
  }
  async audit(action: string, entityType: string, entityId: any = null, result = "ok", summary = "", actor: any = undefined) {
    if (actor === undefined) actor = this.user ? this.user.id : null;
    await this.ex("INSERT INTO audit_events (actor_id, action, entity_type, entity_id, result, summary, created_at) VALUES (?,?,?,?,?,?,?)",
      [actor, action, entityType, entityId === null || entityId === undefined ? null : String(entityId), result, String(summary).slice(0, 300), nowIso()]);
  }
  /** Simulated outbox/inbox. Returns false if deduped. */
  async notify(userId: any, kind: string, subject: string, body: string, enquiryId: any = null, dedupe: string | null = null) {
    try {
      await this.ex("INSERT INTO notifications (user_id, enquiry_id, kind, subject, body, created_at, dedupe_key) VALUES (?,?,?,?,?,?,?)",
        [userId, enquiryId, kind, subject, body, nowIso(), dedupe]);
      return true;
    } catch (e) {
      if (dedupe && isIntegrityError(e)) return false;
      throw e;
    }
  }

  // --- session helpers ---
  setSession(patch: Record<string, any>) { Object.assign(this.session, patch); this.sessionModified = true; }
  clearSession() { this.session = {}; this.sessionModified = true; }
  flash(msg: string, cat = "message") { (this.session._flashes ||= []).push([cat, msg]); this.sessionModified = true; }
  csrfToken() {
    if (!this.session.csrf_token) this.setSession({ csrf_token: tokenHex(20) });
    return this.session.csrf_token;
  }

  redirect(url: string, code = 302) {
    return new Response(`<!doctype html>\n<html lang=en>\n<title>Redirecting...</title>\n<h1>Redirecting...</h1>\n<p>You should be redirected automatically to the target URL: <a href="${escapeHtml(url)}">${escapeHtml(url)}</a>. If not, click the link.\n`,
      { status: code, headers: { Location: url, "Content-Type": "text/html; charset=utf-8" } });
  }
  jsonify(obj: any, status = 200) { return new Response(JSON.stringify(obj), { status, headers: { "Content-Type": "application/json" } }); }

  async render(name: string, vars: Record<string, any> = {}, status = 200): Promise<Response> {
    return new Response(await renderTemplate(this, name, vars), { status, headers: { "Content-Type": "text/html; charset=utf-8" } });
  }
}
const nb = (v: any) => (v === undefined ? null : typeof v === "boolean" ? (v ? 1 : 0) : v);

/** Flask send_file equivalent for in-memory bytes / streams. */
export function sendFile(body: BodyInit, o: { mimetype: string; downloadName?: string; asAttachment?: boolean; maxAge?: number }) {
  const h = new Headers({ "Content-Type": o.mimetype });
  if (o.downloadName) {
    const n = o.downloadName;
    const ascii = n.normalize("NFKD").replace(/[^\x00-\x7f]/g, "");
    let v = `${o.asAttachment ? "attachment" : "inline"}; filename=${/^[!#$%&'*+.^_`|~0-9A-Za-z-]+$/.test(ascii) ? ascii : '"' + ascii.replace(/\\/g, "\\\\").replace(/"/g, '\\"') + '"'}`;
    if (ascii !== n) v += `; filename*=UTF-8''${encodeURIComponent(n).replace(/['()*]/g, (c) => "%" + c.charCodeAt(0).toString(16).toUpperCase())}`;
    h.set("Content-Disposition", v);
  }
  h.set("Cache-Control", o.maxAge ? `public, max-age=${o.maxAge}` : "no-cache");
  return new Response(body, { headers: h });
}

// ---------------- templates ----------------
const loader = {
  getSource(name: string) {
    const obj = (TEMPLATES as any)[name];
    if (!obj) throw new Error("template not found: " + name);
    return { src: { type: "code", obj }, path: name, noCache: false };
  },
};
const env = new nunjucks.Environment(loader as any, { autoescape: true });
const R: any = nunjucks.runtime;
function pytruth(v: any): boolean {
  if (v instanceof R.SafeString) return v.length > 0;
  if (Array.isArray(v)) return v.length > 0;
  if (v instanceof Set || v instanceof Map) return v.size > 0;
  if (v && typeof v === "object" && Object.getPrototypeOf(v) === Object.prototype) return Object.keys(v).length > 0;
  return !!v;
}
R.pytruth = pytruth;
R.pyor = (a: any, b: any) => (pytruth(a) ? a : b);
R.pyand = (a: any, b: any) => (pytruth(a) ? b : a);
const kw = (args: any[]) => { const last = args[args.length - 1]; return last && last.__keywords ? args.pop() : {}; };
env.addGlobal("__pytruth", pytruth);
env.addGlobal("_get", (o: any, k: any, d: any = null) => {
  if (o instanceof Multi) return o.get(k, d);
  if (o instanceof Map) return o.has(k) ? o.get(k) : d;
  return o && Object.prototype.hasOwnProperty.call(o, k) ? o[k] : d;
});
env.addGlobal("_startswith", (s: any, p: any) => (Array.isArray(p) ? p : [p]).some((x) => String(s ?? "").startsWith(x)));
env.addGlobal("url_for", (ep: string, ...a: any[]) => urlFor(ep, kw(a)));
env.addFilter("money", (v: any, cur = "LKR") => money(v, cur));
env.addFilter("dt", (v: any, tz = true) => fmtDt(v, tz));
env.addFilter("date", (v: any) => fmtDate(v));
env.addFilter("paragraphs", paragraphs);
env.addFilter("tinput", utcToInput);
env.addFilter("slicestr", (v: any, a: number, b: number) => (v === null || v === undefined ? v : String(v).slice(a, b)));
env.addFilter("string", (v: any) => (v === null || v === undefined ? "None" : v === true ? "True" : v === false ? "False" : String(v)));
env.addFilter("format", (fmt: string, ...a: any[]) => {
  let i = 0;
  return fmt.replace(/%(\.(\d+))?([sdf%])/g, (_m, _p, prec, t) => {
    if (t === "%") return "%";
    const v = a[i++];
    return t === "d" ? String(Math.trunc(Number(v))) : t === "f" ? Number(v).toFixed(prec === undefined ? 6 : Number(prec)) : String(v);
  });
});
env.addTest("null", (v: any) => v === null || v === undefined);

let _current: Ctx | null = null; // render is synchronous, so per-request globals are safe while it runs
env.addGlobal("csrf_token", () => _current!.csrfToken());
env.addGlobal("get_flashed_messages", (...a: any[]) => {
  const o = kw(a);
  const f = _current!.session._flashes || [];
  if (f.length) { delete _current!.session._flashes; _current!.sessionModified = true; }
  return o.with_categories ? f : f.map((x: any) => x[1]);
});

const FALLBACK = "/static/img/fallback.svg";
async function prefetch(c: Ctx) {
  if (c.g._settings) return;
  const [s, a] = await c.batch([["SELECT key, value FROM settings", []], ["SELECT id, relative_path FROM assets", []]]);
  c.g._settings = Object.fromEntries((s.results as any[]).map((r) => [r.key, r.value]));
  c.g._assets = new Map((a.results as any[]).map((r) => [r.id, r.relative_path]));
  if (demoEnabled(c)) c.g._personas = await personaList(c);
}
export async function siteSetting(c: Ctx, key: string, d = "") { await prefetch(c); return c.g._settings[key] ?? d; }
export function assetUrlSync(c: Ctx, id: any) {
  if (!id) return FALLBACK;
  const rel = c.g._assets.get(id);
  if (rel && rel.startsWith("static/")) return urlFor("static", { filename: rel.slice(7) });
  return rel ? urlFor("public.media", { rel }) : FALLBACK;
}
export async function assetUrl(c: Ctx, id: any) { await prefetch(c); return assetUrlSync(c, id); }

export async function renderTemplate(c: Ctx, name: string, vars: Record<string, any> = {}) {
  await prefetch(c);
  const ctx = {
    user: c.user, roles: [...c.roles].sort(), personas: c.g._personas || [], demo_mode: demoEnabled(c),
    asset_url: (id: any) => assetUrlSync(c, id), site: (k: string, d = "") => c.g._settings[k] ?? d, app_version: APP_VERSION,
    demo_bypass: c.session.demo_bypass, request: { path: c.path, method: c.method, args: c.args, full_path: c.fullPath },
    ...vars,
  };
  _current = c;
  try { return env.render(name, ctx); } finally { _current = null; }
}

// ---------------- session cookie (signed, HttpOnly, expiring) ----------------
async function loadSession(c: Ctx) {
  const m = /(?:^|;\s*)session=([^;]+)/.exec(c.header("cookie") || "");
  if (!m) return;
  const [body, sig] = m[1].split(".");
  if (!body || !sig) return;
  const want = b64url(await hmacSha256(c.env.SECRET_KEY, "session:" + body));
  if (!timingSafeEqual(want, sig)) return;
  try {
    const data = JSON.parse(new TextDecoder().decode(b64urlDecode(body)));
    if (typeof data._t !== "number" || Date.now() / 1000 - data._t > SESSION_LIFETIME_S) return;
    delete data._t;
    c.session = data;
  } catch { /* tampered or old format: start fresh */ }
}
async function saveSession(c: Ctx, h: Headers) {
  const secure = c.isHttps ? "; Secure" : "";
  if (!Object.keys(c.session).length) {
    if (c.sessionModified && /(?:^|;\s*)session=/.test(c.header("cookie") || ""))
      h.append("Set-Cookie", `session=; Expires=Thu, 01 Jan 1970 00:00:00 GMT; Max-Age=0; HttpOnly; Path=/; SameSite=Lax${secure}`);
    return;
  }
  // Refresh on every request (Flask SESSION_REFRESH_EACH_REQUEST with permanent sessions)
  const body = b64url(new TextEncoder().encode(JSON.stringify({ ...c.session, _t: Math.floor(Date.now() / 1000) })));
  const sig = b64url(await hmacSha256(c.env.SECRET_KEY, "session:" + body));
  const exp = new Date(Date.now() + SESSION_LIFETIME_S * 1000).toUTCString();
  h.append("Set-Cookie", `session=${body}.${sig}; Expires=${exp}; Max-Age=${SESSION_LIFETIME_S}; HttpOnly; Path=/; SameSite=Lax${secure}`);
}

// ---------------- error pages (same titles/messages as Flask) ----------------
const NAMES: Record<number, string> = { 400: "Bad Request", 403: "Forbidden", 404: "Not Found", 405: "Method Not Allowed", 409: "Conflict", 413: "Request Entity Too Large", 503: "Service Unavailable" };
const MSGS: Record<number, string> = {
  400: "The request could not be understood.", 403: "You do not have permission to view this.", 404: "That page or record does not exist.",
  405: "That action is not allowed here.", 409: "That action conflicts with the current state of the record.",
  413: "The upload is too large (limit 10 MiB).", 503: "Service temporarily unavailable.",
};
export async function errPage(c: Ctx, code: number, title: string, msg: string) {
  if (c.wantsJson()) return c.jsonify({ ok: false, error: title, message: msg }, code);
  try { return await c.render("error.html", { code, title, msg }, code); }
  catch { return new Response(`<h1>${escapeHtml(title)}</h1><p>${escapeHtml(msg)}</p>`, { status: code, headers: { "Content-Type": "text/html; charset=utf-8" } }); }
}
class CsrfError extends Error {}

async function checkCsrf(c: Ctx) {
  if (!["POST", "PUT", "PATCH", "DELETE"].includes(c.method)) return;
  const tok = c.form.get("csrf_token") || c.header("X-CSRFToken") || c.header("X-CSRF-Token");
  if (!tok || !c.session.csrf_token || !timingSafeEqual(String(tok), c.session.csrf_token)) throw new CsrfError();
  if (c.isHttps) { // Flask-WTF WTF_CSRF_SSL_STRICT: same-origin Referer required over HTTPS
    const ref = c.header("Referer");
    if (!ref) throw new CsrfError();
    const u = new URL(ref);
    if (u.origin !== c.url.origin) throw new CsrfError();
  }
}

async function parseBody(c: Ctx) {
  if (!["POST", "PUT", "PATCH", "DELETE"].includes(c.method)) return;
  const len = Number(c.header("content-length") || "0");
  if (len > MAX_CONTENT_LENGTH) abort(413);
  const ct = c.header("content-type") || "";
  if (ct.includes("multipart/form-data") || ct.includes("application/x-www-form-urlencoded")) {
    const fd = await c.req.formData();
    for (const [k, v] of fd.entries()) {
      if (typeof v === "string") c.form.add(k, v);
      else (c.files.get(k) || c.files.set(k, []).get(k)!).push(v as File);
    }
  } else if (ct.includes("application/json")) {
    const t = await c.req.text();
    if (t.length > MAX_CONTENT_LENGTH) abort(413);
    try { c.json = JSON.parse(t); } catch { c.json = null; }
  }
}

export type Hook = (c: Ctx) => Promise<Response | void>;
export async function dispatch(c: Ctx, before: Hook): Promise<Response> {
  let resp: Response;
  try {
    await loadSession(c);
    const early = await before(c);
    if (early) resp = early;
    else {
      const path = c.path;
      let rule: Rule | undefined, m: RegExpExecArray | null = null, methodMismatch = false;
      for (const r of RULES) {
        const mm = r.re.exec(path);
        if (!mm) continue;
        if (!r.methods.includes(c.method)) { methodMismatch = true; continue; }
        rule = r; m = mm; break;
      }
      if (!rule) abort(methodMismatch ? 405 : 404);
      c.endpoint = rule!.endpoint;
      const params: Record<string, any> = {};
      rule!.conv.forEach(([n, t], i) => { const v = decodeURIComponent(m![i + 1]); params[n] = t === "int" ? Number(v) : v; });
      await parseBody(c);
      await checkCsrf(c);
      const h = handlers[rule!.endpoint];
      if (!h) throw new Error("endpoint not ported: " + rule!.endpoint);
      const out = await h(c, params);
      resp = typeof out === "string" ? new Response(out, { headers: { "Content-Type": "text/html; charset=utf-8" } }) : out;
    }
  } catch (e: any) {
    if (e instanceof CsrfError) resp = await errPage(c, 400, "Security check failed", "Your form expired or was not sent from this site. Reload the page and try again.");
    else if (e instanceof HttpError) resp = await errPage(c, e.code, NAMES[e.code] || "Error", MSGS[e.code] || e.description || "Request failed.");
    else {
      console.error("Unhandled error", e?.stack || e);
      resp = await errPage(c, 500, "Something went wrong", "The error was logged. Your data was not changed by this request.");
    }
  }
  return finish(c, resp);
}

async function finish(c: Ctx, resp: Response): Promise<Response> {
  const r = new Response(c.req.method === "HEAD" ? null : resp.body, resp);
  const h = r.headers;
  h.set("X-Frame-Options", "DENY");
  h.set("X-Content-Type-Options", "nosniff");
  h.set("Referrer-Policy", "same-origin");
  h.set("Content-Security-Policy", "default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; script-src 'self'; " +
    "media-src 'self' blob:; worker-src blob:; frame-ancestors 'none'; form-action 'self'; base-uri 'self'");
  if (c.endpoint && !h.has("Cache-Control")) h.set("Cache-Control", c.user ? "no-store" : "no-cache");
  if (c.isHttps) h.set("Strict-Transport-Security", "max-age=31536000");
  await saveSession(c, h);
  return r;
}
