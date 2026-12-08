"""Registration pricing, mock payments, refunds, tickets, check-in, certificates. One place for all money/state rules."""
import base64
import hashlib
import hmac
import io
import secrets
import sqlite3

import qrcode
from flask import current_app

from ..db import audit, ex, notify, q, q1
from ..util import fmt_dt, money, now_iso

SCENARIOS = {"success": "succeeded", "failure": "failed", "cancel": "cancelled", "pending": "pending"}


class Conflict(Exception):
    """Invalid state transition; message is user-safe."""


# ---------- registration ----------
def check_membership(member_number, email):
    m = q1("SELECT * FROM memberships WHERE member_number = ? COLLATE NOCASE", ((member_number or "").strip(),))
    if not m or m["email"].lower() != email.lower():
        return None, "Membership number not found for your account email."
    if not m["active"] or m["valid_until"] < now_iso()[:10]:
        return None, "Membership has expired or is inactive, so the member rate cannot be applied."
    return m, None


def register(event, user, fee_id, member_number, student_confirmed):
    """Returns (registration_id, errors). Price is always read from the fee category, never from the browser."""
    errors = {}
    now = now_iso()
    if not event["published"] or event["archived"]:
        errors["event"] = "This event is not open for registration."
    elif not (event["registration_open_at"] <= now <= event["registration_close_at"]):
        errors["event"] = "Registration is not open for this event."
    fee = q1("SELECT * FROM fee_categories WHERE id = ? AND event_id = ? AND active = 1", (fee_id, event["id"])) if str(fee_id).isdigit() else None
    if not fee:
        errors["fee"] = "Choose a valid fee category for this event."
    member = None
    if fee and fee["requires_membership"]:
        member, msg = check_membership(member_number, user["email"])
        if msg:
            errors["member_number"] = msg
    if fee and fee["requires_student_confirmation"] and not student_confirmed:
        errors["student"] = "Confirm that you are a registered student."
    if q1("SELECT 1 FROM registrations WHERE event_id = ? AND user_id = ?", (event["id"], user["id"])):
        errors["event"] = "You already have a registration for this event."
    if errors:
        return None, errors
    t = now_iso()
    cur = ex("""INSERT INTO registrations (event_id, user_id, fee_category_id, member_id, student_confirmed, amount_minor_snapshot, currency, state, created_at, updated_at)
                VALUES (?,?,?,?,?,?,?,'pending_payment',?,?)""",
             (event["id"], user["id"], fee["id"], member["id"] if member else None, int(bool(student_confirmed)), fee["amount_minor"], fee["currency"], t, t))
    audit("registration.create", "registration", cur.lastrowid, summary=f"{event['slug']} fee={fee['label']}")
    notify(user["id"], "registration", f"Registration received: {event['title']}",
           f"Your registration is pending payment of {money(fee['amount_minor'], fee['currency'])}. Complete the MOCK checkout to confirm.")
    return cur.lastrowid, {}


# ---------- payments ----------
def checkout(reg, scenario, attempt_key):
    """Idempotent mock checkout. Returns payment row."""
    if scenario not in SCENARIOS:
        raise Conflict("Unknown payment scenario.")
    if not attempt_key or len(attempt_key) > 80:
        raise Conflict("Missing attempt key; reload the checkout page.")
    prior = q1("SELECT * FROM payments WHERE attempt_key = ?", (attempt_key,))
    if prior:
        return prior if prior["registration_id"] == reg["id"] else _deny()
    done = q1("SELECT * FROM payments WHERE registration_id = ? AND state = 'succeeded'", (reg["id"],))
    if done:
        return done
    if reg["state"] != "pending_payment":
        raise Conflict("This registration cannot be paid in its current state.")
    pend = q1("SELECT * FROM payments WHERE registration_id = ? AND state = 'pending'", (reg["id"],))
    if pend:
        return pend
    cur = ex("INSERT INTO payments (registration_id, attempt_key, amount_minor, currency, state, created_at) VALUES (?,?,?,?, 'pending', ?)",
             (reg["id"], attempt_key, reg["amount_minor_snapshot"], reg["currency"], now_iso()))
    audit("payment.attempt", "payment", cur.lastrowid, summary=f"mock scenario={scenario}")
    if scenario != "pending":
        settle(cur.lastrowid, SCENARIOS[scenario])
    return q1("SELECT * FROM payments WHERE id = ?", (cur.lastrowid,))


def _deny():
    raise Conflict("That attempt belongs to a different registration.")


def settle(payment_id, outcome):
    """Resolve a pending payment exactly once."""
    pay = q1("SELECT * FROM payments WHERE id = ?", (payment_id,))
    if outcome not in ("succeeded", "failed", "cancelled") or not pay:
        raise Conflict("Invalid payment outcome.")
    if outcome == "succeeded" and q1("SELECT 1 FROM payments WHERE registration_id = ? AND state = 'succeeded'", (pay["registration_id"],)):
        raise Conflict("This registration is already paid.")
    receipt = f"RCT-{payment_id:06d}" if outcome == "succeeded" else None
    n = ex("UPDATE payments SET state = ?, receipt_number = ?, completed_at = ? WHERE id = ? AND state = 'pending'",
           (outcome, receipt, now_iso(), payment_id)).rowcount
    if n != 1:
        raise Conflict("This payment has already been resolved.")
    reg = q1("SELECT r.*, e.title AS etitle FROM registrations r JOIN events e ON e.id = r.event_id WHERE r.id = ?", (pay["registration_id"],))
    audit("payment." + outcome, "payment", payment_id, summary="mock provider")
    if outcome == "succeeded":
        ex("UPDATE registrations SET state = 'confirmed', updated_at = ? WHERE id = ?", (now_iso(), reg["id"]))
        issue_ticket(reg["id"])
        notify(reg["user_id"], "payment", f"Payment received (MOCK): {reg['etitle']}",
               f"Receipt {receipt} for {money(pay['amount_minor'], pay['currency'])}. Your ticket is ready on the registration page.")
    else:
        notify(reg["user_id"], "payment", f"Payment {outcome} (MOCK): {reg['etitle']}", "No money moved. You can retry the checkout from your registration page.")


# ---------- refunds ----------
def refunded_total(payment_id):
    return q1("SELECT COALESCE(SUM(amount_minor),0) AS t FROM refunds WHERE payment_id = ? AND state IN ('requested','approved')", (payment_id,))["t"]


def request_refund(pay, user, reason):
    reason = (reason or "").strip()
    if not (3 <= len(reason) <= 500):
        raise Conflict("Give a reason of 3 to 500 characters.")
    if pay["state"] != "succeeded":
        raise Conflict("Only a successful payment can be refunded.")
    remaining = pay["amount_minor"] - refunded_total(pay["id"])
    if remaining <= 0:
        raise Conflict("A refund already exists for this payment.")
    cur = ex("INSERT INTO refunds (payment_id, requested_by, reason, amount_minor, state, created_at) VALUES (?,?,?,?, 'requested', ?)",
             (pay["id"], user["id"], reason, remaining, now_iso()))
    audit("refund.request", "refund", cur.lastrowid, summary=f"payment {pay['id']}")
    return cur.lastrowid


def decide_refund(refund_id, approve, admin):
    rf = q1("SELECT * FROM refunds WHERE id = ?", (refund_id,))
    if not rf:
        raise Conflict("Refund not found.")
    pay = q1("SELECT * FROM payments WHERE id = ?", (rf["payment_id"],))
    if approve:
        other = q1("SELECT COALESCE(SUM(amount_minor),0) AS t FROM refunds WHERE payment_id = ? AND state = 'approved'", (pay["id"],))["t"]
        if other + rf["amount_minor"] > pay["amount_minor"]:
            raise Conflict("Refund would exceed the amount paid.")
    n = ex("UPDATE refunds SET state = ?, decided_by = ?, decided_at = ? WHERE id = ? AND state = 'requested'",
           ("approved" if approve else "rejected", admin["id"], now_iso(), refund_id)).rowcount
    if n != 1:
        raise Conflict("This refund has already been decided.")
    reg = q1("SELECT * FROM registrations WHERE id = ?", (pay["registration_id"],))
    if approve:
        ex("UPDATE registrations SET state = 'refunded', updated_at = ? WHERE id = ?", (now_iso(), reg["id"]))
        ex("UPDATE tickets SET active = 0 WHERE registration_id = ?", (reg["id"],))
        ex("UPDATE certificates SET revoked_at = ? WHERE registration_id = ? AND revoked_at IS NULL", (now_iso(), reg["id"]))
    audit("refund." + ("approved" if approve else "rejected"), "refund", refund_id, summary=f"payment {pay['id']}")
    notify(reg["user_id"], "refund", f"Refund {'approved' if approve else 'rejected'} (MOCK)",
           f"Your refund request of {money(rf['amount_minor'], pay['currency'])} was {'approved; ticket and certificate are no longer valid' if approve else 'rejected'}.")


# ---------- tickets ----------
def _secret():
    return current_app.config["SECRET_KEY"].encode()


def ticket_token(reg_id, nonce, secret=None):
    key = secret.encode() if secret else _secret()
    mac = hmac.new(key, f"ticket|{reg_id}|{nonce}".encode(), hashlib.sha256).digest()[:24]
    return "ICT-" + base64.urlsafe_b64encode(mac).decode().rstrip("=")


def token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def issue_ticket(reg_id):
    if q1("SELECT 1 FROM tickets WHERE registration_id = ?", (reg_id,)):
        ex("UPDATE tickets SET active = 1 WHERE registration_id = ?", (reg_id,))
        return
    nonce = secrets.token_hex(8)
    ex("INSERT INTO tickets (registration_id, token_hash, nonce, active, created_at) VALUES (?,?,?,1,?)",
       (reg_id, token_hash(ticket_token(reg_id, nonce)), nonce, now_iso()))


def token_for(reg_id):
    t = q1("SELECT * FROM tickets WHERE registration_id = ? AND active = 1", (reg_id,))
    return ticket_token(reg_id, t["nonce"]) if t else None


def qr_png(token):
    img = qrcode.make(token, box_size=8, border=3)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


# ---------- check-in ----------
def check_in(token, event_id, staff):
    """Single validator for camera, image and manual input. Returns dict(status, ...); status in ok|already|denied|invalid."""
    token = (token or "").strip()[:100]
    t = q1("SELECT * FROM tickets WHERE token_hash = ?", (token_hash(token),)) if token else None
    if not t:
        audit("checkin.invalid", "ticket", None, result="denied", summary="unknown token")
        return dict(status="invalid", message="Invalid ticket code.")
    reg = q1("""SELECT r.*, u.display_name, e.title AS etitle FROM registrations r JOIN users u ON u.id = r.user_id JOIN events e ON e.id = r.event_id WHERE r.id = ?""", (t["registration_id"],))
    base = dict(attendee=reg["display_name"], event=reg["etitle"])
    if str(reg["event_id"]) != str(event_id):
        audit("checkin.wrong_event", "registration", reg["id"], result="denied")
        return dict(status="denied", message="This ticket is for a different event.", **base)
    if not t["active"] or reg["state"] == "refunded":
        audit("checkin.refunded", "registration", reg["id"], result="denied")
        return dict(status="denied", message="Ticket is no longer valid (refunded).", **base)
    if reg["state"] != "confirmed":
        audit("checkin.unpaid", "registration", reg["id"], result="denied")
        return dict(status="denied", message="Registration is not paid/confirmed.", **base)
    try:
        ex("INSERT INTO attendance (registration_id, checked_in_by, checked_in_at) VALUES (?,?,?)", (reg["id"], staff["id"], now_iso()))
        audit("checkin.ok", "registration", reg["id"])
        first = True
    except sqlite3.IntegrityError:
        first = False
    at = q1("SELECT checked_in_at FROM attendance WHERE registration_id = ?", (reg["id"],))["checked_in_at"]
    if first:
        return dict(status="ok", message="Checked in.", checked_in_at=at, at_display=fmt_dt(at), **base)
    return dict(status="already", message="Already checked in.", checked_in_at=at, at_display=fmt_dt(at), **base)


# ---------- certificates ----------
def eligible_certificate(reg_id):
    return q1("""SELECT 1 FROM attendance a JOIN registrations r ON r.id = a.registration_id
                 WHERE a.registration_id = ? AND r.state = 'confirmed'""", (reg_id,)) is not None


def get_or_issue_certificate(reg_id):
    c = q1("SELECT * FROM certificates WHERE registration_id = ?", (reg_id,))
    if c and c["revoked_at"]:
        return None
    if not eligible_certificate(reg_id):
        return None
    if c:
        return c
    code = "CERT-" + secrets.token_hex(5).upper()
    ex("INSERT INTO certificates (registration_id, verification_code, issued_at) VALUES (?,?,?)", (reg_id, code, now_iso()))
    audit("certificate.issue", "registration", reg_id)
    return q1("SELECT * FROM certificates WHERE registration_id = ?", (reg_id,))
