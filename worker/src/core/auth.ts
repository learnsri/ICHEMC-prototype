// Port of the session/decorator part of ichemc/auth.py plus Werkzeug-compatible password hashes.
// Hosted hashes use "pbkdf2:sha256:100000" (Werkzeug format; 100k is the Workers WebCrypto PBKDF2 maximum).
import { abort, Ctx, urlFor } from "./app";
import { hex, timingSafeEqual, utf8 } from "./util";

const ITER = 100000;
const SALT_CHARS = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789";

async function pbkdf2Hex(password: string, salt: string, iter: number, hash = "SHA-256") {
  const k = await crypto.subtle.importKey("raw", utf8(password), "PBKDF2", false, ["deriveBits"]);
  const len = hash === "SHA-512" ? 512 : 256;
  return hex(await crypto.subtle.deriveBits({ name: "PBKDF2", hash, salt: utf8(salt), iterations: iter }, k, len));
}

export async function generatePasswordHash(password: string): Promise<string> {
  const r = crypto.getRandomValues(new Uint8Array(16));
  const salt = [...r].map((x) => SALT_CHARS[x % SALT_CHARS.length]).join("");
  return `pbkdf2:sha256:${ITER}$${salt}$${await pbkdf2Hex(password, salt, ITER)}`;
}

export async function checkPasswordHash(stored: string, password: string): Promise<boolean> {
  const [method, salt, want] = String(stored || "").split("$");
  const m = /^pbkdf2:(sha256|sha512):(\d+)$/.exec(method || "");
  if (!m || !salt || !want || Number(m[2]) > ITER) {
    // scrypt or unknown hashes cannot be checked in Workers: still spend comparable CPU, then fail.
    await pbkdf2Hex(password, "dummy-salt-value", ITER);
    return false;
  }
  return timingSafeEqual(await pbkdf2Hex(password, salt, Number(m[2]), m[1] === "sha512" ? "SHA-512" : "SHA-256"), want);
}

export async function loadUser(c: Ctx) {
  c.user = null; c.roles = new Set(); c.mfaPending = false;
  const uid = c.session.uid;
  if (!uid) return;
  const u = await c.q1("SELECT * FROM users WHERE id = ? AND active = 1", [uid]);
  if (!u) c.clearSession();
  else if (u.mfa_enabled && !c.session.mfa_ok) c.mfaPending = true;
  else {
    c.user = u;
    c.roles = new Set([...(await c.q("SELECT role FROM user_roles WHERE user_id = ?", [uid])).map((r) => r.role), "participant"]);
  }
}

type H = (c: Ctx, p: Record<string, any>) => any;
export function loginRequired(f: H): H {
  return (c, p) => {
    if (c.mfaPending) return c.redirect(urlFor("auth.mfa"));
    if (!c.user) {
      const nxt = c.method === "GET" ? c.fullPath.replace(/\?$/, "") : null;
      return c.redirect(nxt ? urlFor("auth.login", { next: nxt }) : urlFor("auth.login"));
    }
    return f(c, p);
  };
}
export function rolesRequired(...need: string[]) {
  return (f: H): H => loginRequired((c, p) => {
    if (!need.some((r) => c.roles.has(r))) abort(403);
    return f(c, p);
  });
}
export function startSession(c: Ctx, user: any, mfaOk: boolean, bypass = false) {
  const { sbx, sbx_exp } = c.session; // a login inside a demo sandbox stays in that sandbox (user ids are sandbox ids)
  c.clearSession();
  c.setSession(sbx && c.sandbox ? { uid: user.id, mfa_ok: !!mfaOk, sbx, sbx_exp } : { uid: user.id, mfa_ok: !!mfaOk });
  if (bypass) c.setSession({ demo_bypass: true });
}
