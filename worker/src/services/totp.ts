// pyotp equivalent used by auth.py: RFC 6238 TOTP (HMAC-SHA1, 30 s step, 6 digits), base32 secrets, provisioning URI.
import { timingSafeEqual, utf8 } from "../core/util";

const B32 = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567";

/** pyotp.random_base32(): 32 chars (160 bits). */
export function randomBase32(length = 32): string {
  const r = crypto.getRandomValues(new Uint8Array(length));
  return [...r].map((x) => B32[x & 31]).join("");
}

/** base64.b32decode(secret padded, casefold=True); throws on bad input like Python. */
function b32decode(secret: string): Uint8Array {
  const s = secret.toUpperCase().replace(/=+$/, "");
  const out: number[] = [];
  let bits = 0, val = 0;
  for (const ch of s) {
    const i = B32.indexOf(ch);
    if (i < 0) throw new Error("Non-base32 digit found");
    val = (val << 5) | i; bits += 5;
    if (bits >= 8) { out.push((val >>> (bits - 8)) & 255); bits -= 8; }
  }
  return new Uint8Array(out);
}

async function hotp(key: CryptoKey, counter: number): Promise<string> {
  const msg = new Uint8Array(8);
  new DataView(msg.buffer).setBigUint64(0, BigInt(counter));
  const h = new Uint8Array(await crypto.subtle.sign("HMAC", key, msg));
  const o = h[19] & 15;
  const code = ((h[o] & 0x7f) << 24) | (h[o + 1] << 16) | (h[o + 2] << 8) | h[o + 3];
  return String(code % 1_000_000).padStart(6, "0");
}

/** pyotp.TOTP(secret).verify(otp, valid_window=window). */
export async function totpVerify(secret: string, otp: string, window = 1, now = Date.now()): Promise<boolean> {
  const key = await crypto.subtle.importKey("raw", b32decode(secret), { name: "HMAC", hash: "SHA-1" }, false, ["sign"]);
  const t = Math.floor(now / 1000 / 30);
  const given = String(otp).normalize("NFKC"); // pyotp strings_equal normalises with NFKC
  for (let i = -window; i <= window; i++) {
    if (t + i < 0) continue;
    if (timingSafeEqual(given, await hotp(key, t + i))) return true;
  }
  return false;
}

/** urllib.parse.quote(s) with default safe="/". */
const quote = (s: string) => [...utf8(s)].map((b) => {
  const ch = String.fromCharCode(b);
  return /[A-Za-z0-9_.~\/-]/.test(ch) ? ch : "%" + b.toString(16).toUpperCase().padStart(2, "0");
}).join("");
/** urlencode value (quote_plus) with "+" then replaced by "%20", as pyotp.build_uri does. */
const qv = (s: string) => quote(s).replace(/\//g, "%2F");

/** pyotp.TOTP(secret).provisioning_uri(name=email, issuer_name=issuer). */
export function provisioningUri(secret: string, name: string, issuer: string): string {
  return `otpauth://totp/${quote(issuer)}:${quote(name)}?secret=${qv(secret)}&issuer=${qv(issuer)}`;
}

// Self-check against the RFC 6238 SHA-1 test vector (secret "12345678901234567890", T=59s -> 94287082 -> "287082").
export async function _selfTest() {
  const secret = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ";
  if (!(await totpVerify(secret, "287082", 0, 59000))) throw new Error("totp self-test failed");
  if (provisioningUri("ABC", "a b@x.org", "IChemC Demo") !== "otpauth://totp/IChemC%20Demo:a%20b%40x.org?secret=ABC&issuer=IChemC%20Demo") throw new Error("uri self-test failed");
}
