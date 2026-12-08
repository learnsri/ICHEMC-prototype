// Port of ichemc/events.py: registration, mock checkout, receipts, refunds, tickets, check-in, attendance, certificates.
import { abort, Ctx, route, urlFor } from "../core/app";
import { loginRequired, rolesRequired } from "../core/auth";
import { tokenUrlsafe } from "../core/util";
import * as commerce from "../services/commerce";
import { Conflict } from "../services/commerce";
import * as pdfs from "../services/pdfs";
import { pdfResponse } from "./public";

const admin = rolesRequired("admin");

async function ownReg(c: Ctx, rid: any, adminRead = true) {
  const r = await c.q1(`SELECT r.*, e.title AS etitle, e.slug AS eslug, e.start_at, e.venue, e.end_at, f.label AS fee_label FROM registrations r
              JOIN events e ON e.id = r.event_id JOIN fee_categories f ON f.id = r.fee_category_id WHERE r.id = ?`, [rid]);
  if (!r || !(r.user_id === c.user.id || (adminRead && c.roles.has("admin")))) abort(404);
  return r;
}

async function ownPayment(c: Ctx, pid: any, ownerOnly = false): Promise<[any, any]> {
  const p = await c.q1("SELECT * FROM payments WHERE id = ?", [pid]);
  if (!p) abort(404);
  return [p, await ownReg(c, p.registration_id, !ownerOnly)];
}

/** Flask rolled back here; every Conflict in commerce is raised before its writes, so nothing needs undoing. */
function conflict(c: Ctx, msg: string, to: string) {
  c.flash(msg, "error");
  return c.redirect(to);
}

/** Run fn; a commerce.Conflict becomes flash + redirect, anything else propagates. */
async function guarded(c: Ctx, to: string, fn: () => Promise<any>): Promise<Response | null> {
  try { await fn(); return null; }
  catch (e) { if (e instanceof Conflict) return conflict(c, e.message, to); throw e; }
}

route("events.register", loginRequired(async (c, p) => {
  const e = await c.q1("SELECT * FROM events WHERE id = ? AND published = 1", [p.eid]);
  if (!e) abort(404);
  const fees = await c.q("SELECT * FROM fee_categories WHERE event_id = ? AND active = 1 ORDER BY amount_minor", [p.eid]);
  const existing = await c.q1("SELECT id FROM registrations WHERE event_id = ? AND user_id = ?", [p.eid, c.user.id]);
  let errors: Record<string, string> = {};
  const f = c.form;
  if (c.method === "POST") {
    const [rid, errs] = await commerce.register(c, e, c.user, f.get("fee_id", ""), f.get("member_number", ""), f.get("student") === "on");
    if (rid) {
      c.flash("Registration saved. Complete the mock payment to confirm your place.", "success");
      return c.redirect(urlFor("events.registration", { rid }));
    }
    errors = errs;
  }
  return c.render("register.html", { e, fees, errors, f, existing }, Object.keys(errors).length ? 400 : 200);
}));

route("events.registration", loginRequired(async (c, p) => {
  const rid = p.rid;
  const r = await ownReg(c, rid);
  const pays = await c.q("SELECT * FROM payments WHERE registration_id = ? ORDER BY id DESC", [rid]);
  const paid = pays.find((x) => x.state === "succeeded") ?? null;
  const owner = r.user_id === c.user.id;
  const [refund, att, cert] = await c.batch([
    ["SELECT * FROM refunds WHERE payment_id = ? ORDER BY id DESC", [paid ? paid.id : null]],
    ["SELECT * FROM attendance WHERE registration_id = ?", [rid]],
    ["SELECT * FROM certificates WHERE registration_id = ? AND revoked_at IS NULL", [rid]],
  ]);
  return c.render("registration.html", {
    r, pays, paid, refund: paid ? (refund.results[0] ?? null) : null, token: owner ? await commerce.tokenFor(c, rid) : null,
    att: att.results[0] ?? null, cert: cert.results[0] ?? null, attempt_key: tokenUrlsafe(12), owner,
    can_cert: await commerce.eligibleCertificate(c, rid),
  });
}));

const PAY_MSGS: Record<string, string> = {
  succeeded: "Mock payment succeeded. Receipt and ticket are ready.", failed: "Mock payment failed. Nothing was charged; you can retry.",
  cancelled: "Mock payment cancelled. You can retry.", pending: "Mock payment is pending. Resolve it below to continue.",
};

route("events.checkout", loginRequired(async (c, p) => {
  const r = await ownReg(c, p.rid, false);
  const to = urlFor("events.registration", { rid: p.rid });
  let pay: any;
  const err = await guarded(c, to, async () => { pay = await commerce.checkout(c, r, c.form.get("scenario", ""), c.form.get("attempt_key", "")); });
  if (err) return err;
  c.flash(PAY_MSGS[pay.state], ["succeeded", "pending"].includes(pay.state) ? "success" : "error");
  return c.redirect(to);
}));

route("events.cancel", loginRequired(async (c, p) => {
  const r = await ownReg(c, p.rid, false);
  if (r.state !== "pending_payment" || await c.q1("SELECT 1 FROM payments WHERE registration_id = ? AND state = 'pending'", [p.rid]))
    return conflict(c, "Only an unpaid registration with no pending payment can be cancelled.", urlFor("events.registration", { rid: p.rid }));
  await c.ex("UPDATE registrations SET state = 'cancelled' WHERE id = ?", [p.rid]);
  await c.audit("registration.cancel", "registration", p.rid);
  c.flash("Registration cancelled.", "success");
  return c.redirect(urlFor("auth.dashboard"));
}));

route("events.resolve", loginRequired(async (c, p) => {
  const [, r] = await ownPayment(c, p.pid);
  const to = urlFor("events.registration", { rid: r.id });
  const outcome = ({ success: "succeeded", failure: "failed", cancel: "cancelled" } as Record<string, string>)[c.form.get("outcome", "")];
  const err = await guarded(c, to, async () => {
    if (!outcome) throw new Conflict("Choose an outcome.");
    await commerce.settle(c, p.pid, outcome);
  });
  if (err) return err;
  c.flash("Pending mock payment resolved: " + outcome + ".", "success");
  return c.redirect(to);
}));

route("events.receipt", loginRequired(async (c, p) => {
  const [pay, r] = await ownPayment(c, p.pid);
  if (pay.state !== "succeeded") abort(404);
  const owner = await c.q1("SELECT * FROM users WHERE id = ?", [r.user_id]);
  return pdfResponse(await pdfs.receipt(c, pay, r, { title: r.etitle }, owner), `receipt-${pay.receipt_number}.pdf`);
}));

route("events.refund", loginRequired(async (c, p) => {
  const [pay, r] = await ownPayment(c, p.pid, true);
  const to = urlFor("events.registration", { rid: r.id });
  const err = await guarded(c, to, () => commerce.requestRefund(c, pay, c.user, c.form.get("reason", "")));
  if (err) return err;
  c.flash("Refund requested. An administrator will review it.", "success");
  return c.redirect(to);
}));

route("events.ticket", loginRequired(async (c, p) => {
  const r = await ownReg(c, p.rid, false);
  const token = await commerce.tokenFor(c, p.rid);
  if (!token || r.state !== "confirmed") abort(404);
  const owner = await c.q1("SELECT * FROM users WHERE id = ?", [r.user_id]);
  return pdfResponse(await pdfs.ticket(c, r, { title: r.etitle, start_at: r.start_at, venue: r.venue }, owner, await commerce.qrPng(token!)), `ticket-${p.rid}.pdf`);
}));

route("events.qr", loginRequired(async (c, p) => {
  await ownReg(c, p.rid, false);
  const token = await commerce.tokenFor(c, p.rid);
  if (!token) abort(404);
  return new Response(await commerce.qrPng(token!), { headers: { "Content-Type": "image/png" } });
}));

route("events.certificate", loginRequired(async (c, p) => {
  const r = await ownReg(c, p.rid, false);
  const cert = await commerce.getOrIssueCertificate(c, p.rid);
  if (!cert) abort(403); // not attended, refunded or revoked
  const owner = await c.q1("SELECT * FROM users WHERE id = ?", [r.user_id]);
  return pdfResponse(await pdfs.certificate(c, cert, r, { title: r.etitle, start_at: r.start_at, venue: r.venue }, owner), `certificate-${cert.verification_code}.pdf`);
}));

// ---------- staff ----------
const publishedEvents = (c: Ctx) => c.q("SELECT id, title FROM events WHERE published = 1 ORDER BY start_at");

route("events.checkin_page", admin(async (c) => c.render("admin/checkin.html", { events: await publishedEvents(c), result: null })));

const sortKeys = (o: Record<string, any>) => Object.fromEntries(Object.entries(o).sort(([a], [b]) => (a < b ? -1 : 1))); // Flask jsonify sort_keys

route("events.checkin_validate", admin(async (c) => {
  const ct = (c.header("content-type") || "").split(";")[0].trim().toLowerCase();
  const isJson = ct === "application/json" || (ct.startsWith("application/") && ct.endsWith("+json"));
  const j = c.json && typeof c.json === "object" && !Array.isArray(c.json) ? c.json : {};
  const res = await commerce.checkIn(c, c.form.get("token") || (j.token ?? ""), c.form.get("event_id") || (j.event_id ?? ""), c.user);
  if (c.header("X-Requested-With") === "fetch" || isJson) return c.jsonify(sortKeys(res)); // denials are business outcomes, not HTTP errors
  return c.render("admin/checkin.html", { events: await publishedEvents(c), result: res, sel: c.form.get("event_id") ?? null });
}));

route("events.attendance", admin(async (c) => c.render("admin/attendance.html", {
  rows: await c.q(`SELECT a.*, u.display_name, e.title AS etitle, s.display_name AS staff FROM attendance a JOIN registrations r ON r.id = a.registration_id
                JOIN users u ON u.id = r.user_id JOIN events e ON e.id = r.event_id JOIN users s ON s.id = a.checked_in_by ORDER BY a.checked_in_at DESC LIMIT 300`),
})));

route("events.payments_ledger", admin(async (c) => {
  const [rows, tot] = await c.batch([
    [`SELECT p.*, u.display_name, e.title AS etitle FROM payments p JOIN registrations r ON r.id = p.registration_id
      JOIN users u ON u.id = r.user_id JOIN events e ON e.id = r.event_id ORDER BY p.id DESC LIMIT 500`, []],
    [`SELECT COALESCE(SUM(CASE WHEN state='succeeded' THEN amount_minor END),0) AS paid,
      COALESCE((SELECT SUM(amount_minor) FROM refunds WHERE state='approved'),0) AS refunded FROM payments`, []],
  ]);
  const t = tot.results[0] as any;
  return c.render("admin/payments.html", { rows: rows.results, paid: t.paid, refunded: t.refunded, net: t.paid - t.refunded });
}));

route("events.refunds", admin(async (c) => c.render("admin/refunds.html", {
  rows: await c.q(`SELECT rf.*, p.receipt_number, p.currency, u.display_name, e.title AS etitle FROM refunds rf JOIN payments p ON p.id = rf.payment_id
                JOIN registrations r ON r.id = p.registration_id JOIN users u ON u.id = rf.requested_by JOIN events e ON e.id = r.event_id ORDER BY rf.id DESC`),
})));

route("events.refund_decide", admin(async (c, p) => {
  if (!(await c.q1("SELECT 1 FROM refunds WHERE id = ?", [p.rfid]))) abort(404);
  const to = urlFor("events.refunds");
  const err = await guarded(c, to, () => commerce.decideRefund(c, p.rfid, c.form.get("decision") === "approve", c.user));
  if (err) return err;
  c.flash("Refund decision recorded.", "success");
  return c.redirect(to);
}));
