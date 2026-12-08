// Port of services/commerce.py: registration pricing, mock payments, refunds, tickets, check-in, certificates.
import type { Ctx } from "../core/app";
import { isIntegrityError } from "../core/app";
import { qrPng as qr } from "../core/qr";
import { b64url, fmtDt, hmacSha256, money, nowIso, sha256Hex, tokenHex } from "../core/util";

export const SCENARIOS: Record<string, string> = { success: "succeeded", failure: "failed", cancel: "cancelled", pending: "pending" };

/** Invalid state transition; message is user-safe. */
export class Conflict extends Error {}

const plen = (s: string) => [...s].length; // Python len() counts code points

// ---------- registration ----------
export async function checkMembership(c: Ctx, memberNumber: any, email: string): Promise<[any, string | null]> {
  const m = await c.q1("SELECT * FROM memberships WHERE member_number = ? COLLATE NOCASE", [String(memberNumber || "").trim()]);
  if (!m || m.email.toLowerCase() !== email.toLowerCase()) return [null, "Membership number not found for your account email."];
  if (!m.active || m.valid_until < nowIso().slice(0, 10)) return [null, "Membership has expired or is inactive, so the member rate cannot be applied."];
  return [m, null];
}

/** Returns [registrationId, errors]. Price is always read from the fee category, never from the browser. */
export async function register(c: Ctx, event: any, user: any, feeId: any, memberNumber: any, studentConfirmed: boolean): Promise<[number | null, Record<string, string>]> {
  const errors: Record<string, string> = {};
  const now = nowIso();
  if (!event.published || event.archived) errors.event = "This event is not open for registration.";
  else if (!(event.registration_open_at <= now && now <= event.registration_close_at)) errors.event = "Registration is not open for this event.";
  const fee = /^\d+$/.test(String(feeId)) ? await c.q1("SELECT * FROM fee_categories WHERE id = ? AND event_id = ? AND active = 1", [feeId, event.id]) : null;
  if (!fee) errors.fee = "Choose a valid fee category for this event.";
  let member: any = null;
  if (fee && fee.requires_membership) {
    const [m, msg] = await checkMembership(c, memberNumber, user.email);
    member = m;
    if (msg) errors.member_number = msg;
  }
  if (fee && fee.requires_student_confirmation && !studentConfirmed) errors.student = "Confirm that you are a registered student.";
  if (await c.q1("SELECT 1 FROM registrations WHERE event_id = ? AND user_id = ?", [event.id, user.id])) errors.event = "You already have a registration for this event.";
  if (Object.keys(errors).length) return [null, errors];
  const t = nowIso();
  const rid = (await c.ex(`INSERT INTO registrations (event_id, user_id, fee_category_id, member_id, student_confirmed, amount_minor_snapshot, currency, state, created_at, updated_at)
                VALUES (?,?,?,?,?,?,?,'pending_payment',?,?)`,
    [event.id, user.id, fee.id, member ? member.id : null, studentConfirmed ? 1 : 0, fee.amount_minor, fee.currency, t, t])).lastrowid;
  await c.audit("registration.create", "registration", rid, "ok", `${event.slug} fee=${fee.label}`);
  await c.notify(user.id, "registration", `Registration received: ${event.title}`,
    `Your registration is pending payment of ${money(fee.amount_minor, fee.currency)}. Complete the MOCK checkout to confirm.`);
  return [rid, {}];
}

// ---------- payments ----------
/** Idempotent mock checkout. Returns payment row. */
export async function checkout(c: Ctx, reg: any, scenario: string, attemptKey: string) {
  if (!(scenario in SCENARIOS)) throw new Conflict("Unknown payment scenario.");
  if (!attemptKey || plen(attemptKey) > 80) throw new Conflict("Missing attempt key; reload the checkout page.");
  const prior = await c.q1("SELECT * FROM payments WHERE attempt_key = ?", [attemptKey]);
  if (prior) {
    if (prior.registration_id === reg.id) return prior;
    throw new Conflict("That attempt belongs to a different registration.");
  }
  const done = await c.q1("SELECT * FROM payments WHERE registration_id = ? AND state = 'succeeded'", [reg.id]);
  if (done) return done;
  if (reg.state !== "pending_payment") throw new Conflict("This registration cannot be paid in its current state.");
  const pend = await c.q1("SELECT * FROM payments WHERE registration_id = ? AND state = 'pending'", [reg.id]);
  if (pend) return pend;
  const pid = (await c.ex("INSERT INTO payments (registration_id, attempt_key, amount_minor, currency, state, created_at) VALUES (?,?,?,?, 'pending', ?)",
    [reg.id, attemptKey, reg.amount_minor_snapshot, reg.currency, nowIso()])).lastrowid;
  await c.audit("payment.attempt", "payment", pid, "ok", `mock scenario=${scenario}`);
  // shortcut: settle() can only raise here on a concurrent double-settle race (Flask rolled the attempt back); D1 keeps the pending row.
  if (scenario !== "pending") await settle(c, pid, SCENARIOS[scenario]);
  return c.q1("SELECT * FROM payments WHERE id = ?", [pid]);
}

/** Resolve a pending payment exactly once. */
export async function settle(c: Ctx, paymentId: number, outcome: string) {
  const pay = await c.q1("SELECT * FROM payments WHERE id = ?", [paymentId]);
  if (!["succeeded", "failed", "cancelled"].includes(outcome) || !pay) throw new Conflict("Invalid payment outcome.");
  if (outcome === "succeeded" && await c.q1("SELECT 1 FROM payments WHERE registration_id = ? AND state = 'succeeded'", [pay.registration_id]))
    throw new Conflict("This registration is already paid.");
  const receipt = outcome === "succeeded" ? `RCT-${String(paymentId).padStart(6, "0")}` : null;
  const n = (await c.ex("UPDATE payments SET state = ?, receipt_number = ?, completed_at = ? WHERE id = ? AND state = 'pending'",
    [outcome, receipt, nowIso(), paymentId])).changes;
  if (n !== 1) throw new Conflict("This payment has already been resolved.");
  const reg = await c.q1("SELECT r.*, e.title AS etitle FROM registrations r JOIN events e ON e.id = r.event_id WHERE r.id = ?", [pay.registration_id]);
  await c.audit("payment." + outcome, "payment", paymentId, "ok", "mock provider");
  if (outcome === "succeeded") {
    await c.ex("UPDATE registrations SET state = 'confirmed', updated_at = ? WHERE id = ?", [nowIso(), reg.id]);
    await issueTicket(c, reg.id);
    await c.notify(reg.user_id, "payment", `Payment received (MOCK): ${reg.etitle}`,
      `Receipt ${receipt} for ${money(pay.amount_minor, pay.currency)}. Your ticket is ready on the registration page.`);
  } else {
    await c.notify(reg.user_id, "payment", `Payment ${outcome} (MOCK): ${reg.etitle}`, "No money moved. You can retry the checkout from your registration page.");
  }
}

// ---------- refunds ----------
export async function refundedTotal(c: Ctx, paymentId: any): Promise<number> {
  return (await c.q1("SELECT COALESCE(SUM(amount_minor),0) AS t FROM refunds WHERE payment_id = ? AND state IN ('requested','approved')", [paymentId])).t;
}

export async function requestRefund(c: Ctx, pay: any, user: any, reason: any) {
  reason = String(reason || "").trim();
  if (!(3 <= plen(reason) && plen(reason) <= 500)) throw new Conflict("Give a reason of 3 to 500 characters.");
  if (pay.state !== "succeeded") throw new Conflict("Only a successful payment can be refunded.");
  const remaining = pay.amount_minor - (await refundedTotal(c, pay.id));
  if (remaining <= 0) throw new Conflict("A refund already exists for this payment.");
  const id = (await c.ex("INSERT INTO refunds (payment_id, requested_by, reason, amount_minor, state, created_at) VALUES (?,?,?,?, 'requested', ?)",
    [pay.id, user.id, reason, remaining, nowIso()])).lastrowid;
  await c.audit("refund.request", "refund", id, "ok", `payment ${pay.id}`);
  return id;
}

export async function decideRefund(c: Ctx, refundId: any, approve: boolean, admin: any) {
  const rf = await c.q1("SELECT * FROM refunds WHERE id = ?", [refundId]);
  if (!rf) throw new Conflict("Refund not found.");
  const pay = await c.q1("SELECT * FROM payments WHERE id = ?", [rf.payment_id]);
  if (approve) {
    const other = (await c.q1("SELECT COALESCE(SUM(amount_minor),0) AS t FROM refunds WHERE payment_id = ? AND state = 'approved'", [pay.id])).t;
    if (other + rf.amount_minor > pay.amount_minor) throw new Conflict("Refund would exceed the amount paid.");
  }
  const n = (await c.ex("UPDATE refunds SET state = ?, decided_by = ?, decided_at = ? WHERE id = ? AND state = 'requested'",
    [approve ? "approved" : "rejected", admin.id, nowIso(), refundId])).changes;
  if (n !== 1) throw new Conflict("This refund has already been decided.");
  const reg = await c.q1("SELECT * FROM registrations WHERE id = ?", [pay.registration_id]);
  if (approve) {
    const t = nowIso();
    await c.batch([
      ["UPDATE registrations SET state = 'refunded', updated_at = ? WHERE id = ?", [t, reg.id]],
      ["UPDATE tickets SET active = 0 WHERE registration_id = ?", [reg.id]],
      ["UPDATE certificates SET revoked_at = ? WHERE registration_id = ? AND revoked_at IS NULL", [t, reg.id]],
    ]);
  }
  await c.audit("refund." + (approve ? "approved" : "rejected"), "refund", refundId, "ok", `payment ${pay.id}`);
  await c.notify(reg.user_id, "refund", `Refund ${approve ? "approved" : "rejected"} (MOCK)`,
    `Your refund request of ${money(rf.amount_minor, pay.currency)} was ${approve ? "approved; ticket and certificate are no longer valid" : "rejected"}.`);
}

// ---------- tickets ----------
export async function ticketToken(c: Ctx | null, regId: any, nonce: string, secret: string | null = null) {
  const mac = (await hmacSha256(secret || c!.env.SECRET_KEY, `ticket|${regId}|${nonce}`)).slice(0, 24);
  return "ICT-" + b64url(mac);
}
export const tokenHash = (token: string) => sha256Hex(token);

export async function issueTicket(c: Ctx, regId: any) {
  if (await c.q1("SELECT 1 FROM tickets WHERE registration_id = ?", [regId])) {
    await c.ex("UPDATE tickets SET active = 1 WHERE registration_id = ?", [regId]);
    return;
  }
  const nonce = tokenHex(8);
  await c.ex("INSERT INTO tickets (registration_id, token_hash, nonce, active, created_at) VALUES (?,?,?,1,?)",
    [regId, await tokenHash(await ticketToken(c, regId, nonce)), nonce, nowIso()]);
}

export async function tokenFor(c: Ctx, regId: any) {
  const t = await c.q1("SELECT * FROM tickets WHERE registration_id = ? AND active = 1", [regId]);
  return t ? ticketToken(c, regId, t.nonce) : null;
}

/** qrcode.make(token, box_size=8, border=3) */
export const qrPng = (token: string) => qr(token, 8, 3);

// ---------- check-in ----------
/** Single validator for camera, image and manual input. status in ok|already|denied|invalid. */
export async function checkIn(c: Ctx, token: any, eventId: any, staff: any): Promise<Record<string, any>> {
  token = [...String(token || "").trim()].slice(0, 100).join("");
  const t = token ? await c.q1("SELECT * FROM tickets WHERE token_hash = ?", [await tokenHash(token)]) : null;
  if (!t) {
    await c.audit("checkin.invalid", "ticket", null, "denied", "unknown token");
    return { status: "invalid", message: "Invalid ticket code." };
  }
  const reg = await c.q1(`SELECT r.*, u.display_name, e.title AS etitle FROM registrations r JOIN users u ON u.id = r.user_id JOIN events e ON e.id = r.event_id WHERE r.id = ?`, [t.registration_id]);
  const base = { attendee: reg.display_name, event: reg.etitle };
  if (String(reg.event_id) !== String(eventId)) {
    await c.audit("checkin.wrong_event", "registration", reg.id, "denied");
    return { status: "denied", message: "This ticket is for a different event.", ...base };
  }
  if (!t.active || reg.state === "refunded") {
    await c.audit("checkin.refunded", "registration", reg.id, "denied");
    return { status: "denied", message: "Ticket is no longer valid (refunded).", ...base };
  }
  if (reg.state !== "confirmed") {
    await c.audit("checkin.unpaid", "registration", reg.id, "denied");
    return { status: "denied", message: "Registration is not paid/confirmed.", ...base };
  }
  let first: boolean;
  try {
    await c.ex("INSERT INTO attendance (registration_id, checked_in_by, checked_in_at) VALUES (?,?,?)", [reg.id, staff.id, nowIso()]);
    await c.audit("checkin.ok", "registration", reg.id);
    first = true;
  } catch (e) {
    if (!isIntegrityError(e)) throw e;
    first = false;
  }
  const at = (await c.q1("SELECT checked_in_at FROM attendance WHERE registration_id = ?", [reg.id])).checked_in_at;
  return { status: first ? "ok" : "already", message: first ? "Checked in." : "Already checked in.", checked_in_at: at, at_display: fmtDt(at), ...base };
}

// ---------- certificates ----------
export async function eligibleCertificate(c: Ctx, regId: any) {
  return (await c.q1(`SELECT 1 FROM attendance a JOIN registrations r ON r.id = a.registration_id
                 WHERE a.registration_id = ? AND r.state = 'confirmed'`, [regId])) !== null;
}

export async function getOrIssueCertificate(c: Ctx, regId: any) {
  const cert = await c.q1("SELECT * FROM certificates WHERE registration_id = ?", [regId]);
  if (cert && cert.revoked_at) return null;
  if (!(await eligibleCertificate(c, regId))) return null;
  if (cert) return cert;
  const code = "CERT-" + tokenHex(5).toUpperCase();
  await c.ex("INSERT INTO certificates (registration_id, verification_code, issued_at) VALUES (?,?,?)", [regId, code, nowIso()]);
  await c.audit("certificate.issue", "registration", regId);
  return c.q1("SELECT * FROM certificates WHERE registration_id = ?", [regId]);
}
