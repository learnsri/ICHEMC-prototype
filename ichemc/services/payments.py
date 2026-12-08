"""MOCK PAYMENT adapter. No card data is collected; the scenario picked at checkout decides the outcome.
Amounts always come from the registration's price snapshot, never from the browser."""
import uuid

from .. import db
from ..util import utcnow
from . import audit, mail, tokens

SCENARIOS = {"success": "succeeded", "failure": "failed", "cancel": "cancelled", "pending": "pending"}
RESOLVE = {"success": "succeeded", "failure": "failed", "cancel": "cancelled"}


class PaymentError(ValueError):
    pass


def _next_receipt():
    return "RCPT-%06d" % ((db.scalar("SELECT COALESCE(MAX(id),0) FROM payments") or 0) + 1)


def settle_success(payment, reg):
    """Mark paid: receipt number, confirm registration, issue ticket, notify. Call inside a transaction."""
    now = utcnow()
    db.execute(
        "UPDATE payments SET state='succeeded', receipt_number=?, completed_at=? WHERE id=?",
        (f"RCPT-{payment['id']:06d}", now, payment["id"]),
    )
    db.execute("UPDATE registrations SET state='confirmed', updated_at=? WHERE id=?", (now, reg["id"]))
    raw = tokens.ticket_token(reg["id"], reg["user_id"])
    db.get_db().execute(
        "INSERT OR IGNORE INTO tickets(registration_id, token_hash, active, created_at) VALUES (?,?,1,?)",
        (reg["id"], tokens.ticket_hash(raw), now),
    )
    ev = db.one("SELECT title FROM events WHERE id=?", (reg["event_id"],))
    mail.send(
        "registration", f"Registration confirmed: {ev['title']}",
        f"SIMULATED EMAIL. Your payment (MOCK) succeeded. Receipt RCPT-{payment['id']:06d}. Your QR ticket is ready.",
        user_id=reg["user_id"], link_path=f"/registrations/{reg['id']}",
    )


def attempt(reg, scenario, attempt_key=None):
    """Create one payment attempt. Replaying the same attempt_key returns the original attempt."""
    if scenario not in SCENARIOS:
        raise PaymentError("Choose one of the listed mock outcomes.")
    attempt_key = attempt_key or uuid.uuid4().hex
    with db.tx():
        existing = db.one("SELECT * FROM payments WHERE attempt_key=?", (attempt_key,))
        if existing:
            return existing, False
        reg = db.one("SELECT * FROM registrations WHERE id=?", (reg["id"],))
        if reg["state"] != "pending_payment":
            raise PaymentError("This registration is not awaiting payment.")
        if db.one("SELECT 1 FROM payments WHERE registration_id=? AND state IN ('succeeded','pending')", (reg["id"],)):
            raise PaymentError("A payment is already settled or pending for this registration.")
        pid = db.execute(
            "INSERT INTO payments(registration_id, attempt_key, amount_minor, currency, state, created_at) VALUES (?,?,?,?,'pending',?)",
            (reg["id"], attempt_key, reg["amount_minor_snapshot"], reg["currency"], utcnow()),
        )
        payment = db.one("SELECT * FROM payments WHERE id=?", (pid,))
        outcome = SCENARIOS[scenario]
        if outcome == "succeeded":
            settle_success(payment, reg)
        elif outcome in ("failed", "cancelled"):
            db.execute("UPDATE payments SET state=?, completed_at=? WHERE id=?", (outcome, utcnow(), pid))
        audit.log(f"payment.{outcome}", "payment", pid, summary=f"MOCK payment attempt for registration {reg['id']}")
    return db.one("SELECT * FROM payments WHERE id=?", (pid,)), True


def resolve(payment_id, outcome):
    """Resolve a pending attempt exactly once."""
    if outcome not in RESOLVE:
        raise PaymentError("Unknown outcome.")
    with db.tx():
        payment = db.one("SELECT * FROM payments WHERE id=?", (payment_id,))
        if not payment or payment["state"] != "pending":
            raise PaymentError("Only a pending payment can be resolved, and only once.")
        reg = db.one("SELECT * FROM registrations WHERE id=?", (payment["registration_id"],))
        new_state = RESOLVE[outcome]
        if new_state == "succeeded":
            if db.one("SELECT 1 FROM payments WHERE registration_id=? AND state='succeeded'", (reg["id"],)):
                raise PaymentError("Registration already has a settled payment.")
            settle_success(payment, reg)
        else:
            db.execute("UPDATE payments SET state=?, completed_at=? WHERE id=?", (new_state, utcnow(), payment_id))
        audit.log(f"payment.resolve.{new_state}", "payment", payment_id, summary="MOCK pending payment resolved")
    return db.one("SELECT * FROM payments WHERE id=?", (payment_id,))
