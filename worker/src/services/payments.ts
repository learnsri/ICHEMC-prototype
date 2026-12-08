// Port of services/payments.py (MOCK payment adapter). Amounts always come from the registration's price snapshot.
// NOTE: unused by the Flask blueprints (events.py uses services/commerce). Its ticket INSERT omits tickets.nonce
// (NOT NULL in schema.sql), so settleSuccess fails exactly like the reference would; use commerce.ts for real flows.
import type { Ctx } from "../core/app";
import { nowIso, uuidHex } from "../core/util";
import { log } from "./audit";
import { send } from "./mail";
import { ticketHash, ticketToken } from "./tokens";

export const SCENARIOS: Record<string, string> = { success: "succeeded", failure: "failed", cancel: "cancelled", pending: "pending" };
export const RESOLVE: Record<string, string> = { success: "succeeded", failure: "failed", cancel: "cancelled" };
export class PaymentError extends Error {}

const rcpt = (id: number) => `RCPT-${String(id).padStart(6, "0")}`;

/** Mark paid: receipt number, confirm registration, issue ticket, notify. */
export async function settleSuccess(c: Ctx, payment: any, reg: any) {
  const now = nowIso();
  const raw = await ticketToken(c, reg.id, reg.user_id);
  await c.batch([
    ["UPDATE payments SET state='succeeded', receipt_number=?, completed_at=? WHERE id=?", [rcpt(payment.id), now, payment.id]],
    ["UPDATE registrations SET state='confirmed', updated_at=? WHERE id=?", [now, reg.id]],
    ["INSERT OR IGNORE INTO tickets(registration_id, token_hash, active, created_at) VALUES (?,?,1,?)", [reg.id, await ticketHash(raw), now]],
  ]);
  const ev = await c.q1("SELECT title FROM events WHERE id=?", [reg.event_id]);
  await send(c, "registration", `Registration confirmed: ${ev.title}`,
    `SIMULATED EMAIL. Your payment (MOCK) succeeded. Receipt ${rcpt(payment.id)}. Your QR ticket is ready.`,
    { userId: reg.user_id, linkPath: `/registrations/${reg.id}` });
}

/** Create one payment attempt. Replaying the same attemptKey returns the original attempt. */
export async function attempt(c: Ctx, reg: any, scenario: string, attemptKey: string | null = null): Promise<[any, boolean]> {
  if (!(scenario in SCENARIOS)) throw new PaymentError("Choose one of the listed mock outcomes.");
  attemptKey = attemptKey || uuidHex();
  const existing = await c.q1("SELECT * FROM payments WHERE attempt_key=?", [attemptKey]);
  if (existing) return [existing, false];
  reg = await c.q1("SELECT * FROM registrations WHERE id=?", [reg.id]);
  if (reg.state !== "pending_payment") throw new PaymentError("This registration is not awaiting payment.");
  if (await c.q1("SELECT 1 FROM payments WHERE registration_id=? AND state IN ('succeeded','pending')", [reg.id]))
    throw new PaymentError("A payment is already settled or pending for this registration.");
  const pid = (await c.ex("INSERT INTO payments(registration_id, attempt_key, amount_minor, currency, state, created_at) VALUES (?,?,?,?,'pending',?)",
    [reg.id, attemptKey, reg.amount_minor_snapshot, reg.currency, nowIso()])).lastrowid;
  const payment = await c.q1("SELECT * FROM payments WHERE id=?", [pid]);
  const outcome = SCENARIOS[scenario];
  if (outcome === "succeeded") await settleSuccess(c, payment, reg);
  else if (outcome === "failed" || outcome === "cancelled") await c.ex("UPDATE payments SET state=?, completed_at=? WHERE id=?", [outcome, nowIso(), pid]);
  await log(c, `payment.${outcome}`, "payment", pid, "ok", `MOCK payment attempt for registration ${reg.id}`);
  return [await c.q1("SELECT * FROM payments WHERE id=?", [pid]), true];
}

/** Resolve a pending attempt exactly once. */
export async function resolve(c: Ctx, paymentId: any, outcome: string) {
  if (!(outcome in RESOLVE)) throw new PaymentError("Unknown outcome.");
  const payment = await c.q1("SELECT * FROM payments WHERE id=?", [paymentId]);
  if (!payment || payment.state !== "pending") throw new PaymentError("Only a pending payment can be resolved, and only once.");
  const reg = await c.q1("SELECT * FROM registrations WHERE id=?", [payment.registration_id]);
  const newState = RESOLVE[outcome];
  if (newState === "succeeded") {
    if (await c.q1("SELECT 1 FROM payments WHERE registration_id=? AND state='succeeded'", [reg.id])) throw new PaymentError("Registration already has a settled payment.");
    await settleSuccess(c, payment, reg);
  } else await c.ex("UPDATE payments SET state=?, completed_at=? WHERE id=?", [newState, nowIso(), paymentId]);
  await log(c, `payment.resolve.${newState}`, "payment", paymentId, "ok", "MOCK pending payment resolved");
  return c.q1("SELECT * FROM payments WHERE id=?", [paymentId]);
}
