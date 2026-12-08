// Port of ichemc/auth.py routes: signup, login (throttled), logout, MFA, password reset, dashboard, profile, inbox, demo persona switch.
// Session/decorator helpers live in core/auth.ts.
import { abort, Ctx, route, sendFile, urlFor } from "../core/app";
import { claimSandbox, demoEnabled, keptSandbox, useSandbox } from "../services/sandbox";
import { checkPasswordHash, generatePasswordHash, loginRequired, rolesRequired, startSession } from "../core/auth";
import { qrPng } from "../core/qr";
import { addDays, addMinutes, isAlpha, isDigit, iso, nowIso, safeNext, sha256Hex, tokenUrlsafe, utcnow } from "../core/util";
import { provisioningUri, randomBase32, totpVerify } from "../services/totp";

export const EMAIL_RE = /^[^@\s]{1,64}@[^@\s]+\.[^@\s]{2,}$/u;
const MAX_FAILS = 5, WINDOW_MIN = 10;
// Valid-format hash that never matches: unknown emails still cost one PBKDF2 run (timing parity with real accounts).
const DUMMY_HASH = "pbkdf2:sha256:100000$notarealsalt0000$" + "0".repeat(64);

/** Python len()/slicing count code points, not UTF-16 units. */
export const plen = (s: string) => [...s].length;
export const pcut = (s: string, n: number) => [...s].slice(0, n).join("");

// ---------- throttling ----------
const digest = (identity: string) => sha256Hex(identity.toLowerCase());

async function throttled(c: Ctx, identity: string, action: string) {
  const since = iso(addMinutes(utcnow(), -WINDOW_MIN));
  const r = await c.q1("SELECT COUNT(*) AS n FROM auth_attempts WHERE identity_digest = ? AND action = ? AND failed_at > ?", [await digest(identity), action, since]);
  return r.n >= MAX_FAILS;
}

async function recordFail(c: Ctx, identity: string, action: string) {
  await c.batch([
    ["DELETE FROM auth_attempts WHERE failed_at < ?", [iso(addDays(utcnow(), -1))]],
    ["INSERT INTO auth_attempts (identity_digest, action, failed_at) VALUES (?,?,?)", [await digest(identity), action, nowIso()]],
  ]);
}

export function checkPasswordPolicy(pw: string): string | null {
  if (plen(pw) < 10 || plen(pw) > 128) return "Password must be 10 to 128 characters.";
  if (isAlpha(pw) || isDigit(pw)) return "Mix letters with digits or symbols.";
  return null;
}

// ---------- signup / login ----------
route("auth.signup", async (c) => {
  const f = c.form;
  const errors: Record<string, string> = {};
  if (c.method === "POST") {
    const email = f.get("email", "").trim(), name = f.get("display_name", "").trim();
    if (!EMAIL_RE.test(email) || plen(email) > 120) errors.email = "Enter a valid email address.";
    else if (await c.q1("SELECT 1 FROM users WHERE email = ?", [email])) errors.email = "An account with this email already exists.";
    if (!(plen(name) >= 2 && plen(name) <= 80)) errors.display_name = "Name must be 2 to 80 characters.";
    const msg = checkPasswordPolicy(f.get("password", ""));
    if (msg) errors.password = msg;
    else if (f.get("password") !== f.get("password2")) errors.password2 = "Passwords do not match.";
    if (!Object.keys(errors).length) {
      const t = nowIso();
      const uidSql = "(SELECT id FROM users WHERE email = ?)";
      // one atomic batch: the user row and its two public roles (never higher roles)
      const res = await c.batch([
        ["INSERT INTO users (email, display_name, affiliation, password_hash, created_at, updated_at) VALUES (?,?,?,?,?,?)",
          [email, name, pcut(f.get("affiliation", "").trim(), 120), await generatePasswordHash(f.get("password")), t, t]],
        [`INSERT INTO user_roles (user_id, role) VALUES (${uidSql}, 'participant')`, [email]],
        [`INSERT INTO user_roles (user_id, role) VALUES (${uidSql}, 'author')`, [email]],
      ]);
      const uid = Number(res[0].meta.last_row_id);
      await c.audit("auth.signup", "user", uid, "ok", "", uid);
      await c.notify(uid, "account", "Welcome to the IChemC demo", "Your account is ready. All data here is fictional and emails are simulated.");
      startSession(c, { id: uid }, true);
      c.flash("Account created. You are signed in.", "success");
      return c.redirect(urlFor("auth.dashboard"));
    }
  }
  const bad = Object.keys(errors).length > 0;
  return c.render("auth/signup.html", { errors, f }, bad ? 400 : 200);
});

route("auth.login", async (c) => {
  const f = c.form;
  let error: string | null = null;
  if (c.method === "POST") {
    const email = pcut(f.get("email", "").trim(), 120);
    const u = await c.q1("SELECT * FROM users WHERE email = ?", [email]);
    if (await throttled(c, email, "login")) {
      error = "Too many failed attempts. Wait 10 minutes and try again.";
      await c.audit("auth.throttled", "user", null, "denied", "", null);
    } else {
      const ok = await checkPasswordHash(u ? u.password_hash : DUMMY_HASH, f.get("password", ""));
      if (u && ok && u.active) {
        startSession(c, u, !u.mfa_enabled);
        await c.audit("auth.login", "user", u.id, "ok", "", u.id);
        const nxt = safeNext(f.get("next") || c.args.get("next"));
        return c.redirect(u.mfa_enabled ? urlFor("auth.mfa", { next: nxt }) : nxt);
      }
      await recordFail(c, email, "login");
      await c.audit("auth.login", "user", u ? u.id : null, "denied", "failed login", null);
      error = "Email or password is incorrect, or the account is inactive.";
    }
  }
  return c.render("auth/login.html", { error, f, next: c.args.get("next", "") }, error ? 401 : 200);
});

route("auth.logout", async (c) => {
  if (c.user) await c.audit("auth.logout", "user", c.user.id);
  const box = keptSandbox(c);
  c.clearSession();
  if (box) c.setSession(box);
  c.flash("Signed out.", "success");
  return c.redirect(urlFor("public.home"));
});

// ---------- MFA ----------
route("auth.mfa", async (c) => {
  const uid = c.session.uid;
  const u = uid ? await c.q1("SELECT * FROM users WHERE id = ? AND active = 1", [uid]) : null;
  if (!u || !u.mfa_enabled) return c.redirect(urlFor("auth.login"));
  let error: string | null = null;
  if (c.method === "POST") {
    if (await throttled(c, u.email, "mfa")) error = "Too many failed codes. Wait 10 minutes.";
    else if (await totpVerify(u.mfa_secret, c.form.get("code", "").trim(), 1)) {
      c.setSession({ mfa_ok: true });
      await c.audit("auth.mfa", "user", u.id, "ok", "", u.id);
      return c.redirect(safeNext(c.args.get("next")));
    } else {
      await recordFail(c, u.email, "mfa");
      await c.audit("auth.mfa", "user", u.id, "denied", "", u.id);
      error = "That code is not valid.";
    }
  }
  return c.render("auth/mfa.html", { error }, error ? 401 : 200);
});

route("auth.security", rolesRequired("admin")(async (c) => {
  const u = c.user;
  const pending = !!u.mfa_secret && !u.mfa_enabled;
  if (c.method === "POST") {
    const act = c.form.get("action");
    const pwOk = await checkPasswordHash(u.password_hash, c.form.get("password", ""));
    const code = c.form.get("code", "").trim();
    if (act === "begin" && pwOk) {
      await c.ex("UPDATE users SET mfa_secret = ?, mfa_enabled = 0 WHERE id = ?", [randomBase32(), u.id]);
      c.flash("Scan the QR code, then enter a code to activate.", "success");
    } else if (act === "confirm" && pending && (await totpVerify(u.mfa_secret, code, 1))) {
      await c.ex("UPDATE users SET mfa_enabled = 1 WHERE id = ?", [u.id]);
      c.setSession({ mfa_ok: true });
      await c.audit("mfa.enable", "user", u.id);
      c.flash("MFA is now required at sign-in.", "success");
    } else if (act === "disable" && u.mfa_enabled && pwOk && (await totpVerify(u.mfa_secret, code, 1))) {
      await c.ex("UPDATE users SET mfa_enabled = 0, mfa_secret = NULL WHERE id = ?", [u.id]);
      await c.audit("mfa.disable", "user", u.id);
      c.flash("MFA disabled.", "success");
    } else if (act === "cancel" && pending) {
      await c.ex("UPDATE users SET mfa_secret = NULL WHERE id = ?", [u.id]);
    } else {
      await c.audit("mfa.change", "user", u.id, "denied");
      c.flash("Check your password and code and try again.", "error");
    }
    return c.redirect(urlFor("auth.security"));
  }
  return c.render("auth/security.html", { pending, secret: pending ? u.mfa_secret : null });
}));

route("auth.mfa_qr", rolesRequired("admin")(async (c) => {
  const u = c.user;
  if (!(u.mfa_secret && !u.mfa_enabled)) abort(404);
  const png = await qrPng(provisioningUri(u.mfa_secret, u.email, "IChemC Demo"), 10, 4); // qrcode.make defaults
  return sendFile(png, { mimetype: "image/png", maxAge: 0 });
}));

// ---------- password reset ----------
route("auth.forgot", async (c) => {
  let sent = false;
  if (c.method === "POST") {
    const email = pcut(c.form.get("email", "").trim(), 120);
    sent = true; // identical public response whether or not the account exists
    const u = await c.q1("SELECT * FROM users WHERE email = ? AND active = 1", [email]);
    if (u && !(await throttled(c, email, "reset"))) {
      await recordFail(c, email, "reset");
      const tok = tokenUrlsafe(32);
      await c.ex("INSERT INTO password_resets (user_id, token_hash, expires_at, created_at) VALUES (?,?,?,?)",
        [u.id, await sha256Hex(tok), iso(addMinutes(utcnow(), 30)), nowIso()]);
      await c.notify(u.id, "password_reset", "Password reset link (simulated email)",
        `Open this link within 30 minutes to choose a new password: ${urlFor("auth.reset", { token: tok })}\nIf you did not ask for this, ignore it.`);
      await c.audit("auth.reset_request", "user", u.id, "ok", "", u.id);
    }
  }
  return c.render("auth/forgot.html", { sent });
});

route("auth.reset", async (c, p) => {
  const token: string = p.token;
  const r = await c.q1("SELECT * FROM password_resets WHERE token_hash = ? AND used_at IS NULL AND expires_at > ?", [await sha256Hex(token), nowIso()]);
  if (!r) return c.render("auth/reset.html", { valid: false, error: null }, 400);
  let error: string | null = null;
  if (c.method === "POST") {
    const pw = c.form.get("password", "");
    error = checkPasswordPolicy(pw) || (pw === c.form.get("password2") ? null : "Passwords do not match.");
    if (!error) {
      await c.batch([
        ["UPDATE users SET password_hash = ?, updated_at = ? WHERE id = ?", [await generatePasswordHash(pw), nowIso(), r.user_id]],
        ["UPDATE password_resets SET used_at = ? WHERE user_id = ? AND used_at IS NULL", [nowIso(), r.user_id]],
      ]);
      await c.audit("auth.reset_done", "user", r.user_id, "ok", "", r.user_id);
      c.flash("Password changed. Sign in with the new password.", "success");
      return c.redirect(urlFor("auth.login"));
    }
  }
  return c.render("auth/reset.html", { valid: true, error, token }, error ? 400 : 200);
});

// ---------- demo persona switch: a fresh session in the visitor's own isolated sandbox (services/sandbox.ts) ----------
route("auth.demo_switch", async (c) => {
  if (!demoEnabled(c)) abort(404);
  const pid = c.form.get("persona", "");
  if (pid === "anonymous") {
    const box = keptSandbox(c);
    c.clearSession();
    if (box) c.setSession(box);
    c.flash("Viewing as a visitor.", "success");
    return c.redirect(urlFor("public.home"));
  }
  if (!isDigit(pid)) abort(400);
  const box = await claimSandbox(c);
  if (!box) {
    c.flash("Too many new demo sessions from your network. Wait 10 minutes and try again.", "error");
    return c.redirect(urlFor("public.home"));
  }
  c.clearSession(); // never carry a real account's session into the demo
  c.setSession(box);
  useSandbox(c, true);
  const u = await c.q1("SELECT * FROM users WHERE id = ? AND is_seeded_persona = 1 AND active = 1", [pid]);
  if (!u) { c.clearSession(); abort(400); }
  startSession(c, u, true, true);
  await c.audit("demo.switch", "user", u.id, "ok", "DEMO persona switch (bypasses password/MFA)", u.id);
  c.flash(`DEMO switch: now acting as ${u.display_name}. This bypasses normal login.`, "success");
  return c.redirect(urlFor("auth.dashboard"));
});

// ---------- dashboard / profile / inbox ----------
route("auth.dashboard", loginRequired(async (c) => {
  const uid = c.user.id;
  const isAdmin = c.roles.has("admin");
  const stmts: [string, any[]][] = [
    [`SELECT r.*, e.title AS etitle, e.slug, e.start_at, f.label AS fee_label,
      (SELECT id FROM payments p WHERE p.registration_id = r.id AND p.state = 'succeeded') AS paid_id,
      (SELECT 1 FROM attendance a WHERE a.registration_id = r.id) AS attended
      FROM registrations r JOIN events e ON e.id = r.event_id JOIN fee_categories f ON f.id = r.fee_category_id WHERE r.user_id = ? ORDER BY r.id DESC`, [uid]],
    ["SELECT id, title, state, kind, updated_at FROM submissions WHERE owner_id = ? ORDER BY id DESC", [uid]],
    ["SELECT p.* FROM payments p JOIN registrations r ON r.id = p.registration_id WHERE r.user_id = ? ORDER BY p.id DESC", [uid]],
    [`SELECT c.*, e.title AS etitle FROM certificates c JOIN registrations r ON r.id = c.registration_id JOIN events e ON e.id = r.event_id
      WHERE r.user_id = ? AND c.revoked_at IS NULL`, [uid]],
    [`SELECT ra.id, ra.state, ra.due_at, s.title FROM review_assignments ra JOIN submissions s ON s.id = ra.submission_id
      WHERE ra.reviewer_id = ? AND ra.state IN ('invited','accepted') ORDER BY ra.due_at`, [uid]],
    ["SELECT * FROM notifications WHERE user_id = ? ORDER BY id DESC LIMIT 5", [uid]],
    ["SELECT COUNT(*) AS n FROM notifications WHERE user_id = ? AND read_at IS NULL", [uid]],
    ["SELECT COUNT(*) AS n FROM submissions WHERE state IN ('submitted','revised','under_review')", []],
    ["SELECT COUNT(*) AS n FROM refunds WHERE state = 'requested'", []],
    ["SELECT COUNT(*) AS n FROM enquiries WHERE state = 'new'", []],
  ];
  const [regs, subs, pays, certs, reviews, notes, unread, queue, refunds, enquiries] = (await c.batch(stmts)).map((r) => r.results as any[]);
  const staff = c.roles.has("editor") || isAdmin
    ? { queue: queue[0].n, refunds: isAdmin ? refunds[0].n : null, enquiries: isAdmin ? enquiries[0].n : null } : null;
  return c.render("dashboard.html", { regs, subs, pays, certs, reviews, notes, unread: unread[0].n, staff });
}));

route("auth.profile", loginRequired(async (c) => {
  const errors: Record<string, string> = {};
  if (c.method === "POST") {
    const f = c.form;
    const name = f.get("display_name", "").trim(), aff = f.get("affiliation", "").trim();
    if (!(plen(name) >= 2 && plen(name) <= 80)) errors.display_name = "Name must be 2 to 80 characters.";
    if (plen(aff) > 120) errors.affiliation = "Affiliation is too long.";
    if (f.get("new_password")) {
      if (!(await checkPasswordHash(c.user.password_hash, f.get("current_password", "")))) errors.current_password = "Current password is incorrect.";
      else {
        const msg = checkPasswordPolicy(f.get("new_password"));
        if (msg) errors.new_password = msg;
      }
    }
    if (!Object.keys(errors).length) {
      const stmts: [string, any[]][] = [["UPDATE users SET display_name = ?, affiliation = ?, updated_at = ? WHERE id = ?", [name, aff, nowIso(), c.user.id]]];
      if (f.get("new_password")) stmts.push(["UPDATE users SET password_hash = ? WHERE id = ?", [await generatePasswordHash(f.get("new_password")), c.user.id]]);
      await c.batch(stmts);
      if (f.get("new_password")) await c.audit("auth.password_change", "user", c.user.id);
      await c.audit("profile.update", "user", c.user.id);
      c.flash("Profile saved.", "success");
      return c.redirect(urlFor("auth.profile"));
    }
  }
  const bad = Object.keys(errors).length > 0;
  return c.render("profile.html", { errors, f: c.method === "POST" ? c.form : c.user }, bad ? 400 : 200);
}));

route("auth.inbox", loginRequired(async (c) =>
  c.render("inbox.html", { items: await c.q("SELECT * FROM notifications WHERE user_id = ? ORDER BY id DESC LIMIT 200", [c.user.id]) })));

route("auth.inbox_item", loginRequired(async (c, p) => {
  const n = await c.q1("SELECT * FROM notifications WHERE id = ? AND user_id = ?", [p.nid, c.user.id]);
  if (!n) abort(404);
  return c.render("inbox_item.html", { n });
}));

route("auth.mark_read", loginRequired(async (c, p) => {
  const r = await c.ex("UPDATE notifications SET read_at = ? WHERE id = ? AND user_id = ? AND read_at IS NULL", [nowIso(), p.nid, c.user.id]);
  if (r.changes === 0 && !(await c.q1("SELECT 1 FROM notifications WHERE id = ? AND user_id = ?", [p.nid, c.user.id]))) abort(404);
  return c.redirect(urlFor("auth.inbox_item", { nid: p.nid }));
}));
