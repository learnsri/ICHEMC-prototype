"""Registration, mock checkout, receipts, refunds, tickets, check-in, attendance, certificates."""
import secrets

from flask import Blueprint, abort, flash, g, jsonify, redirect, render_template, request, url_for, make_response

from .auth import login_required, roles_required
from .db import audit, get_db, q, q1
from .public import pdf_response
from .services import commerce, pdfs
from .services.commerce import Conflict
from .util import money

bp = Blueprint("events", __name__)


def own_reg(rid, admin_read=True):
    r = q1("""SELECT r.*, e.title AS etitle, e.slug AS eslug, e.start_at, e.venue, e.end_at, f.label AS fee_label FROM registrations r
              JOIN events e ON e.id = r.event_id JOIN fee_categories f ON f.id = r.fee_category_id WHERE r.id = ?""", (rid,))
    if not r or not (r["user_id"] == g.user["id"] or (admin_read and "admin" in g.roles)):
        abort(404)
    return r


def own_payment(pid, owner_only=False):
    p = q1("SELECT * FROM payments WHERE id = ?", (pid,))
    if not p:
        abort(404)
    return p, own_reg(p["registration_id"], admin_read=not owner_only)


def conflict(msg, to):
    get_db().rollback()
    flash(msg, "error")
    return redirect(to)


@bp.route("/conferences/<int:eid>/register", methods=["GET", "POST"])
@login_required
def register(eid):
    e = q1("SELECT * FROM events WHERE id = ? AND published = 1", (eid,))
    if not e:
        abort(404)
    fees = q("SELECT * FROM fee_categories WHERE event_id = ? AND active = 1 ORDER BY amount_minor", (eid,))
    existing = q1("SELECT id FROM registrations WHERE event_id = ? AND user_id = ?", (eid, g.user["id"]))
    errors, f = {}, request.form
    if request.method == "POST":
        rid, errors = commerce.register(e, g.user, f.get("fee_id", ""), f.get("member_number", ""), f.get("student") == "on")
        if rid:
            flash("Registration saved. Complete the mock payment to confirm your place.", "success")
            return redirect(url_for("events.registration", rid=rid))
        get_db().rollback()
    return render_template("register.html", e=e, fees=fees, errors=errors, f=f, existing=existing), (400 if errors else 200)


@bp.route("/registrations/<int:rid>")
@login_required
def registration(rid):
    r = own_reg(rid)
    pays = q("SELECT * FROM payments WHERE registration_id = ? ORDER BY id DESC", (rid,))
    paid = next((p for p in pays if p["state"] == "succeeded"), None)
    refund = q1("SELECT * FROM refunds WHERE payment_id = ? ORDER BY id DESC", (paid["id"],)) if paid else None
    token = commerce.token_for(rid) if r["user_id"] == g.user["id"] else None
    att = q1("SELECT * FROM attendance WHERE registration_id = ?", (rid,))
    cert = q1("SELECT * FROM certificates WHERE registration_id = ? AND revoked_at IS NULL", (rid,))
    return render_template("registration.html", r=r, pays=pays, paid=paid, refund=refund, token=token, att=att, cert=cert,
                           attempt_key=secrets.token_urlsafe(12), owner=r["user_id"] == g.user["id"], can_cert=commerce.eligible_certificate(rid))


@bp.route("/registrations/<int:rid>/checkout", methods=["POST"])
@login_required
def checkout(rid):
    r = own_reg(rid, admin_read=False)
    try:
        p = commerce.checkout(r, request.form.get("scenario", ""), request.form.get("attempt_key", ""))
    except Conflict as ex_:
        return conflict(str(ex_), url_for("events.registration", rid=rid))
    msgs = {"succeeded": "Mock payment succeeded. Receipt and ticket are ready.", "failed": "Mock payment failed. Nothing was charged; you can retry.",
            "cancelled": "Mock payment cancelled. You can retry.", "pending": "Mock payment is pending. Resolve it below to continue."}
    flash(msgs[p["state"]], "success" if p["state"] in ("succeeded", "pending") else "error")
    return redirect(url_for("events.registration", rid=rid))


@bp.route("/registrations/<int:rid>/cancel", methods=["POST"])
@login_required
def cancel(rid):
    r = own_reg(rid, admin_read=False)
    if r["state"] != "pending_payment" or q1("SELECT 1 FROM payments WHERE registration_id = ? AND state = 'pending'", (rid,)):
        return conflict("Only an unpaid registration with no pending payment can be cancelled.", url_for("events.registration", rid=rid))
    get_db().execute("UPDATE registrations SET state = 'cancelled' WHERE id = ?", (rid,))
    audit("registration.cancel", "registration", rid)
    flash("Registration cancelled.", "success")
    return redirect(url_for("auth.dashboard"))


@bp.route("/payments/<int:pid>/resolve", methods=["POST"])
@login_required
def resolve(pid):
    p, r = own_payment(pid)
    outcome = {"success": "succeeded", "failure": "failed", "cancel": "cancelled"}.get(request.form.get("outcome", ""))
    try:
        if not outcome:
            raise Conflict("Choose an outcome.")
        commerce.settle(pid, outcome)
    except Conflict as e:
        return conflict(str(e), url_for("events.registration", rid=r["id"]))
    flash("Pending mock payment resolved: " + outcome + ".", "success")
    return redirect(url_for("events.registration", rid=r["id"]))


@bp.route("/payments/<int:pid>/receipt")
@login_required
def receipt(pid):
    p, r = own_payment(pid)
    if p["state"] != "succeeded":
        abort(404)
    owner = q1("SELECT * FROM users WHERE id = ?", (r["user_id"],))
    return pdf_response(pdfs.receipt(p, r, {"title": r["etitle"]}, owner), f"receipt-{p['receipt_number']}.pdf")


@bp.route("/payments/<int:pid>/refund", methods=["POST"])
@login_required
def refund(pid):
    p, r = own_payment(pid, owner_only=True)
    try:
        commerce.request_refund(p, g.user, request.form.get("reason", ""))
    except Conflict as e:
        return conflict(str(e), url_for("events.registration", rid=r["id"]))
    flash("Refund requested. An administrator will review it.", "success")
    return redirect(url_for("events.registration", rid=r["id"]))


@bp.route("/registrations/<int:rid>/ticket")
@login_required
def ticket(rid):
    r = own_reg(rid, admin_read=False)
    token = commerce.token_for(rid)
    if not token or r["state"] != "confirmed":
        abort(404)
    owner = q1("SELECT * FROM users WHERE id = ?", (r["user_id"],))
    return pdf_response(pdfs.ticket(r, {"title": r["etitle"], "start_at": r["start_at"], "venue": r["venue"]}, owner, commerce.qr_png(token)), f"ticket-{rid}.pdf")


@bp.route("/registrations/<int:rid>/qr")
@login_required
def qr(rid):
    own_reg(rid, admin_read=False)
    token = commerce.token_for(rid)
    if not token:
        abort(404)
    resp = make_response(commerce.qr_png(token))
    resp.headers["Content-Type"] = "image/png"
    return resp


@bp.route("/registrations/<int:rid>/certificate")
@login_required
def certificate(rid):
    r = own_reg(rid, admin_read=False)
    c = commerce.get_or_issue_certificate(rid)
    if not c:
        abort(403)  # not attended, refunded or revoked
    owner = q1("SELECT * FROM users WHERE id = ?", (r["user_id"],))
    return pdf_response(pdfs.certificate(c, r, {"title": r["etitle"], "start_at": r["start_at"], "venue": r["venue"]}, owner), f"certificate-{c['verification_code']}.pdf")


# ---------- staff ----------
@bp.route("/admin/check-in")
@roles_required("admin")
def checkin_page():
    return render_template("admin/checkin.html", events=q("SELECT id, title FROM events WHERE published = 1 ORDER BY start_at"), result=None)


@bp.route("/admin/check-in/validate", methods=["POST"])
@roles_required("admin")
def checkin_validate():
    res = commerce.check_in(request.form.get("token") or (request.get_json(silent=True) or {}).get("token", ""),
                            request.form.get("event_id") or (request.get_json(silent=True) or {}).get("event_id", ""), g.user)
    if request.headers.get("X-Requested-With") == "fetch" or request.is_json:
        return jsonify(res)  # denials are business outcomes shown in the UI, not HTTP errors
    return render_template("admin/checkin.html", events=q("SELECT id, title FROM events WHERE published = 1 ORDER BY start_at"), result=res,
                           sel=request.form.get("event_id"))


@bp.route("/admin/attendance")
@roles_required("admin")
def attendance():
    rows = q("""SELECT a.*, u.display_name, e.title AS etitle, s.display_name AS staff FROM attendance a JOIN registrations r ON r.id = a.registration_id
                JOIN users u ON u.id = r.user_id JOIN events e ON e.id = r.event_id JOIN users s ON s.id = a.checked_in_by ORDER BY a.checked_in_at DESC LIMIT 300""")
    return render_template("admin/attendance.html", rows=rows)


@bp.route("/admin/payments")
@roles_required("admin")
def payments_ledger():
    rows = q("""SELECT p.*, u.display_name, e.title AS etitle FROM payments p JOIN registrations r ON r.id = p.registration_id
                JOIN users u ON u.id = r.user_id JOIN events e ON e.id = r.event_id ORDER BY p.id DESC LIMIT 500""")
    tot = q1("""SELECT COALESCE(SUM(CASE WHEN state='succeeded' THEN amount_minor END),0) AS paid,
                COALESCE((SELECT SUM(amount_minor) FROM refunds WHERE state='approved'),0) AS refunded FROM payments""")
    return render_template("admin/payments.html", rows=rows, paid=tot["paid"], refunded=tot["refunded"], net=tot["paid"] - tot["refunded"])


@bp.route("/admin/refunds")
@roles_required("admin")
def refunds():
    rows = q("""SELECT rf.*, p.receipt_number, p.currency, u.display_name, e.title AS etitle FROM refunds rf JOIN payments p ON p.id = rf.payment_id
                JOIN registrations r ON r.id = p.registration_id JOIN users u ON u.id = rf.requested_by JOIN events e ON e.id = r.event_id ORDER BY rf.id DESC""")
    return render_template("admin/refunds.html", rows=rows)


@bp.route("/admin/refunds/<int:rfid>/decide", methods=["POST"])
@roles_required("admin")
def refund_decide(rfid):
    if not q1("SELECT 1 FROM refunds WHERE id = ?", (rfid,)):
        abort(404)
    try:
        commerce.decide_refund(rfid, request.form.get("decision") == "approve", g.user)
    except Conflict as e:
        return conflict(str(e), url_for("events.refunds"))
    flash("Refund decision recorded.", "success")
    return redirect(url_for("events.refunds"))
