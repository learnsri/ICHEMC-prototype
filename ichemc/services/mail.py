"""SIMULATED EMAIL: messages are only written to the notifications table (in-app inbox)."""
from .. import db
from ..util import utcnow


def send(kind, subject, body, user_id=None, enquiry_id=None, link_path=None, dedupe_key=None):
    """Returns the new notification id, or None when `dedupe_key` was already delivered."""
    if (user_id is None) == (enquiry_id is None):
        raise ValueError("exactly one recipient association is required")
    cur = db.get_db().execute(
        "INSERT OR IGNORE INTO notifications(user_id, enquiry_id, kind, subject, body, link_path, created_at, dedupe_key) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (user_id, enquiry_id, kind, subject[:200], body, link_path, utcnow(), dedupe_key),
    )
    return cur.lastrowid if cur.rowcount else None


def send_to_role(role, kind, subject, body, link_path=None):
    for row in db.query(
        "SELECT u.id FROM users u JOIN user_roles r ON r.user_id=u.id WHERE r.role=? AND u.active=1", (role,)
    ):
        send(kind, subject, body, user_id=row["id"], link_path=link_path)
