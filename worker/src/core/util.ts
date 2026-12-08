// Port of ichemc/util.py: time, money, text, CSV safety. Same formats as the Flask reference.
import nunjucks from "nunjucks/browser/nunjucks-slim.js";

const LK_OFFSET_MIN = 5 * 60 + 30; // Sri Lanka has no DST
const MON = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const p2 = (n: number) => String(n).padStart(2, "0");

export function utcnow(): Date {
  const d = new Date();
  d.setUTCMilliseconds(0);
  return d;
}
export const iso = (d: Date) => d.toISOString().replace(/\.\d{3}Z$/, "Z");
export const nowIso = () => iso(utcnow());
export const addMinutes = (d: Date, m: number) => new Date(d.getTime() + m * 60000);
export const addDays = (d: Date, n: number) => addMinutes(d, n * 1440);

export function parseIso(s: string | null | undefined): Date | null {
  if (!s) return null;
  const m = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})Z$/.exec(s);
  if (!m) throw new Error("bad iso " + s);
  return new Date(Date.UTC(+m[1], +m[2] - 1, +m[3], +m[4], +m[5], +m[6]));
}
const lk = (d: Date) => new Date(d.getTime() + LK_OFFSET_MIN * 60000); // read with getUTC*

export function fmtDt(s: string | null | undefined, withTz = true): string {
  if (!s) return "—";
  const d = lk(parseIso(s)!);
  const out = `${p2(d.getUTCDate())} ${MON[d.getUTCMonth()]} ${d.getUTCFullYear()}, ${p2(d.getUTCHours())}:${p2(d.getUTCMinutes())}`;
  return out + (withTz ? " (Sri Lanka time)" : "");
}
export function fmtDate(s: string | null | undefined): string {
  if (!s) return "—";
  const d = lk(parseIso(s)!);
  return `${p2(d.getUTCDate())} ${MON[d.getUTCMonth()]} ${d.getUTCFullYear()}`;
}
/** datetime-local value (Sri Lanka time) -> UTC ISO; throws if invalid. */
export function localInputToUtc(s: string): string {
  const m = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})$/.exec((s || "").trim());
  if (!m) throw new Error("bad datetime");
  const [y, mo, d, h, mi] = m.slice(1).map(Number);
  const t = Date.UTC(y, mo - 1, d, h, mi);
  const chk = new Date(t);
  if (chk.getUTCMonth() !== mo - 1 || chk.getUTCDate() !== d || h > 23 || mi > 59 || y < 1) throw new Error("bad datetime");
  return iso(new Date(t - LK_OFFSET_MIN * 60000));
}
export function utcToInput(s: string | null | undefined): string {
  if (!s) return "";
  const d = lk(parseIso(s)!);
  return `${d.getUTCFullYear()}-${p2(d.getUTCMonth() + 1)}-${p2(d.getUTCDate())}T${p2(d.getUTCHours())}:${p2(d.getUTCMinutes())}`;
}

export function money(minor: any, cur = "LKR"): string {
  let n = Math.trunc(Number(minor || 0));
  const sign = n < 0 ? "-" : "";
  n = Math.abs(n);
  const whole = Math.floor(n / 100).toString().replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  return `${sign}${cur} ${whole}.${p2(n % 100)}`;
}
/** '1,500.50' -> 150050 minor units, no floats. Throws Error(message) if bad. */
export function parseMoney(s: any): number {
  const t = String(s ?? "").replace(/,/g, "").trim();
  const m = /^([+-]?)(\d*)(?:\.(\d*))?$/.exec(t);
  if (!m || (!m[2] && !m[3]) || t === "" ) throw new Error("Enter an amount such as 1500.00");
  if (m[1] === "-" && /[1-9]/.test(m[2] + (m[3] || ""))) throw new Error("Amount must be non-negative with at most 2 decimals");
  const frac = m[3] || ""; // Decimal('1.500') has exponent -3 and is rejected by the reference too
  if (frac.length > 2) throw new Error("Amount must be non-negative with at most 2 decimals");
  return Number(m[2] || "0") * 100 + Number(frac.padEnd(2, "0") || "0");
}

export function escapeHtml(s: any): string {
  return String(s ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&#34;").replace(/'/g, "&#39;");
}
export function paragraphs(text: any) {
  const parts = String(text || "").split(/\n\s*\n/).map((p) => p.trim()).filter(Boolean);
  return new nunjucks.runtime.SafeString(parts.map((p) => `<p>${escapeHtml(p).replace(/\n/g, "<br>")}</p>`).join(""));
}
export function slugify(s: string): string {
  return s.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 80) || "item";
}
export function safeNext(url: any, dflt = "/dashboard"): string {
  if (url && url.startsWith("/") && !url.startsWith("//") && !url.includes("\\") && !url.includes("\n")) return url;
  return dflt;
}
/** Neutralise spreadsheet formulas in user-controlled text. */
export function csvCell(v: any): any {
  if (v === null || v === undefined) return "";
  if (typeof v === "string") {
    if (["=", "+", "-", "@", "\t", "\r", "\n"].includes(v.slice(0, 1))) return "'" + v;
    return v.replace(/\n/g, " ").replace(/\r/g, " ");
  }
  return v;
}
/** Python csv.writer (excel dialect, \r\n). */
export function csvRows(rows: any[][]): string {
  const cell = (v: any) => {
    const s = v === null || v === undefined ? "" : String(v);
    return /[",\r\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
  };
  return rows.map((r) => r.map(cell).join(",")).join("\r\n") + "\r\n";
}

const te = new TextEncoder();
export const utf8 = (s: string) => te.encode(s);
export const hex = (b: ArrayBuffer | Uint8Array) => [...new Uint8Array(b as ArrayBuffer)].map((x) => x.toString(16).padStart(2, "0")).join("");
export async function sha256Hex(data: string | Uint8Array): Promise<string> {
  return hex(await crypto.subtle.digest("SHA-256", typeof data === "string" ? utf8(data) : data));
}
export function b64url(b: Uint8Array): string {
  let s = "";
  for (const x of b) s += String.fromCharCode(x);
  return btoa(s).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}
export function b64urlDecode(s: string): Uint8Array {
  const t = atob(s.replace(/-/g, "+").replace(/_/g, "/") + "===".slice((s.length + 3) % 4));
  return Uint8Array.from(t, (c) => c.charCodeAt(0));
}
/** secrets.token_urlsafe(n) */
export const tokenUrlsafe = (n = 32) => b64url(crypto.getRandomValues(new Uint8Array(n)));
/** secrets.token_hex(n) */
export const tokenHex = (n = 16) => hex(crypto.getRandomValues(new Uint8Array(n)));
export function uuidHex(): string {
  return crypto.randomUUID().replace(/-/g, "");
}
export function timingSafeEqual(a: string, b: string): boolean {
  const x = utf8(a), y = utf8(b);
  let d = x.length ^ y.length;
  for (let i = 0; i < Math.max(x.length, y.length); i++) d |= (x[i] ?? 0) ^ (y[i] ?? 0);
  return d === 0;
}
export async function hmacSha256(key: string | Uint8Array, msg: string | Uint8Array): Promise<Uint8Array> {
  const k = await crypto.subtle.importKey("raw", typeof key === "string" ? utf8(key) : key, { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  return new Uint8Array(await crypto.subtle.sign("HMAC", k, typeof msg === "string" ? utf8(msg) : msg));
}
/** Python's str.isalpha()/isdigit() for the password policy (Unicode letters / decimal digits). */
export const isAlpha = (s: string) => s.length > 0 && /^\p{L}+$/u.test(s);
export const isDigit = (s: string) => s.length > 0 && /^\p{Nd}+$/u.test(s);
