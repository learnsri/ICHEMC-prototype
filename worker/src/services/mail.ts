// Port of services/mail.py. SIMULATED EMAIL: messages are only written to the notifications table (in-app inbox).
// The reference also writes link_path, a column the schema does not have; it is accepted and ignored here.
import type { Ctx } from "../core/app";
import { nowIso } from "../core/util";

type Opts = { userId?: any; enquiryId?: any; linkPath?: string | null; dedupeKey?: string | null };

/** Returns the new notification id, or null when `dedupeKey` was already delivered. */
export async function send(c: Ctx, kind: string, subject: string, body: string, o: Opts = {}) {
  const userId = o.userId ?? null, enquiryId = o.enquiryId ?? null;
  if ((userId === null) === (enquiryId === null)) throw new Error("exactly one recipient association is required");
  const r = await c.ex("INSERT OR IGNORE INTO notifications(user_id, enquiry_id, kind, subject, body, created_at, dedupe_key) VALUES (?,?,?,?,?,?,?)",
    [userId, enquiryId, kind, subject.slice(0, 200), body, nowIso(), o.dedupeKey ?? null]);
  return r.changes ? r.lastrowid : null;
}

export async function sendToRole(c: Ctx, role: string, kind: string, subject: string, body: string, linkPath: string | null = null) {
  for (const row of await c.q("SELECT u.id FROM users u JOIN user_roles r ON r.user_id=u.id WHERE r.role=? AND u.active=1", [role]))
    await send(c, kind, subject, body, { userId: row.id, linkPath });
}
