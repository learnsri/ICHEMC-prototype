// Port of services/tokens.py: HMAC ticket tokens, single-use reset tokens and TOTP helpers (pyotp-compatible).
import type { Ctx } from "../core/app";
import { hex, hmacSha256, sha256Hex, tokenHex, tokenUrlsafe } from "../core/util";

export const ISSUER = "IChemC Demo";
export { sha256Hex };

/** Deterministic opaque token derived from the server secret; never stored raw. */
export async function ticketToken(c: Ctx, registrationId: any, userId: any) {
  return hex(await hmacSha256(c.env.SECRET_KEY, `ticket:${registrationId}:${userId}`));
}
export const ticketHash = (raw: string) => sha256Hex(raw);

export async function newResetToken(): Promise<[string, string]> {
  const raw = tokenUrlsafe(32);
  return [raw, await sha256Hex(raw)];
}
export const newCode = (prefix: string, n = 4) => `${prefix}-${tokenHex(n).toUpperCase()}`;

// ---- TOTP (RFC 6238, SHA-1, 6 digits, 30 s), same defaults as pyotp ----
const B32 = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567";
export function newTotpSecret(length = 32) {
  const r = crypto.getRandomValues(new Uint8Array(length));
  return [...r].map((x) => B32[x & 31]).join("");
}
function b32decode(s: string) {
  const out: number[] = [];
  let bits = 0, val = 0;
  for (const ch of s.toUpperCase().replace(/=+$/, "")) {
    const i = B32.indexOf(ch);
    if (i < 0) throw new Error("bad base32");
    val = (val << 5) | i; bits += 5;
    if (bits >= 8) { bits -= 8; out.push((val >>> bits) & 255); }
  }
  return new Uint8Array(out);
}
async function hotp(secret: string, counter: number) {
  const msg = new Uint8Array(8);
  new DataView(msg.buffer).setBigUint64(0, BigInt(counter));
  const k = await crypto.subtle.importKey("raw", b32decode(secret), { name: "HMAC", hash: "SHA-1" }, false, ["sign"]);
  const h = new Uint8Array(await crypto.subtle.sign("HMAC", k, msg));
  const o = h[19] & 15;
  const n = ((h[o] & 127) << 24) | (h[o + 1] << 16) | (h[o + 2] << 8) | h[o + 3];
  return String(n % 1_000_000).padStart(6, "0");
}
/** pyotp.TOTP(secret).verify(code, valid_window=w) */
export async function totpVerify(secret: string, code: any, validWindow = 1) {
  const t = Math.floor(Date.now() / 1000 / 30);
  for (let i = -validWindow; i <= validWindow; i++) if ((await hotp(secret, t + i)) === String(code)) return true;
  return false;
}
// Python urllib.parse.quote (safe="/")
const quote = (s: string) => encodeURIComponent(s).replace(/[!'()*]/g, (ch) => "%" + ch.charCodeAt(0).toString(16).toUpperCase()).replace(/%2F/g, "/");
export const totpUri = (secret: string, email: string) =>
  `otpauth://totp/${quote(ISSUER)}:${quote(email)}?secret=${secret}&issuer=${quote(ISSUER)}`;

export async function totpOk(secret: string, code: any) {
  code = String(code || "").trim().replace(/ /g, "");
  return !!secret && /^\d{6}$/.test(code) && (await totpVerify(secret, code, 1));
}
