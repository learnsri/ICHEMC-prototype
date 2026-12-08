"""Scheduled-reminder candidates, generated on demand (admin action or CLI) with dedupe keys."""
from datetime import timedelta

from ..db import notify, q
from ..util import fmt_dt, iso, now_iso, utcnow


def run_reminders():
    now = utcnow()
    created = 0
    for r in q("""SELECT r.id, r.user_id, e.title, e.start_at FROM registrations r JOIN events e ON e.id = r.event_id
                  WHERE r.state = 'confirmed' AND e.start_at > ? AND e.start_at <= ?""", (iso(now), iso(now + timedelta(days=30)))):
        created += notify(r["user_id"], "reminder", f"Reminder: {r['title']}", f"The event starts {fmt_dt(r['start_at'])}. Bring your QR ticket.", dedupe=f"reminder:event:{r['id']}")
    for a in q("""SELECT ra.id, ra.reviewer_id, ra.due_at, s.title FROM review_assignments ra JOIN submissions s ON s.id = ra.submission_id
                  WHERE ra.state IN ('invited','accepted') AND ra.due_at > ? AND ra.due_at <= ?""", (iso(now), iso(now + timedelta(days=3)))):
        created += notify(a["reviewer_id"], "reminder", "Review due soon", f"Your review of “{a['title']}” is due {fmt_dt(a['due_at'])}.", dedupe=f"reminder:review:{a['id']}:{a['due_at']}")
    return created
