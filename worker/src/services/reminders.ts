// Port of services/reminders.py: scheduled-reminder candidates generated on demand, deduped by key.
import type { Ctx } from "../core/app";
import { addDays, fmtDt, iso, nowIso, utcnow } from "../core/util";

export async function runReminders(c: Ctx): Promise<number> {
  const now = utcnow();
  const [ev, rv] = await c.batch([
    [`SELECT r.id, r.user_id, e.title, e.start_at FROM registrations r JOIN events e ON e.id = r.event_id
      WHERE r.state = 'confirmed' AND e.start_at > ? AND e.start_at <= ?`, [iso(now), iso(addDays(now, 30))]],
    [`SELECT ra.id, ra.reviewer_id, ra.due_at, s.title FROM review_assignments ra JOIN submissions s ON s.id = ra.submission_id
      WHERE ra.state IN ('invited','accepted') AND ra.due_at > ? AND ra.due_at <= ?`, [iso(now), iso(addDays(now, 3))]],
  ]);
  // One batch instead of one notify() per row (D1 query limit); ON CONFLICT(dedupe_key) == notify()'s dedupe -> False.
  const sql = "INSERT INTO notifications (user_id, enquiry_id, kind, subject, body, created_at, dedupe_key) VALUES (?,?,?,?,?,?,?) ON CONFLICT(dedupe_key) DO NOTHING";
  const t = nowIso();
  const stmts: [string, any[]][] = [
    ...(ev.results as any[]).map((r): [string, any[]] => [sql, [r.user_id, null, "reminder", `Reminder: ${r.title}`,
      `The event starts ${fmtDt(r.start_at)}. Bring your QR ticket.`, t, `reminder:event:${r.id}`]]),
    ...(rv.results as any[]).map((a): [string, any[]] => [sql, [a.reviewer_id, null, "reminder", "Review due soon",
      `Your review of “${a.title}” is due ${fmtDt(a.due_at)}.`, t, `reminder:review:${a.id}:${a.due_at}`]]),
  ];
  const res = await c.batch(stmts);
  return res.reduce((n, r) => n + Number(r.meta.changes), 0);
}
