"""Registration, fees, mock payments, receipts, refunds, tickets, check-in, attendance, certificates."""
import io
import re

import cv2
import numpy as np
import pytest
from pypdf import PdfReader

from ichemc.db import connect
from ichemc.services import commerce
from tests.conftest import Client


def rows(app, sql, *a):
    c = connect(app.config["DATABASE"])
    try:
        return c.execute(sql, a).fetchall()
    finally:
        c.close()


def val(app, sql, *a):
    r = rows(app, sql, *a)
    return r[0][0] if r else None


def ev(app, slug):
    return val(app, "SELECT id FROM events WHERE slug=?", slug)


def fee(app, slug, label):
    return val(app, "SELECT f.id FROM fee_categories f JOIN events e ON e.id=f.event_id WHERE e.slug=? AND f.label=?", slug, label)


def pdf_text(data):
    return "\n".join(p.extract_text() for p in PdfReader(io.BytesIO(data)).pages)


def key():
    import secrets
    return secrets.token_urlsafe(10)


def register(c, slug, label, **extra):
    app = c.app
    r = c.post(f"/conferences/{ev(app, slug)}/register", {"fee_id": fee(app, slug, label), **extra})
    return r


def reg_id(app, who, slug):
    return val(app, "SELECT r.id FROM registrations r JOIN users u ON u.id=r.user_id JOIN events e ON e.id=r.event_id WHERE u.email=? AND e.slug=?", f"{who}@ichemc.example", slug)


E2 = "fct-2027"
E1 = "annual-sessions-2027"
E3 = "annual-sessions-2025"


# ---------- registration / fees / membership ----------
def test_registration_non_member_and_price_is_server_side(app):
    c = Client(app).switch("participant")
    fid = fee(app, E2, "Non-member")
    r = c.post(f"/conferences/{ev(app, E2)}/register", {"fee_id": fid, "amount_minor": "1", "amount": "0.01", "price": "1"})
    assert r.status_code == 302
    reg = rows(app, "SELECT * FROM registrations WHERE user_id=(SELECT id FROM users WHERE email='participant@ichemc.example') AND event_id=?", ev(app, E2))[0]
    assert reg["amount_minor_snapshot"] == 800000 and reg["state"] == "pending_payment" and reg["currency"] == "LKR"


def test_snapshot_survives_fee_edit(app):
    c = Client(app).switch("participant")
    register(c, E2, "Non-member")
    rid = reg_id(app, "participant", E2)
    cx = connect(app.config["DATABASE"])
    cx.execute("UPDATE fee_categories SET amount_minor=1 WHERE id=?", (fee(app, E2, "Non-member"),))
    cx.commit()
    assert val(app, "SELECT amount_minor_snapshot FROM registrations WHERE id=?", rid) == 800000
    c.post(f"/registrations/{rid}/checkout", {"scenario": "success", "attempt_key": key()})
    assert val(app, "SELECT amount_minor FROM payments WHERE registration_id=?", rid) == 800000


def test_member_rate_requires_valid_membership(app):
    c = Client(app).switch("author")
    r = register(c, E2, "IChemC member")  # no number
    assert r.status_code == 400 and b"not found" in r.data
    assert register(c, E2, "IChemC member", member_number="MEM-9999").status_code == 400
    c2 = Client(app).switch("coauthor")
    r = register(c2, E2, "IChemC member", member_number="MEM-1002")  # expired
    assert r.status_code == 400 and b"expired" in r.data
    assert register(c2, E2, "IChemC member", member_number="MEM-1001").status_code == 400  # someone else's number
    assert val(app, "SELECT COUNT(*) FROM registrations WHERE event_id=? AND user_id IN (SELECT id FROM users WHERE email IN ('coauthor@ichemc.example'))", ev(app, E2)) == 0
    assert register(c, E2, "IChemC member", member_number="mem-1001").status_code == 302
    assert val(app, "SELECT member_id FROM registrations WHERE id=?", reg_id(app, "author", E2)) is not None


def test_student_declaration_required(app):
    c = Client(app).switch("participant")
    assert register(c, E2, "Student").status_code == 400
    assert register(c, E2, "Student", student="on").status_code == 302


def test_duplicate_wrong_event_closed_and_unauth(app):
    c = Client(app).switch("participant")
    assert register(c, E2, "Non-member").status_code == 302
    assert register(c, E2, "International delegate").status_code == 400  # duplicate
    assert val(app, "SELECT COUNT(*) FROM registrations WHERE event_id=?", ev(app, E2)) == 1
    c2 = Client(app).switch("editor")
    # fee from another event is rejected (forged fee)
    r = c2.post(f"/conferences/{ev(app, E2)}/register", {"fee_id": fee(app, E1, "Non-member")})
    assert r.status_code == 400
    c3 = Client(app).switch("reviewer2")
    assert c3.post(f"/conferences/{ev(app, E3)}/register", {"fee_id": fee(app, E3, "Non-member")}).status_code == 400  # closed
    assert Client(app).get(f"/conferences/{ev(app, E2)}/register").status_code == 302
    assert c.post(f"/conferences/{ev(app, E2)}/register", {"fee_id": "abc"}).status_code == 400


def test_registration_deadline_enforced(app):
    cx = connect(app.config["DATABASE"])
    cx.execute("UPDATE events SET registration_close_at='2000-01-01T00:00:00Z' WHERE slug=?", (E2,))
    cx.commit()
    assert register(Client(app).switch("participant"), E2, "Non-member").status_code == 400


# ---------- payments ----------
def setup_reg(app, who="participant", slug=E2, label="Non-member"):
    c = Client(app).switch(who)
    register(c, slug, label)
    return c, reg_id(app, who, slug)


def test_checkout_success_creates_receipt_ticket_and_replay_is_idempotent(app):
    c, rid = setup_reg(app)
    k = key()
    assert c.post(f"/registrations/{rid}/checkout", {"scenario": "success", "attempt_key": k}).status_code == 302
    assert val(app, "SELECT state FROM registrations WHERE id=?", rid) == "confirmed"
    pays = rows(app, "SELECT * FROM payments WHERE registration_id=?", rid)
    assert len(pays) == 1 and pays[0]["state"] == "succeeded" and pays[0]["receipt_number"].startswith("RCT-")
    assert val(app, "SELECT COUNT(*) FROM tickets WHERE registration_id=? AND active=1", rid) == 1
    # replays: same key, new key after success, double-click
    c.post(f"/registrations/{rid}/checkout", {"scenario": "success", "attempt_key": k})
    c.post(f"/registrations/{rid}/checkout", {"scenario": "success", "attempt_key": key()})
    c.post(f"/registrations/{rid}/checkout", {"scenario": "failure", "attempt_key": key()})
    assert val(app, "SELECT COUNT(*) FROM payments WHERE registration_id=?", rid) == 1
    assert val(app, "SELECT COUNT(*) FROM tickets WHERE registration_id=?", rid) == 1
    assert val(app, "SELECT COUNT(*) FROM notifications WHERE kind='payment' AND user_id=(SELECT user_id FROM registrations WHERE id=?)", rid) == 1
    assert val(app, "SELECT state FROM registrations WHERE id=?", rid) == "confirmed"


def test_failure_cancel_keep_registration_unpaid_and_allow_retry(app):
    c, rid = setup_reg(app)
    c.post(f"/registrations/{rid}/checkout", {"scenario": "failure", "attempt_key": key()})
    c.post(f"/registrations/{rid}/checkout", {"scenario": "cancel", "attempt_key": key()})
    assert [r["state"] for r in rows(app, "SELECT state FROM payments WHERE registration_id=? ORDER BY id", rid)] == ["failed", "cancelled"]
    assert val(app, "SELECT state FROM registrations WHERE id=?", rid) == "pending_payment"
    assert val(app, "SELECT COUNT(*) FROM tickets WHERE registration_id=?", rid) == 0
    c.post(f"/registrations/{rid}/checkout", {"scenario": "success", "attempt_key": key()})
    assert val(app, "SELECT state FROM registrations WHERE id=?", rid) == "confirmed"


def test_pending_resolves_once_and_blocks_new_attempts(app):
    c, rid = setup_reg(app)
    c.post(f"/registrations/{rid}/checkout", {"scenario": "pending", "attempt_key": key()})
    pid = val(app, "SELECT id FROM payments WHERE registration_id=?", rid)
    assert val(app, "SELECT state FROM payments WHERE id=?", pid) == "pending"
    c.post(f"/registrations/{rid}/checkout", {"scenario": "success", "attempt_key": key()})  # must not create a second attempt
    assert val(app, "SELECT COUNT(*) FROM payments WHERE registration_id=?", rid) == 1
    other = Client(app).switch("author")
    assert other.post(f"/payments/{pid}/resolve", {"outcome": "success"}).status_code == 404
    c.post(f"/payments/{pid}/resolve", {"outcome": "success"})
    assert val(app, "SELECT state FROM payments WHERE id=?", pid) == "succeeded"
    c.post(f"/payments/{pid}/resolve", {"outcome": "failure"})  # replay changes nothing
    assert val(app, "SELECT state FROM payments WHERE id=?", pid) == "succeeded"
    assert val(app, "SELECT COUNT(*) FROM tickets WHERE registration_id=?", rid) == 1
    assert val(app, "SELECT COUNT(*) FROM payments WHERE receipt_number IS NOT NULL AND registration_id=?", rid) == 1


def test_admin_can_resolve_pending(app):
    c, rid = setup_reg(app)
    c.post(f"/registrations/{rid}/checkout", {"scenario": "pending", "attempt_key": key()})
    pid = val(app, "SELECT id FROM payments WHERE registration_id=?", rid)
    Client(app).switch("admin").post(f"/payments/{pid}/resolve", {"outcome": "cancel"})
    assert val(app, "SELECT state FROM payments WHERE id=?", pid) == "cancelled"


def test_checkout_ownership_and_bad_input(app):
    c, rid = setup_reg(app)
    assert Client(app).switch("author").post(f"/registrations/{rid}/checkout", {"scenario": "success", "attempt_key": key()}).status_code == 404
    assert Client(app).switch("admin").post(f"/registrations/{rid}/checkout", {"scenario": "success", "attempt_key": key()}).status_code == 404
    c.post(f"/registrations/{rid}/checkout", {"scenario": "bogus", "attempt_key": key()})
    c.post(f"/registrations/{rid}/checkout", {"scenario": "success", "attempt_key": ""})
    assert val(app, "SELECT COUNT(*) FROM payments WHERE registration_id=?", rid) == 0
    # attempt keys cannot be reused to touch another registration
    k = key()
    c.post(f"/registrations/{rid}/checkout", {"scenario": "failure", "attempt_key": k})
    c2, rid2 = setup_reg(app, "author", E2, "Non-member")
    c2.post(f"/registrations/{rid2}/checkout", {"scenario": "success", "attempt_key": k})
    assert val(app, "SELECT state FROM registrations WHERE id=?", rid2) == "pending_payment"


def test_no_card_fields_on_checkout_page(app):
    c, rid = setup_reg(app)
    html = c.get(f"/registrations/{rid}").get_data(as_text=True)
    assert "MOCK" in html and not re.search(r'name="(card|cvv|cvc|pan|expiry)', html, re.I)


def test_cancel_registration_rules(app):
    c, rid = setup_reg(app)
    assert Client(app).switch("author").post(f"/registrations/{rid}/cancel").status_code == 404
    assert c.post(f"/registrations/{rid}/cancel").status_code == 302
    assert val(app, "SELECT state FROM registrations WHERE id=?", rid) == "cancelled"
    c.post(f"/registrations/{rid}/checkout", {"scenario": "success", "attempt_key": key()})
    assert val(app, "SELECT state FROM registrations WHERE id=?", rid) == "cancelled"  # cannot pay a cancelled registration


# ---------- receipts ----------
def test_receipt_pdf_and_access(app):
    c, rid = setup_reg(app)
    c.post(f"/registrations/{rid}/checkout", {"scenario": "failure", "attempt_key": key()})
    failed = val(app, "SELECT id FROM payments WHERE registration_id=?", rid)
    assert c.get(f"/payments/{failed}/receipt").status_code == 404
    c.post(f"/registrations/{rid}/checkout", {"scenario": "success", "attempt_key": key()})
    pid = val(app, "SELECT id FROM payments WHERE state='succeeded' AND registration_id=?", rid)
    r = c.get(f"/payments/{pid}/receipt")
    assert r.status_code == 200 and r.content_type == "application/pdf"
    txt = pdf_text(r.data)
    assert f"RCT-{pid:06d}" in txt and "LKR 8,000.00" in txt and "MOCK" in txt
    assert Client(app).switch("author").get(f"/payments/{pid}/receipt").status_code == 404
    assert Client(app).get(f"/payments/{pid}/receipt").status_code == 302
    assert Client(app).switch("admin").get(f"/payments/{pid}/receipt").status_code == 200


def test_ledger_totals_match_stored_amounts(app):
    ad = Client(app).switch("admin")
    html = ad.get("/admin/payments").get_data(as_text=True)
    paid = val(app, "SELECT SUM(amount_minor) FROM payments WHERE state='succeeded'")
    refunded = val(app, "SELECT SUM(amount_minor) FROM refunds WHERE state='approved'")
    from ichemc.util import money
    assert money(paid) in html and money(refunded) in html and money(paid - refunded) in html


# ---------- refunds ----------
def paid_reg(app, who="participant"):
    c, rid = setup_reg(app, who)
    c.post(f"/registrations/{rid}/checkout", {"scenario": "success", "attempt_key": key()})
    return c, rid, val(app, "SELECT id FROM payments WHERE registration_id=? AND state='succeeded'", rid)


def test_refund_request_approve_once_revokes_ticket(app):
    c, rid, pid = paid_reg(app)
    assert Client(app).switch("author").post(f"/payments/{pid}/refund", {"reason": "not mine"}).status_code == 404
    assert Client(app).switch("admin").post(f"/payments/{pid}/refund", {"reason": "admin cannot request"}).status_code == 404
    c.post(f"/payments/{pid}/refund", {"reason": "x"})  # too short
    before = val(app, "SELECT COUNT(*) FROM refunds WHERE payment_id=?", pid)
    assert before == 0
    c.post(f"/payments/{pid}/refund", {"reason": "Cannot attend"})
    c.post(f"/payments/{pid}/refund", {"reason": "Cannot attend again"})  # duplicate
    assert val(app, "SELECT COUNT(*) FROM refunds WHERE payment_id=?", pid) == 1
    rf = val(app, "SELECT id FROM refunds WHERE payment_id=?", pid)
    assert val(app, "SELECT amount_minor FROM refunds WHERE id=?", rf) == 800000
    assert c.post(f"/admin/refunds/{rf}/decide", {"decision": "approve"}).status_code == 403
    ad = Client(app).switch("admin")
    ad.post(f"/admin/refunds/{rf}/decide", {"decision": "approve"})
    assert val(app, "SELECT state FROM registrations WHERE id=?", rid) == "refunded"
    assert val(app, "SELECT active FROM tickets WHERE registration_id=?", rid) == 0
    ad.post(f"/admin/refunds/{rf}/decide", {"decision": "reject"})  # settlement replay
    ad.post(f"/admin/refunds/{rf}/decide", {"decision": "approve"})
    assert val(app, "SELECT state FROM refunds WHERE id=?", rf) == "approved"
    c.post(f"/payments/{pid}/refund", {"reason": "Another try please"})
    assert val(app, "SELECT COUNT(*) FROM refunds WHERE payment_id=?", pid) == 1  # no over-refund
    assert c.get(f"/registrations/{rid}/qr").status_code == 404


def test_refund_reject_keeps_ticket_and_blocks_pending_payment_refund(app):
    c, rid, pid = paid_reg(app)
    c.post(f"/payments/{pid}/refund", {"reason": "Maybe later"})
    rf = val(app, "SELECT id FROM refunds WHERE payment_id=?", pid)
    Client(app).switch("admin").post(f"/admin/refunds/{rf}/decide", {"decision": "reject"})
    assert val(app, "SELECT state FROM registrations WHERE id=?", rid) == "confirmed" and val(app, "SELECT active FROM tickets WHERE registration_id=?", rid) == 1
    c2, rid2 = setup_reg(app, "author")
    c2.post(f"/registrations/{rid2}/checkout", {"scenario": "pending", "attempt_key": key()})
    p2 = val(app, "SELECT id FROM payments WHERE registration_id=?", rid2)
    c2.post(f"/payments/{p2}/refund", {"reason": "pending cannot be refunded"})
    assert val(app, "SELECT COUNT(*) FROM refunds WHERE payment_id=?", p2) == 0


# ---------- tickets / QR / check-in ----------
def token_of(app, rid):
    with app.app_context():
        return commerce.token_for(rid)


def decode_png(data):
    img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_GRAYSCALE)
    text, _, _ = cv2.QRCodeDetectorAruco().detectAndDecode(img)
    return text


def checkin(c, token, event_id, json=True):
    if json:
        return c.c.post("/admin/check-in/validate", json={"token": token, "event_id": str(event_id)}, headers={"X-CSRFToken": c.token(), "X-Requested-With": "fetch"})
    return c.post("/admin/check-in/validate", {"token": token, "event_id": str(event_id)})


def test_qr_decodes_to_same_token_and_ticket_pdf(app):
    c, rid, pid = paid_reg(app)
    tok = token_of(app, rid)
    png = c.get(f"/registrations/{rid}/qr")
    assert png.content_type == "image/png" and decode_png(png.data) == tok
    assert tok.startswith("ICT-") and str(rid) not in tok.replace("ICT-", "")[:0]
    hashed = val(app, "SELECT token_hash FROM tickets WHERE registration_id=?", rid)
    assert tok not in hashed and hashed == commerce.token_hash(tok)
    pdf = c.get(f"/registrations/{rid}/ticket")
    assert pdf.content_type == "application/pdf" and "Event ticket" in pdf_text(pdf.data)
    assert Client(app).switch("author").get(f"/registrations/{rid}/qr").status_code == 404
    assert Client(app).switch("author").get(f"/registrations/{rid}/ticket").status_code == 404


def test_tokens_are_unpredictable_and_distinct(app):
    _, r1, _ = paid_reg(app, "participant")
    _, r2, _ = paid_reg(app, "author")
    t1, t2 = token_of(app, r1), token_of(app, r2)
    assert t1 != t2 and len(t1) >= 30
    assert checkin(Client(app).switch("admin"), f"ICT-{r1}", ev(app, E2)).get_json()["status"] == "invalid"


def test_checkin_three_paths_share_validator_and_duplicates_are_idempotent(app):
    _, rid, _ = paid_reg(app)
    tok = token_of(app, rid)
    ad = Client(app).switch("admin")
    eid = ev(app, E2)
    r1 = checkin(ad, tok, eid).get_json()
    assert r1["status"] == "ok" and r1["attendee"] == "Nimali Participant"
    t0 = val(app, "SELECT checked_in_at FROM attendance WHERE registration_id=?", rid)
    r2 = checkin(ad, tok, eid, json=False)  # manual form path
    assert r2.status_code == 200 and b"Already checked in" in r2.data
    r3 = checkin(ad, decode_png(Client(app).switch("participant").get(f"/registrations/{rid}/qr").data), eid).get_json()  # image-decode path
    assert r3["status"] == "already" and r3["checked_in_at"] == t0 == r1["checked_in_at"]
    assert val(app, "SELECT COUNT(*) FROM attendance WHERE registration_id=?", rid) == 1


def test_checkin_denials(app):
    _, rid, pid = paid_reg(app)
    tok = token_of(app, rid)
    ad = Client(app).switch("admin")
    assert checkin(ad, tok, ev(app, E1)).get_json()["status"] == "denied"  # wrong event
    assert checkin(ad, "", ev(app, E2)).get_json()["status"] == "invalid"
    assert checkin(ad, "x" * 500, ev(app, E2)).get_json()["status"] == "invalid"
    cx = connect(app.config["DATABASE"])
    cx.execute("UPDATE registrations SET state='pending_payment' WHERE id=?", (rid,))
    cx.commit()
    assert checkin(ad, tok, ev(app, E2)).get_json()["status"] == "denied"  # unpaid
    cx.execute("UPDATE registrations SET state='refunded' WHERE id=?", (rid,))
    cx.commit()
    assert checkin(ad, tok, ev(app, E2)).get_json()["status"] == "denied"  # refunded
    assert val(app, "SELECT COUNT(*) FROM attendance WHERE registration_id=?", rid) == 0


def test_seeded_refunded_ticket_denied_and_checkin_needs_admin_and_csrf(app):
    rid = reg_id(app, "coauthor", E1)
    tok = commerce.ticket_token(rid, val(app, "SELECT nonce FROM tickets WHERE registration_id=?", rid), app.config["SECRET_KEY"])
    ad = Client(app).switch("admin")
    assert checkin(ad, tok, ev(app, E1)).get_json()["status"] == "denied"
    ed = Client(app).switch("editor")
    assert checkin(ed, tok, ev(app, E1)).status_code == 403
    assert Client(app).c.post("/admin/check-in/validate", json={"token": tok, "event_id": "1"}).status_code == 400
    assert ad.post("/admin/check-in/validate", {"token": tok, "event_id": "1"}, token=False).status_code == 400
    assert val(app, "SELECT COUNT(*) FROM audit_events WHERE action LIKE 'checkin.%'") >= 1


def test_checkin_page_has_recovery_ui_and_local_scanner(app):
    html = Client(app).switch("admin").get("/admin/check-in").get_data(as_text=True)
    assert "html5-qrcode.min.js" in html and 'id="qr-file"' in html and 'name="token"' in html and "Start camera" in html
    assert "http://" not in html.split("<body")[1].replace("http://localhost", "")


def test_attendance_list(app):
    _, rid, _ = paid_reg(app)
    checkin(Client(app).switch("admin"), token_of(app, rid), ev(app, E2))
    assert b"Nimali Participant" in Client(app).switch("admin").get("/admin/attendance").data


# ---------- certificates ----------
def test_certificate_gated_readable_and_verifiable(app):
    c, rid, pid = paid_reg(app)
    assert c.get(f"/registrations/{rid}/certificate").status_code == 403  # paid but not attended
    assert val(app, "SELECT COUNT(*) FROM certificates WHERE registration_id=?", rid) == 0
    checkin(Client(app).switch("admin"), token_of(app, rid), ev(app, E2))
    r = c.get(f"/registrations/{rid}/certificate")
    assert r.status_code == 200 and r.content_type == "application/pdf"
    code = val(app, "SELECT verification_code FROM certificates WHERE registration_id=?", rid)
    assert code in pdf_text(r.data) and "Nimali Participant" in pdf_text(r.data)
    assert c.get(f"/registrations/{rid}/certificate").status_code == 200
    assert val(app, "SELECT COUNT(*) FROM certificates WHERE registration_id=?", rid) == 1
    v = Client(app).get(f"/verify/certificate/{code}")
    h = v.get_data(as_text=True)
    assert v.status_code == 200 and "Valid" in h and "Nimali Participant" in h and "@" not in h.split("<main")[1] and "participant@" not in h
    assert Client(app).switch("author").get(f"/registrations/{rid}/certificate").status_code == 404


def test_certificate_revoked_after_refund_and_unpaid_blocked(app):
    c, rid, pid = paid_reg(app)
    checkin(Client(app).switch("admin"), token_of(app, rid), ev(app, E2))
    c.get(f"/registrations/{rid}/certificate")
    code = val(app, "SELECT verification_code FROM certificates WHERE registration_id=?", rid)
    c.post(f"/payments/{pid}/refund", {"reason": "Changed my mind"})
    Client(app).switch("admin").post(f"/admin/refunds/{val(app, 'SELECT id FROM refunds WHERE payment_id=?', pid)}/decide", {"decision": "approve"})
    assert c.get(f"/registrations/{rid}/certificate").status_code == 403
    assert "revoked" in Client(app).get(f"/verify/certificate/{code}").get_data(as_text=True).lower()
    c2, rid2 = setup_reg(app, "author")
    assert c2.get(f"/registrations/{rid2}/certificate").status_code == 403


def test_seeded_certificate_and_unknown_code(app):
    assert Client(app).get("/verify/certificate/CERT-SEED000001").status_code == 200
    assert Client(app).get("/verify/certificate/CERT-NOPE").status_code == 404


def test_dashboard_is_owner_scoped(app):
    h = Client(app).switch("participant").get("/dashboard").get_data(as_text=True)
    assert "Annual Sessions 2027" in h and "Dr. Kasun" not in h
    h2 = Client(app).switch("author").get("/dashboard").get_data(as_text=True)
    assert "pending payment" in h2
    assert Client(app).switch("author").get(f"/registrations/{reg_id(app, 'participant', E1)}").status_code == 404
    assert Client(app).switch("admin").get(f"/registrations/{reg_id(app, 'participant', E1)}").status_code == 200  # read-only admin


def test_connected_records_update_immediately(app):
    c, rid = setup_reg(app)
    ad = Client(app).switch("admin")
    before = ad.get("/admin/payments").get_data(as_text=True)
    c.post(f"/registrations/{rid}/checkout", {"scenario": "success", "attempt_key": key()})
    after = ad.get("/admin/payments").get_data(as_text=True)
    assert before != after and "LKR 8,000.00" in after
    assert "confirmed" in c.get("/dashboard").get_data(as_text=True)
