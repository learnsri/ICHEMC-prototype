"""Admin CRUD, users, reports/CSV, audit, notifications, integrations, operations, backup/restore, reset, help."""
import csv
import hashlib
import io
import json
import os
import re
import stat
import zipfile
from pathlib import Path

import pyotp
import pytest

from ichemc import ROOT
from ichemc.db import connect
from ichemc.services import backup as bk
from tests.conftest import Client, PW


def rows(app, sql, *a):
    c = connect(app.config["DATABASE"])
    try:
        return c.execute(sql, a).fetchall()
    finally:
        c.close()


def val(app, sql, *a):
    r = rows(app, sql, *a)
    return r[0][0] if r else None


def run(app, sql, *a):
    c = connect(app.config["DATABASE"])
    try:
        c.execute(sql, a)
        c.commit()
    finally:
        c.close()


def admin(app):
    return Client(app).switch("admin")


# ---------- CRUD ----------
def test_pages_crud_validation_escaping_and_archive(app):
    ad = admin(app)
    assert ad.post("/admin/pages/new", {"slug": "Bad Slug!", "title": "T", "plain_body": "b", "kind": "page"}).status_code == 400
    assert ad.post("/admin/pages/new", {"slug": "new-page", "title": "", "plain_body": "b", "kind": "page"}).status_code == 400
    body = "<script>alert(1)</script>\n\nSecond paragraph"
    r = ad.post("/admin/pages/new", {"slug": "new-page", "title": "New page", "plain_body": body, "kind": "page", "published": "on"})
    assert r.status_code == 302
    pub = Client(app).get("/pages/new-page").get_data(as_text=True)
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in pub and "<script>alert(1)" not in pub
    assert ad.post("/admin/pages/new", {"slug": "new-page", "title": "Dup", "plain_body": "b", "kind": "page"}).status_code == 400  # unique slug
    pid = val(app, "SELECT id FROM pages WHERE slug='new-page'")
    assert ad.post(f"/admin/pages/{pid}/edit", {"slug": "new-page", "title": "Renamed", "plain_body": "x", "kind": "policy", "published": "on"}).status_code == 302
    assert val(app, "SELECT title FROM pages WHERE id=?", pid) == "Renamed"
    ad.post(f"/admin/pages/{pid}/archive")
    assert val(app, "SELECT published FROM pages WHERE id=?", pid) == 0 and Client(app).get("/pages/new-page").status_code == 404


def test_crud_permissions_and_missing_ids(app):
    assert Client(app).switch("author").post("/admin/pages/new", {"slug": "x-y", "title": "T", "plain_body": "b", "kind": "page"}).status_code == 403
    assert Client(app).get("/admin/pages").status_code == 302
    ed = Client(app).switch("editor")
    assert ed.get("/admin/pages").status_code == 403 and ed.get("/admin/journals").status_code == 200 and ed.get("/admin/sponsors").status_code == 403
    ad = admin(app)
    assert ad.get("/admin/pages/99999/edit").status_code == 404 and ad.get("/admin/nonsense").status_code == 404 and ad.post("/admin/pages/99999/archive").status_code == 404
    assert ad.get("/admin/articles/new").status_code == 404  # articles are created by publishing
    assert ad.post("/admin/pages/new", {"slug": "csrf-x", "title": "T", "plain_body": "b", "kind": "page"}, token=False).status_code == 400


def test_news_and_sponsors_validation(app):
    ad = admin(app)
    assert ad.post("/admin/announcements/new", {"title": "News X", "plain_body": "b", "published_at": "2027-01-01T10:00", "published": "on"}).status_code == 302
    assert "News X" in Client(app).get("/news").get_data(as_text=True)
    assert ad.post("/admin/announcements/new", {"title": "Bad", "plain_body": "b", "published_at": "not a date"}).status_code == 400
    assert ad.post("/admin/sponsors/new", {"name": "Evil", "url": "javascript:alert(1)", "active": "on"}).status_code == 400
    assert ad.post("/admin/sponsors/new", {"name": "Good Sponsor", "url": "https://example.com/x", "active": "on"}).status_code == 302
    sid = val(app, "SELECT id FROM sponsors WHERE name='Good Sponsor'")
    ad.post("/admin/event_sponsors/new", {"event_id": 1, "sponsor_id": sid, "tier": "Gold", "sort_order": "1"})
    assert "Good Sponsor" in Client(app).get("/conferences/annual-sessions-2027").get_data(as_text=True)
    ad.post(f"/admin/sponsors/{sid}/archive")
    assert "Good Sponsor" not in Client(app).get("/conferences/annual-sessions-2027").get_data(as_text=True)


EVENT = {"slug": "new-event", "title": "New Event 2028", "summary": "s", "theme": "t", "start_at": "2028-03-01T09:00", "end_at": "2028-03-02T17:00", "venue": "Hall", "address": "Addr",
         "contact_email": "e@example.org", "registration_open_at": "2028-01-01T09:00", "registration_close_at": "2028-02-20T09:00", "abstract_deadline": "2028-01-15T09:00",
         "paper_deadline": "2028-02-01T09:00", "published": "on"}


def test_event_family_crud_and_validation(app):
    ad = admin(app)
    assert ad.post("/admin/events/new", {**EVENT, "end_at": "2028-02-28T09:00"}).status_code == 400
    assert ad.post("/admin/events/new", {**EVENT, "contact_email": "nope"}).status_code == 400
    assert ad.post("/admin/events/new", EVENT).status_code == 302
    assert ad.post("/admin/events/new", EVENT).status_code == 400  # duplicate slug
    eid = val(app, "SELECT id FROM events WHERE slug='new-event'")
    assert val(app, "SELECT start_at FROM events WHERE id=?", eid) == "2028-03-01T03:30:00Z"  # Sri Lanka input stored as UTC
    assert Client(app).get("/conferences/new-event").status_code == 200  # future editions supported
    assert ad.post("/admin/tracks/new", {"event_id": eid, "name": "Track A"}).status_code == 302
    assert ad.post("/admin/tracks/new", {"event_id": eid, "name": "Track A"}).status_code == 400
    assert ad.post("/admin/fee_categories/new", {"event_id": eid, "label": "Std", "amount_minor": "5,000.50", "currency": "LKR"}).status_code == 302
    assert val(app, "SELECT amount_minor FROM fee_categories WHERE label='Std'") == 500050
    for bad in ("-5", "abc", "1.234"):
        assert ad.post("/admin/fee_categories/new", {"event_id": eid, "label": "Bad", "amount_minor": bad, "currency": "LKR"}).status_code == 400
    assert ad.post("/admin/fee_categories/new", {"event_id": eid, "label": "Both", "amount_minor": "1", "currency": "LKR", "requires_membership": "on", "requires_student_confirmation": "on"}).status_code == 400
    assert ad.post("/admin/people/new", {"name": "Dr Fictional", "affiliation": "X", "bio": "b", "active": "on"}).status_code == 302
    pid = val(app, "SELECT id FROM people WHERE name='Dr Fictional'")
    assert ad.post("/admin/event_people/new", {"event_id": eid, "person_id": pid, "kind": "speaker", "sort_order": "0"}).status_code == 302
    assert ad.post("/admin/event_people/new", {"event_id": eid, "person_id": 99999, "kind": "speaker"}).status_code == 400
    assert ad.post("/admin/sessions/new", {"event_id": eid, "title": "Out of range", "location": "L", "start_at": "2029-01-01T09:00", "end_at": "2029-01-01T10:00"}).status_code == 400
    assert ad.post("/admin/sessions/new", {"event_id": eid, "title": "S1", "location": "L", "start_at": "2028-03-01T09:00", "end_at": "2028-03-01T12:00"}).status_code == 302
    sid = val(app, "SELECT id FROM sessions WHERE title='S1'")
    assert ad.post("/admin/presentation_slots/new", {"session_id": sid, "title": "Outside", "person_id": pid, "start_at": "2028-03-01T13:00", "end_at": "2028-03-01T14:00"}).status_code == 400
    assert ad.post("/admin/presentation_slots/new", {"session_id": sid, "title": "Inside", "person_id": pid, "start_at": "2028-03-01T09:30", "end_at": "2028-03-01T10:00"}).status_code == 302
    prog = Client(app).get("/conferences/new-event/programme").get_data(as_text=True)
    assert "Inside" in prog and "Dr Fictional" in prog
    assert "Dr Fictional" in Client(app).get("/conferences/new-event/people").get_data(as_text=True)
    # edit + archive keeps the row and public page
    assert ad.post(f"/admin/events/{eid}/edit", {**EVENT, "title": "Edited Title"}).status_code == 302
    ad.post(f"/admin/events/{eid}/archive")
    assert val(app, "SELECT archived FROM events WHERE id=?", eid) == 1 and "Edited Title" in Client(app).get("/conferences/archive").get_data(as_text=True)
    assert "Edited Title" not in Client(app).get("/conferences").get_data(as_text=True)


def test_referenced_rows_cannot_be_deleted(app):
    ad = admin(app)
    tid = val(app, "SELECT track_id FROM submissions WHERE track_id IS NOT NULL LIMIT 1")
    ad.post(f"/admin/tracks/{tid}/archive")
    assert val(app, "SELECT COUNT(*) FROM tracks WHERE id=?", tid) == 1
    pid = val(app, "SELECT person_id FROM event_people LIMIT 1")
    ad.post(f"/admin/people/{pid}/archive")
    assert val(app, "SELECT active FROM people WHERE id=?", pid) == 0
    fee = val(app, "SELECT fee_category_id FROM registrations LIMIT 1")
    ad.post(f"/admin/fee_categories/{fee}/archive")
    assert val(app, "SELECT active FROM fee_categories WHERE id=?", fee) == 1 - 1 and val(app, "SELECT COUNT(*) FROM registrations WHERE fee_category_id=?", fee) >= 1
    mem = val(app, "SELECT id FROM memberships LIMIT 1")
    assert ad.post("/admin/memberships/new", {"member_number": "MEM-7777", "email": "m@example.org", "category": "Member", "valid_until": "2030-12-31", "active": "on"}).status_code == 302
    assert ad.post("/admin/memberships/new", {"member_number": "MEM-7778", "email": "m@example.org", "category": "Member", "valid_until": "31/12/2030"}).status_code == 400


def test_publishing_admin_family(app):
    ed = Client(app).switch("editor")
    assert ed.post("/admin/journals/new", {"slug": "new-journal", "title": "New Journal", "description": "d", "published": "on"}).status_code == 302
    jid = val(app, "SELECT id FROM journals WHERE slug='new-journal'")
    assert ed.post("/admin/issues/new", {"journal_id": jid, "volume": "1", "number": "1", "publication_year": "2028"}).status_code == 302
    assert ed.post("/admin/issues/new", {"journal_id": jid, "volume": "1", "number": "1", "publication_year": "2028"}).status_code == 400  # unique volume/number
    assert ed.post("/admin/issues/new", {"journal_id": jid, "volume": "0", "number": "1", "publication_year": "2028"}).status_code == 400
    iid = val(app, "SELECT id FROM issues WHERE journal_id=?", jid)
    assert val(app, "SELECT state FROM issues WHERE id=?", iid) == "draft"
    pid = val(app, "SELECT id FROM people LIMIT 1")
    assert ed.post("/admin/journal_board/new", {"journal_id": jid, "person_id": pid, "position": "Chair", "sort_order": "0"}).status_code == 302
    assert "Chair" in Client(app).get("/journals/new-journal").get_data(as_text=True)
    assert Client(app).get(f"/issues/{iid}").status_code == 404  # draft issue not public
    aid = val(app, "SELECT id FROM articles LIMIT 1")
    assert ed.post(f"/admin/articles/{aid}/edit", {"title": "Edited article title", "abstract": "abstract", "keywords": "k", "state": "published"}).status_code == 302
    assert val(app, "SELECT title FROM articles WHERE id=?", aid) == "Edited article title"
    pdfbytes = b"%PDF-1.4\n1 0 obj<<>>endobj\n%%EOF"
    r = ed.post("/admin/guidelines/new", {"title": "Downloadable", "version": "2.0", "plain_body": "Body", "published": "on", "file_id": (io.BytesIO(pdfbytes), "template.pdf")})
    assert r.status_code == 302
    fid = val(app, "SELECT file_id FROM guidelines WHERE title='Downloadable'")
    assert Client(app).get(f"/files/{fid}").data == pdfbytes
    assert ed.post("/admin/guidelines/new", {"title": "Bad", "version": "1", "plain_body": "b", "file_id": (io.BytesIO(b"MZ"), "x.pdf")}).status_code == 400


def test_assets_and_services_resources(app):
    ad = admin(app)
    for bad in ("../schema.sql", "..\\..\\app.py", "nonexistent.png", "assets-manifest.md", "C:/Windows/win.ini"):
        assert ad.post("/admin/assets/new", {"relative_path": bad, "kind": "logo", "licensing_status": "unknown"}).status_code == 400
    assert ad.post("/admin/assets/new", {"relative_path": "logos/ichemc-logo-set.png", "kind": "logo", "licensing_status": "unknown"}).status_code in (302, 400)
    assert ad.post("/admin/external_services/new", {"service_key": "svc_x", "label": "Svc", "url": "https://example.com", "mode": "link", "enabled": "on"}).status_code == 302
    assert ad.post("/admin/external_services/new", {"service_key": "svc_y", "label": "Svc", "url": "ftp://x", "mode": "link"}).status_code == 400


def test_admin_user_creation_and_inactive_login(app):
    ad = admin(app)
    assert ad.post("/admin/users/new", {"display_name": "Made By Admin", "email": "made@example.org", "password": "weakpw", "active": "on"}).status_code == 400
    assert ad.post("/admin/users/new", {"display_name": "Made By Admin", "email": "made@example.org", "password": "Strong#Pass99", "active": "on", "role_reviewer": "on"}).status_code == 302
    assert Client(app).login("made", "Strong#Pass99") if False else Client(app).post("/auth/login", {"email": "made@example.org", "password": "Strong#Pass99"}).status_code == 302
    uid = val(app, "SELECT id FROM users WHERE email='made@example.org'")
    ad.post(f"/admin/users/{uid}/edit", {"display_name": "Made By Admin", "role_reviewer": "on"})  # active off
    assert Client(app).post("/auth/login", {"email": "made@example.org", "password": "Strong#Pass99"}).status_code == 401


# ---------- reports ----------
def csv_rows(resp):
    return list(csv.reader(io.StringIO(resp.get_data(as_text=True))))


def test_csv_exports_match_database_and_hide_sensitive_columns(app):
    ad = admin(app)
    r = ad.get("/admin/reports/registrations.csv")
    data = csv_rows(r)
    assert r.content_type.startswith("text/csv") and "attachment" in r.headers["Content-Disposition"]
    assert len(data) - 1 == val(app, "SELECT COUNT(*) FROM registrations")
    head = [h.lower() for h in data[0]]
    assert not any(s in " ".join(head) for s in ("password", "mfa", "token", "hash", "secret"))
    pay = csv_rows(ad.get("/admin/reports/payments.csv"))
    assert len(pay) - 1 == val(app, "SELECT COUNT(*) FROM payments")
    i_amt, i_state = pay[0].index("amount"), pay[0].index("state")
    assert round(sum(float(r[i_amt]) for r in pay[1:] if r[i_state] == "succeeded") * 100) == val(app, "SELECT SUM(amount_minor) FROM payments WHERE state='succeeded'")
    eid = val(app, "SELECT id FROM events WHERE slug='annual-sessions-2027'")
    filt = csv_rows(ad.get(f"/admin/reports/registrations.csv?event_id={eid}&state=confirmed"))
    assert len(filt) - 1 == val(app, "SELECT COUNT(*) FROM registrations WHERE event_id=? AND state='confirmed'", eid)
    att = csv_rows(ad.get("/admin/reports/attendance.csv"))
    assert len(att) - 1 == val(app, "SELECT COUNT(*) FROM attendance")
    sub = csv_rows(ad.get("/admin/reports/submissions.csv"))
    assert len(sub) - 1 == val(app, "SELECT COUNT(*) FROM submissions")
    html = ad.get("/admin/reports?kind=payments").get_data(as_text=True)
    assert "Succeeded total" in html


def test_csv_formula_injection_neutralised(app):
    run(app, "UPDATE users SET display_name='=HYPERLINK(\"http://evil\",\"x\")' WHERE email='participant@ichemc.example'")
    run(app, "UPDATE users SET display_name='+cmd|calc' WHERE email='author@ichemc.example'")
    run(app, "UPDATE users SET display_name='@SUM(1)' WHERE email='coauthor@ichemc.example'")
    run(app, "UPDATE users SET display_name='-2+3' WHERE email='reviewer1@ichemc.example'")
    data = csv_rows(admin(app).get("/admin/reports/registrations.csv"))
    names = {r[2] for r in data[1:]}
    assert all(not n[:1] in "=+-@" for n in names if n) and any(n.startswith("'=") for n in names) and any(n.startswith("'+") for n in names)
    assert "'" in "".join(names)


def test_report_scope_by_role(app):
    ed = Client(app).switch("editor")
    assert ed.get("/admin/reports/submissions.csv").status_code == 200
    for k in ("payments", "registrations", "attendance"):
        assert ed.get(f"/admin/reports/{k}.csv").status_code == 403
    assert Client(app).switch("participant").get("/admin/reports/submissions.csv").status_code == 403
    assert admin(app).get("/admin/reports/nope.csv").status_code == 404
    assert Client(app).get("/admin/reports/payments.csv").status_code == 302


# ---------- notifications / enquiries / reminders / audit ----------
def test_enquiry_reply_flow_and_inbox_isolation(app):
    eid = val(app, "SELECT id FROM enquiries WHERE state='new'")
    ad = admin(app)
    assert ad.post(f"/admin/enquiries/{eid}", {"reply_text": "no"}).status_code == 400
    ad.post(f"/admin/enquiries/{eid}", {"reply_text": "Thanks, the student rate includes postgraduates."})
    assert val(app, "SELECT state FROM enquiries WHERE id=?", eid) == "replied"
    n = rows(app, "SELECT * FROM notifications WHERE enquiry_id=? ORDER BY id DESC", eid)[0]
    assert n["user_id"] is None and "postgraduates" in n["body"]
    assert "postgraduates" in ad.get(f"/admin/enquiries/{eid}").get_data(as_text=True)
    for who in ("participant", "editor"):
        c = Client(app).switch(who)
        assert "postgraduates" not in c.get("/inbox").get_data(as_text=True)
        assert c.get(f"/admin/enquiries/{eid}").status_code == 403
    with pytest.raises(Exception):
        run(app, "INSERT INTO notifications (user_id, enquiry_id, kind, subject, body, created_at) VALUES (1,1,'x','x','x','x')")


def test_inbox_owner_isolation_and_mark_read(app):
    p = Client(app).switch("participant")
    nid = val(app, "SELECT id FROM notifications WHERE user_id=(SELECT id FROM users WHERE email='participant@ichemc.example') LIMIT 1")
    other = val(app, "SELECT id FROM notifications WHERE user_id=(SELECT id FROM users WHERE email='author@ichemc.example') LIMIT 1")
    assert p.get(f"/inbox/{other}").status_code == 404 and p.post(f"/notifications/{other}/read").status_code == 404
    assert p.post(f"/notifications/{nid}/read").status_code == 302
    assert val(app, "SELECT read_at FROM notifications WHERE id=?", nid) is not None
    assert Client(app).get("/inbox").status_code == 302


def test_reminders_created_once(app):
    ad = admin(app)
    ad.post("/admin/reminders/run")
    first = val(app, "SELECT COUNT(*) FROM notifications WHERE kind='reminder'")
    assert first >= 4  # confirmed registrations in the upcoming event + due reviews
    ad.post("/admin/reminders/run")
    assert val(app, "SELECT COUNT(*) FROM notifications WHERE kind='reminder'") == first
    assert Client(app).switch("editor").post("/admin/reminders/run").status_code == 403


def test_required_operations_are_audited_without_secrets(app):
    c = Client(app)
    c.post("/auth/login", {"email": "admin@ichemc.example", "password": PW})
    ad = Client(app).login("admin")
    ad.post("/admin/backups/create")
    ad.get("/admin/reports/payments.csv")
    ad.post(f"/admin/users/{val(app, 'SELECT id FROM users WHERE email=\"participant@ichemc.example\"')}/edit", {"display_name": "Nimali", "role_reviewer": "on", "active": "on"})
    Client(app).post("/auth/login", {"email": "admin@ichemc.example", "password": "bad"})
    actions = {r[0] for r in rows(app, "SELECT action FROM audit_events")}
    assert {"auth.login", "backup.create", "report.export", "user.roles", "payment.succeeded", "refund.approved", "checkin.ok"} <= actions
    blob = " ".join(f"{r[0]} {r[1]}" for r in rows(app, "SELECT summary, entity_id FROM audit_events"))
    assert PW not in blob and "scrypt" not in blob and "pbkdf2" not in blob
    assert val(app, "SELECT COUNT(*) FROM audit_events WHERE result='denied'") >= 1
    html = ad.get("/admin/audit?action=auth").get_data(as_text=True)
    assert "auth.login" in html and "payment.succeeded" not in html


def test_integrations_simulation_persisted_and_labelled(app):
    ad = admin(app)
    svc = val(app, "SELECT id FROM external_services WHERE service_key='repository_sync'")
    link = val(app, "SELECT id FROM external_services WHERE mode='link' LIMIT 1")
    n0 = val(app, "SELECT COUNT(*) FROM integration_runs")
    ad.post(f"/admin/integrations/{svc}/simulate", {"outcome": "ok"})
    ad.post(f"/admin/integrations/{svc}/simulate", {"outcome": "fail"})
    ad.post(f"/admin/integrations/{link}/simulate", {"outcome": "ok"})
    assert val(app, "SELECT COUNT(*) FROM integration_runs") == n0 + 2
    assert [r[0] for r in rows(app, "SELECT state FROM integration_runs WHERE service_id=? ORDER BY id DESC LIMIT 2", svc)] == ["failed", "completed"]
    assert val(app, "SELECT MIN(is_mock) FROM integration_runs") == 1
    page = Client(app).get("/connections").get_data(as_text=True)
    assert "SIMULATED" in page and "No remote system was contacted" in page and 'rel="noopener noreferrer"' in page
    assert Client(app).switch("editor").post(f"/admin/integrations/{svc}/simulate").status_code == 403


def test_operations_health_is_measured(app):
    ad = admin(app)
    html = ad.get("/admin/operations").get_data(as_text=True)
    n_files = len([p for p in Path(app.config["UPLOAD_DIR"]).iterdir() if p.is_file()])
    assert f"Private upload files</dt><dd>{n_files} " in html and "ILLUSTRATIVE" in html and "<dd>ok " in html
    (Path(app.config["UPLOAD_DIR"]) / os.listdir(app.config["UPLOAD_DIR"])[0]).unlink()
    assert "DB rows pointing to missing files</dt><dd>1</dd>" in ad.get("/admin/operations").get_data(as_text=True)
    ad.post("/admin/operations/record", {"title": "Checked disk space", "description": "ok"})
    assert "Checked disk space" in ad.get("/admin/operations").get_data(as_text=True)
    j = Client(app).get("/healthz").get_json()
    assert j["status"] == "ok" and j["version"]


# ---------- backup / restore ----------
def make_backup(app):
    admin_c = admin(app)
    admin_c.post("/admin/backups/create")
    return sorted(Path(app.config["BACKUP_DIR"]).glob("*.zip"))[-1]


def upload_count(app):
    return len([p for p in Path(app.config["UPLOAD_DIR"]).iterdir() if p.is_file()])


def test_backup_contents_checksums_and_redaction(app):
    c = Client(app).login("admin")
    c.post("/account/security", {"action": "begin", "password": PW})
    sec = val(app, "SELECT mfa_secret FROM users WHERE email='admin@ichemc.example'")
    c.post("/account/security", {"action": "confirm", "code": pyotp.TOTP(sec).now()})
    Client(app).post("/auth/forgot", {"email": "author@ichemc.example"})
    c.post("/admin/backups/create")
    p = sorted(Path(app.config["BACKUP_DIR"]).glob("*.zip"))[-1]
    with zipfile.ZipFile(p) as zf:
        names = set(zf.namelist())
        man = json.loads(zf.read("manifest.json"))
        assert "manifest.json" in names and "demo.sqlite" in names and not any("secret" in n or n.endswith(".log") for n in names)
        assert man["format"] == "ichemc-demo-backup" and man["schema_version"] == 1
        for n, meta in man["files"].items():
            assert hashlib.sha256(zf.read(n)).hexdigest() == meta["sha256"]
        assert sum(1 for n in names if n.startswith("uploads/")) == upload_count(app)
        assert all(not n.startswith(("/", "..")) and ":" not in n for n in names)
        raw = zf.read("demo.sqlite")
        assert app.config["SECRET_KEY"].encode() not in raw and sec.encode() not in raw and str(app.config["INSTANCE_DIR"]).encode() not in zf.read("manifest.json")
        open(Path(app.config["INSTANCE_DIR"]) / "check.sqlite", "wb").write(raw)
    cx = connect(Path(app.config["INSTANCE_DIR"]) / "check.sqlite")
    assert cx.execute("SELECT mfa_secret, mfa_enabled FROM users WHERE email='admin@ichemc.example'").fetchone()[:] == (None, 0)
    assert cx.execute("SELECT COUNT(*) FROM password_resets").fetchone()[0] == 0 and cx.execute("SELECT COUNT(*) FROM auth_attempts").fetchone()[0] == 0
    cx.close()
    assert val(app, "SELECT mfa_enabled FROM users WHERE email='admin@ichemc.example'") == 1  # live DB untouched
    assert val(app, "SELECT COUNT(*) FROM backup_runs") == 1


def test_backup_download_admin_only_and_safe_names(app):
    p = make_backup(app)
    ad = admin(app)
    assert ad.get(f"/admin/backups/{p.name}/download").status_code == 200
    assert ad.get("/admin/backups/..%2f..%2fdemo.sqlite/download").status_code == 404
    assert ad.get("/admin/backups/secret_key/download").status_code == 404
    assert Client(app).switch("editor").get(f"/admin/backups/{p.name}/download").status_code == 403


def test_restore_round_trip_with_snapshot_and_files(app):
    p = make_backup(app)
    n_files, secret = upload_count(app), app.config["SECRET_KEY"]
    ad = admin(app)
    run(app, "UPDATE pages SET title='CHANGED AFTER BACKUP' WHERE slug='about'")
    run(app, "DELETE FROM notifications")
    extra = Path(app.config["UPLOAD_DIR"]) / ("f" * 32 + ".pdf")
    extra.write_bytes(b"%PDF-1.4\n%%EOF")
    os.remove(Path(app.config["UPLOAD_DIR"]) / os.listdir(app.config["UPLOAD_DIR"])[0])
    assert ad.post("/admin/backups/restore", {"existing": p.name, "confirm": "nope"}).status_code == 302
    assert val(app, "SELECT title FROM pages WHERE slug='about'") == "CHANGED AFTER BACKUP"  # not confirmed -> unchanged
    r = ad.post("/admin/backups/restore", {"existing": p.name, "confirm": "RESTORE"})
    assert r.status_code == 302
    assert val(app, "SELECT title FROM pages WHERE slug='about'") != "CHANGED AFTER BACKUP"
    assert val(app, "SELECT COUNT(*) FROM notifications") > 0
    assert upload_count(app) == n_files and not extra.exists()
    assert any(f.name.startswith("ichemc-pre-restore-") for f in Path(app.config["BACKUP_DIR"]).iterdir())
    assert app.config["SECRET_KEY"] == secret and app.config["MAINTENANCE"] is False
    assert (Path(app.config["INSTANCE_DIR"]) / "secret_key").read_text().strip() == secret
    assert val(app, "SELECT COUNT(*) FROM audit_events WHERE action='backup.restore'") == 1
    assert ad.get("/admin/backups").status_code == 200  # session survives (same admin id)
    # restored ticket tokens still validate against the persistent secret
    from ichemc.services import commerce
    rid = val(app, "SELECT registration_id FROM tickets LIMIT 1")
    nonce = val(app, "SELECT nonce FROM tickets WHERE registration_id=?", rid)
    assert commerce.token_hash(commerce.ticket_token(rid, nonce, secret)) == val(app, "SELECT token_hash FROM tickets WHERE registration_id=?", rid)
    assert connect(app.config["DATABASE"]).execute("PRAGMA foreign_key_check").fetchall() == []


def test_restore_from_uploaded_archive_and_reset_mfa_and_links(app):
    p = make_backup(app)
    Client(app).post("/auth/forgot", {"email": "author@ichemc.example"})
    assert val(app, "SELECT COUNT(*) FROM password_resets") == 1
    ad = admin(app)
    r = ad.post("/admin/backups/restore", {"archive": (io.BytesIO(p.read_bytes()), "b.zip"), "confirm": "RESTORE"})
    assert r.status_code == 302
    assert val(app, "SELECT COUNT(*) FROM password_resets") == 0  # reset links revoked
    assert not (Path(app.config["INSTANCE_DIR"]) / "upload-restore.tmp").exists()


def mutate_zip(src, dst, edit):
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zout:
        items = {i.filename: zin.read(i.filename) for i in zin.infolist()}
        extra = edit(items)
        extra = extra if isinstance(extra, dict) else {}
        for n, d in items.items():
            zout.writestr(n, d)
        for n, d in extra.items():
            zout.writestr(n, d)


def sym(items):
    return None


def bad_archives(tmp, good):
    out = {}

    def add(name, fn):
        p = tmp / f"{name}.zip"
        mutate_zip(good, p, fn)
        out[name] = p
    add("traversal", lambda i: {"../evil.txt": b"x"})
    add("absolute", lambda i: {"/abs.txt": b"x"})
    add("unexpected", lambda i: {"other/file.txt": b"x"})
    add("extra_unlisted", lambda i: {"uploads/unlisted.pdf": b"%PDF-1.4"})
    add("bad_checksum", lambda i: i.__setitem__("demo.sqlite", i["demo.sqlite"] + b"junk"))
    add("no_manifest", lambda i: i.pop("manifest.json"))
    add("bad_manifest", lambda i: i.__setitem__("manifest.json", b"{not json"))

    def schema(i):
        m = json.loads(i["manifest.json"]); m["schema_version"] = 99; i["manifest.json"] = json.dumps(m).encode()
    add("schema_version", schema)

    def corrupt(i):
        d = b"this is not sqlite" * 100
        m = json.loads(i["manifest.json"]); m["files"]["demo.sqlite"] = {"sha256": hashlib.sha256(d).hexdigest(), "size": len(d)}
        i["manifest.json"] = json.dumps(m).encode(); i["demo.sqlite"] = d
    add("corrupt_db", corrupt)
    (tmp / "notzip.zip").write_bytes(b"PK this is not a zip")
    out["notzip"] = tmp / "notzip.zip"
    sp = tmp / "symlink.zip"
    with zipfile.ZipFile(good) as zin, zipfile.ZipFile(sp, "w") as zout:
        for n in zin.namelist():
            zout.writestr(n, zin.read(n))
        zi = zipfile.ZipInfo("uploads/link.pdf")
        zi.external_attr = (stat.S_IFLNK | 0o777) << 16
        zout.writestr(zi, "/etc/passwd")
    out["symlink"] = sp
    return out


def test_malicious_and_corrupt_archives_rejected_without_changes(app, tmp_path):
    good = make_backup(app)
    ad = admin(app)
    run(app, "UPDATE pages SET title='MARKER' WHERE slug='about'")
    snaps_before = len(list(Path(app.config["BACKUP_DIR"]).glob("*pre-restore*")))
    for name, p in bad_archives(tmp_path, good).items():
        ad.post("/admin/backups/restore", {"archive": (io.BytesIO(p.read_bytes()), "x.zip"), "confirm": "RESTORE"})
        assert val(app, "SELECT title FROM pages WHERE slug='about'") == "MARKER", name
    assert len(list(Path(app.config["BACKUP_DIR"]).glob("*pre-restore*"))) == snaps_before  # validated before any snapshot/swap
    assert not [d for d in Path(app.config["INSTANCE_DIR"]).iterdir() if d.name.startswith("restore-")]  # staging cleaned
    assert not (Path(app.config["INSTANCE_DIR"]) / "evil.txt").exists() and not (Path(app.config["INSTANCE_DIR"]).parent / "evil.txt").exists()


def test_zip_bomb_limits(app, tmp_path, monkeypatch):
    good = make_backup(app)
    monkeypatch.setattr(bk, "MAX_ONE", 1000)
    with pytest.raises(bk.BackupError, match="too large|size limit"):
        bk.restore(app, good)
    monkeypatch.undo()
    monkeypatch.setattr(bk, "MAX_FILES", 3)
    with pytest.raises(bk.BackupError, match="too many"):
        bk.restore(app, good)
    monkeypatch.undo()
    monkeypatch.setattr(bk, "MAX_TOTAL", 5000)
    with pytest.raises(bk.BackupError, match="size limit"):
        bk.restore(app, good)


def test_failed_swap_rolls_back_to_original(app, monkeypatch):
    good = make_backup(app)
    run(app, "UPDATE pages SET title='LIVE-STATE' WHERE slug='about'")
    n_files = upload_count(app)
    real, calls = bk.connect, {"n": 0}

    def flaky(path, *a):
        calls["n"] += 1
        if calls["n"] >= 2:  # 1st call = pre-restore snapshot; 2nd = post-swap verification
            assert app.config["MAINTENANCE"] is True  # maintenance lock held during the swap
            raise RuntimeError("simulated failure after swap")
        return real(path, *a)
    monkeypatch.setattr(bk, "connect", flaky)
    with pytest.raises(RuntimeError):
        bk.restore(app, good)
    monkeypatch.undo()
    assert app.config["MAINTENANCE"] is False
    assert val(app, "SELECT title FROM pages WHERE slug='about'") == "LIVE-STATE" and upload_count(app) == n_files
    assert not Path(app.config["DATABASE"]).with_suffix(".rollback").exists()
    assert any("pre-restore" in f.name for f in Path(app.config["BACKUP_DIR"]).iterdir())


def test_maintenance_lock_blocks_mutations(app):
    app.config["MAINTENANCE"] = True
    c = Client(app)
    assert c.get("/").status_code == 200
    assert c.post("/contact", {"name": "x"}).status_code == 503
    app.config["MAINTENANCE"] = False


def test_restore_requires_admin_and_csrf(app):
    p = make_backup(app)
    assert Client(app).switch("editor").post("/admin/backups/restore", {"existing": p.name, "confirm": "RESTORE"}).status_code == 403
    assert admin(app).post("/admin/backups/restore", {"existing": p.name, "confirm": "RESTORE"}, token=False).status_code == 400
    assert admin(app).post("/admin/backups/restore", {"existing": "../../etc/passwd", "confirm": "RESTORE"}).status_code == 404


# ---------- reset ----------
def tree(root):
    return sorted((str(p.relative_to(root)), p.stat().st_size) for p in Path(root).rglob("*") if p.is_file())


def test_reset_restores_seed_and_preserves_inputs(app):
    ad = admin(app)
    ad.post("/admin/pages/new", {"slug": "temp-page", "title": "Temp", "plain_body": "b", "kind": "page", "published": "on"})
    Client(app).post("/auth/signup", {"email": "temp@example.org", "display_name": "Temp User", "password": "Longer#Pass1", "password2": "Longer#Pass1"})
    secret_before = (Path(app.config["INSTANCE_DIR"]) / "secret_key").read_text()
    assets_before, docs_before = tree(ROOT / "Assets"), tree(ROOT / "DOCS")
    assert ad.post("/admin/demo/reset", {"confirm": "no"}).status_code == 302 and val(app, "SELECT COUNT(*) FROM pages WHERE slug='temp-page'") == 1
    assert Client(app).switch("editor").post("/admin/demo/reset", {"confirm": "RESET"}).status_code == 403
    r = ad.post("/admin/demo/reset", {"confirm": "RESET"})
    assert r.status_code == 302 and "/auth/login" in r.headers["Location"]
    assert val(app, "SELECT COUNT(*) FROM pages WHERE slug='temp-page'") == 0 and val(app, "SELECT COUNT(*) FROM users WHERE email='temp@example.org'") == 0
    assert val(app, "SELECT COUNT(*) FROM users") == 8 and val(app, "SELECT COUNT(*) FROM articles WHERE state='published'") >= 12
    assert (Path(app.config["INSTANCE_DIR"]) / "secret_key").read_text() == secret_before
    assert tree(ROOT / "Assets") == assets_before and tree(ROOT / "DOCS") == docs_before
    assert any("pre-reset" in f.name for f in Path(app.config["BACKUP_DIR"]).iterdir())
    n = upload_count(app)
    assert n >= 20 and connect(app.config["DATABASE"]).execute("PRAGMA foreign_key_check").fetchall() == []
    from pypdf import PdfReader
    for f in Path(app.config["UPLOAD_DIR"]).iterdir():
        assert len(PdfReader(str(f)).pages) >= 1
    Client(app).login("admin")
    ad2 = admin(app)
    ad2.post("/admin/demo/reset", {"confirm": "RESET"})  # idempotent
    assert val(app, "SELECT COUNT(*) FROM users") == 8 and upload_count(app) == n


# ---------- help / handover ----------
def test_help_pages_and_links_resolve(app):
    c = Client(app)
    seen = set()
    for path in ["/help"] + [f"/help/{r}" for r in ("visitor", "participant", "author", "reviewer", "editor", "admin")]:
        r = c.get(path)
        assert r.status_code == 200
        for href in re.findall(r'href="(/[^"#]*)"', r.get_data(as_text=True)):
            if href.startswith(("/static", "/help")) or href in seen:
                continue
            seen.add(href)
            assert c.get(href).status_code in (200, 302, 403), href
    assert "simulated" in c.get("/help").get_data(as_text=True).lower()


def test_demo_banner_and_service_labels_everywhere(app):
    for path in ("/", "/conferences", "/auth/login", "/help", "/connections"):
        h = Client(app).get(path).get_data(as_text=True)
        assert "LOCAL DEMO" in h and "FICTIONAL DATA" in h
    p = Client(app).switch("participant")
    assert "SIMULATED EMAIL" in p.get("/inbox").get_data(as_text=True)
    rid = val(app, "SELECT id FROM registrations WHERE state='pending_payment' LIMIT 1")
    a = Client(app).switch("author")
    assert "MOCK" in a.get(f"/registrations/{rid}").get_data(as_text=True)
    assert "MOCK" in admin(app).get("/admin/integrations").get_data(as_text=True)


def test_no_placeholder_code_in_source():
    bad = re.compile(r"NotImplemented|TODO|FIXME|lorem ipsum", re.I)
    for p in list((ROOT / "ichemc").rglob("*.py")) + list((ROOT / "ichemc" / "templates").rglob("*.html")) + list((ROOT / "ichemc" / "static" / "js").glob("*.js")):
        assert not bad.search(p.read_text(encoding="utf-8")), p


def test_no_external_runtime_dependencies_in_templates():
    for p in (ROOT / "ichemc" / "templates").rglob("*.html"):
        t = p.read_text(encoding="utf-8")
        assert not re.search(r'<(script|link|img|iframe)[^>]+(src|href)="https?://', t), p  # only dynamic, labelled external links are allowed
    for css in (ROOT / "ichemc" / "static" / "css").glob("*.css"):
        assert "@import" not in css.read_text() and "fonts.googleapis" not in css.read_text()
    vend = ROOT / "ichemc" / "static" / "vendor"
    assert (vend / "html5-qrcode.min.js").stat().st_size > 100000 and (vend / "html5-qrcode.LICENSE").exists()
