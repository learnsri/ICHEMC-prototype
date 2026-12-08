"""SQLite access: per-request connection, parameterised helpers, audit and notifications."""
import sqlite3
from pathlib import Path

from flask import current_app, g, has_request_context

from .util import now_iso

SCHEMA_VERSION = 1


class Row(sqlite3.Row):
    def get(self, key, default=None):
        try:
            return self[key]
        except (IndexError, KeyError):
            return default


def connect(path):
    c = sqlite3.connect(path, timeout=10)
    c.row_factory = Row
    c.execute("PRAGMA foreign_keys = ON")
    return c


def get_db():
    if "db" not in g:
        g.db = connect(current_app.config["DATABASE"])
    return g.db


def close_db(exc=None):
    db = g.pop("db", None)
    if db is not None:
        if exc is not None:
            db.rollback()
        db.close()


def q(sql, args=()):
    return get_db().execute(sql, args).fetchall()


def q1(sql, args=()):
    return get_db().execute(sql, args).fetchone()


def ex(sql, args=()):
    return get_db().execute(sql, args)


def init_schema(db):
    db.executescript((Path(__file__).resolve().parent.parent / "schema.sql").read_text(encoding="utf-8"))
    db.execute("INSERT INTO schema_version VALUES (?, ?)", (SCHEMA_VERSION, now_iso()))


def audit(action, entity_type, entity_id=None, result="ok", summary="", actor=...):
    """Append an audit row on the current transaction. Never pass secrets in summary."""
    if actor is ...:
        actor = getattr(g, "user", None)
        actor = actor["id"] if actor else None
    get_db().execute(
        "INSERT INTO audit_events (actor_id, action, entity_type, entity_id, result, summary, created_at) VALUES (?,?,?,?,?,?,?)",
        (actor, action, entity_type, None if entity_id is None else str(entity_id), result, summary[:300], now_iso()))


def notify(user_id, kind, subject, body, enquiry_id=None, dedupe=None):
    """Write to the simulated outbox/inbox. Returns False if deduped."""
    try:
        get_db().execute(
            "INSERT INTO notifications (user_id, enquiry_id, kind, subject, body, created_at, dedupe_key) VALUES (?,?,?,?,?,?,?)",
            (user_id, enquiry_id, kind, subject, body, now_iso(), dedupe))
        return True
    except sqlite3.IntegrityError:
        if dedupe:
            return False
        raise
