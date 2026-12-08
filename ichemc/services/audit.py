"""Append-only audit trail (also enforced by DB triggers). Never pass secrets in `summary`."""
from flask import g, has_request_context

from .. import db
from ..util import utcnow


def log(action, entity_type, entity_id="", result="ok", summary="", actor_id=None):
    if actor_id is None and has_request_context():
        user = getattr(g, "user", None)
        actor_id = user.id if user else None
    return db.execute(
        "INSERT INTO audit_events(actor_id, action, entity_type, entity_id, result, summary, created_at) VALUES (?,?,?,?,?,?,?)",
        (actor_id, action, entity_type, str(entity_id), result, summary[:500], utcnow()),
    )
