"""Startup/seed, public routes, auth, roles, recovery and MFA."""
import re
import socket
import subprocess
import sys
import time
from pathlib import Path

import pyotp
import pytest

from ichemc import create_app
from ichemc.db import connect
from tests.conftest import Client, PW

ROOT = Path(__file__).resolve().parent.parent


def one(app, sql, *a):
    c = connect(app.config["DATABASE"])
    try:
        return c.execute(sql, a).fetchone()
    finally:
        c.close()


# ---------- startup / seed ----------
def test_seed_counts_and_valid_pdfs(app):
    from pypdf import PdfReader
    c = connect(app.config["DATABASE"])
    assert c.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 8
    assert c.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 3
    assert c.execute("SELECT COUNT(*) FROM articles WHERE state='published'").fetchone()[0] >= 12
    assert c.execute("SELECT COUNT(*) FROM submissions").fetchone()[0] >= 10
    states = {r[0] for r in c.execute("SELECT state FROM submissions")}
    assert {"draft", "submitted", "under_review", "revision_requested", "revised", "accepted", "rejected", "published"} <= states
    assert {r[0] for r in c.execute("SELECT state FROM payments")} == {"succeeded", "failed", "cancelled", "pending"}
    assert {r[0] for r in c.execute("SELECT state FROM registrations")} >= {"pending_payment", "confirmed", "refunded"}
    n = 0
    for (name,) in c.execute("SELECT storage_name FROM files"):
        assert len(PdfReader(str(Path(app.config["UPLOAD_DIR"]) / name)).pages) >= 1
        n += 1
    assert n >= 20
    assert c.execute("PRAGMA foreign_key_check").fetchall() == []


def test_repeat_startup_keeps_data_and_secret(app):
    c = connect(app.config["DATABASE"])
    c.execute("UPDATE pages SET title='Edited by user' WHERE slug='about'")
    c.commit()
    secret = app.config["SECRET_KEY"]
    app2 = create_app({"INSTANCE_DIR": app.config["INSTANCE_DIR"], "TESTING": True})
    assert app2.config["SECRET_KEY"] == secret
    assert one(app2, "SELECT title FROM pages WHERE slug='about'")[0] == "Edited by user"
    assert one(app2, "SELECT COUNT(*) FROM users")[0] == 8


def test_port_in_use_fails_without_fallback():
    s = socket.socket()
    try:
        s.bind(("127.0.0.1", 4179))
    except OSError:
        pytest.skip("port 4179 busy (live demo running)")
    s.listen(1)
    try:
        p = subprocess.Popen([sys.executable, "app.py"], cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        try:
            out, _ = p.communicate(timeout=60)
        finally:
            if p.poll() is None:
                p.kill()  # never leave a stray server behind
        assert p.returncode not in (0, None) and "4179" in out and "already in use" in out
    finally:
        s.close()


def test_server_binds_loopback_only_no_debug():
    src = (ROOT / "app.py").read_text()
    assert 'HOST, PORT = "127.0.0.1", 4179' in src and "debug=False" in src and "use_reloader=False" in src and "threaded=False" in src


# ---------- public ----------
PUBLIC = ["/", "/about", "/contact", "/news", "/pages/privacy", "/conferences", "/conferences/archive", "/journals", "/publications/search", "/connections",
          "/help", "/help/admin", "/auth/login", "/auth/signup", "/auth/forgot", "/healthz"]


@pytest.mark.parametrize("path", PUBLIC)
def test_public_pages_render(cl, path):
    r = cl.get(path)
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    assert "LOCAL DEMO" in html or path == "/healthz"


def test_event_journal_article_pages_and_missing_ids(app, cl):
    c = connect(app.config["DATABASE"])
    slug = c.execute("SELECT slug FROM events WHERE slug LIKE 'annual-sessions-2027'").fetchone()[0]
    for p in (f"/conferences/{slug}", f"/conferences/{slug}/programme", f"/conferences/{slug}/people", f"/conferences/{slug}/guidelines"):
        assert cl.get(p).status_code == 200
    j = c.execute("SELECT slug FROM journals").fetchone()[0]
    assert cl.get(f"/journals/{j}").status_code == 200
    i = c.execute("SELECT id FROM issues WHERE state='published' LIMIT 1").fetchone()[0]
    assert cl.get(f"/issues/{i}").status_code == 200
    a = c.execute("SELECT a.slug FROM articles a JOIN issues i ON i.id=a.issue_id WHERE i.state='published' AND a.state='published' LIMIT 1").fetchone()[0]
    r = cl.get(f"/articles/{a}")
    assert r.status_code == 200 and "MOCK" in r.get_data(as_text=True)
    for p in ("/conferences/nope", "/issues/99999", "/articles/nope", "/news/99999", "/pages/nope", "/proceedings/99999", "/verify/certificate/NOPE", "/help/nobody", "/files/99999"):
        assert cl.get(p).status_code == 404


def test_draft_issue_and_articles_hidden(app, cl):
    c = connect(app.config["DATABASE"])
    draft = c.execute("SELECT id FROM issues WHERE state='draft' LIMIT 1").fetchone()[0]
    assert cl.get(f"/issues/{draft}").status_code == 404
    hidden = c.execute("SELECT slug, approved_file_id FROM articles WHERE issue_id IN (SELECT id FROM issues WHERE state='draft')").fetchall()
    assert hidden
    for slug, fid in hidden:
        assert cl.get(f"/articles/{slug}").status_code == 404
        assert cl.get(f"/articles/{slug}/pdf").status_code == 404
        assert cl.get(f"/files/{fid}").status_code == 404
        assert slug not in cl.get("/publications/search").get_data(as_text=True)


def test_search_filters_and_empty_state(app, cl):
    c = connect(app.config["DATABASE"])
    title = c.execute("SELECT a.title FROM articles a JOIN issues i ON i.id=a.issue_id WHERE i.state='published' LIMIT 1").fetchone()[0]
    assert title in cl.get("/publications/search", query_string={"title": title[:20]}).get_data(as_text=True)
    assert "Dr. Kasun Author" in cl.get("/publications/search", query_string={"author": "Kasun"}).get_data(as_text=True)
    assert "No published articles match" in cl.get("/publications/search", query_string={"title": "zzzzqqq"}).get_data(as_text=True)
    yr = c.execute("SELECT publication_year FROM issues WHERE state='published' LIMIT 1").fetchone()[0]
    assert cl.get("/publications/search", query_string={"year": yr, "keyword": "fictional"}).status_code == 200
    assert "Clear filters" in cl.get("/publications/search", query_string={"year": "abc"}).get_data(as_text=True)
    assert "No published articles match" in cl.get("/publications/search", query_string={"title": "%_%"}).get_data(as_text=True)


def test_missing_media_falls_back_and_traversal_blocked(cl):
    r = cl.get("/media/banners/not-there.jpg")
    assert r.status_code == 302 and r.headers["Location"].endswith("fallback.svg")
    assert cl.get("/media/../app.py").status_code == 404
    assert cl.get("/media/..%2f..%2fschema.sql").status_code == 404
    assert cl.get("/media/logos/Web-ichem-logo-wht.png").status_code == 200
    assert cl.get("/media/assets-manifest.md").status_code == 404


def test_security_headers_and_untrusted_host(cl):
    r = cl.get("/")
    assert r.headers["X-Frame-Options"] == "DENY" and r.headers["X-Content-Type-Options"] == "nosniff"
    assert "script-src 'self'" in r.headers["Content-Security-Policy"] and "unsafe-inline" not in r.headers["Content-Security-Policy"].split("script-src")[1].split(";")[0]
    r = cl.get("/", headers={"Host": "evil.example.com"})
    assert r.status_code == 400


def test_contact_validation_and_persistence(app, cl):
    r = cl.post("/contact", {"name": "A", "email": "bad", "subject": "x", "message": "short"})
    assert r.status_code == 400 and b"valid email" in r.data
    r = cl.post("/contact", {"name": "Test Visitor", "email": "v@example.org", "subject": "Hello there", "message": "A sufficiently long message."})
    assert r.status_code == 200 and b"Thank you" in r.data
    assert one(app, "SELECT COUNT(*) FROM enquiries WHERE email='v@example.org'")[0] == 1


def test_nav_has_breadcrumbs_dropdowns_and_skip_link(cl):
    h = cl.get("/conferences").get_data(as_text=True)
    assert 'aria-label="Breadcrumb"' in h and 'class="skip"' in h and 'aria-expanded="false"' in h and "nav-toggle" in h


# ---------- CSRF / auth ----------
def test_csrf_required_on_mutations(cl):
    r = cl.post("/auth/login", {"email": "participant@ichemc.example", "password": PW}, token=False)
    assert r.status_code == 400
    assert cl.post("/auth/logout", token=False).status_code == 400
    assert cl.post("/demo/switch", {"persona": "1"}, token=False).status_code == 400


def test_signup_validation_and_login_logout(app, cl):
    bad = cl.post("/auth/signup", {"email": "x", "display_name": "", "password": "short", "password2": "x"})
    assert bad.status_code == 400
    ok = {"email": "new.user@example.org", "display_name": "New User", "password": "Longer#Pass1", "password2": "Longer#Pass1"}
    r = cl.post("/auth/signup", ok)
    assert r.status_code == 302
    roles = {x[0] for x in connect(app.config["DATABASE"]).execute("SELECT role FROM user_roles WHERE user_id=(SELECT id FROM users WHERE email='new.user@example.org')")}
    assert roles == {"participant", "author"}
    assert cl.get("/dashboard").status_code == 200
    assert cl.post("/auth/signup", ok).status_code == 400  # duplicate email
    assert cl.get("/auth/logout").status_code == 405
    assert cl.post("/auth/logout").status_code == 302
    assert cl.get("/dashboard").status_code == 302


def test_signup_cannot_choose_role(app, cl):
    cl.post("/auth/signup", {"email": "sneaky@example.org", "display_name": "Sneaky", "password": "Longer#Pass1", "password2": "Longer#Pass1", "role_admin": "on", "role": "admin", "roles": "admin"})
    assert "admin" not in {x[0] for x in connect(app.config["DATABASE"]).execute("SELECT role FROM user_roles WHERE user_id=(SELECT id FROM users WHERE email='sneaky@example.org')")}


def test_login_failures_inactive_and_throttle(app, cl):
    assert cl.post("/auth/login", {"email": "participant@ichemc.example", "password": "wrong"}).status_code == 401
    assert cl.post("/auth/login", {"email": "inactive@ichemc.example", "password": PW}).status_code == 401
    assert cl.post("/auth/login", {"email": "ghost@example.org", "password": "x"}).status_code == 401
    for _ in range(6):
        cl.post("/auth/login", {"email": "participant@ichemc.example", "password": "wrong"})
    r = cl.post("/auth/login", {"email": "participant@ichemc.example", "password": PW})
    assert r.status_code == 401 and b"Too many" in r.data  # correct password still blocked while throttled


def test_login_next_is_local_only(cl):
    r = cl.post("/auth/login", {"email": "participant@ichemc.example", "password": PW, "next": "https://evil.example/x"})
    assert r.status_code == 302 and r.headers["Location"] == "/dashboard"
    cl2 = Client(cl.app)
    r = cl2.post("/auth/login", {"email": "participant@ichemc.example", "password": PW, "next": "//evil.example"})
    assert r.headers["Location"] == "/dashboard"


def test_protected_pages_redirect_with_next(cl):
    r = cl.get("/submissions")
    assert r.status_code == 302 and "/auth/login?next=" in r.headers["Location"]


ROLE_MATRIX = [  # (persona, path, expected status)
    ("participant", "/admin", 403), ("participant", "/editor/submissions", 403), ("participant", "/submissions", 403), ("participant", "/reviews", 403),
    ("participant", "/admin/users", 403), ("participant", "/admin/check-in", 403), ("participant", "/admin/reports", 403), ("participant", "/admin/backups", 403),
    ("author", "/submissions", 200), ("author", "/reviews", 403), ("author", "/editor/submissions", 403), ("author", "/admin/payments", 403),
    ("reviewer1", "/reviews", 200), ("reviewer1", "/submissions", 403), ("reviewer1", "/admin", 403),
    ("editor", "/editor/submissions", 200), ("editor", "/admin", 200), ("editor", "/admin/users", 403), ("editor", "/admin/backups", 403), ("editor", "/admin/events", 403),
    ("editor", "/admin/journals", 200), ("editor", "/admin/reports?kind=payments", 403), ("editor", "/admin/reports?kind=submissions", 200),
    ("admin", "/admin/users", 200), ("admin", "/admin/backups", 200), ("admin", "/admin/events", 200), ("admin", "/admin/check-in", 200), ("admin", "/admin/audit", 200),
]


@pytest.mark.parametrize("who,path,code", ROLE_MATRIX)
def test_role_matrix(cl, who, path, code):
    cl.switch(who)
    assert cl.get(path).status_code == code


def test_demo_switch_gating(app, cl):
    uid = one(app, "SELECT id FROM users WHERE email='admin@ichemc.example'")[0]
    inactive = one(app, "SELECT id FROM users WHERE email='inactive@ichemc.example'")[0]
    assert cl.post("/demo/switch", {"persona": "99999"}).status_code == 400
    assert cl.post("/demo/switch", {"persona": str(inactive)}).status_code == 400
    assert cl.post("/demo/switch", {"persona": "abc"}).status_code == 400
    assert cl.c.post("/demo/switch", data={"persona": str(uid), "csrf_token": cl.token()}, environ_base={"REMOTE_ADDR": "203.0.113.9"}).status_code == 404
    app.config["DEMO_MODE"] = False
    assert cl.post("/demo/switch", {"persona": str(uid)}).status_code == 404
    app.config["DEMO_MODE"] = True
    assert cl.post("/demo/switch", {"persona": str(uid)}).status_code == 302
    assert b"Persona login" in cl.get("/dashboard").data
    assert one(app, "SELECT COUNT(*) FROM audit_events WHERE action='demo.switch'")[0] == 1


def test_non_demo_switch_persona_is_not_a_plain_user(app, cl):
    # a user who signed up (not a seeded persona) cannot be switched to
    cl.post("/auth/signup", {"email": "plain@example.org", "display_name": "Plain", "password": "Longer#Pass1", "password2": "Longer#Pass1"})
    uid = one(app, "SELECT id FROM users WHERE email='plain@example.org'")[0]
    other = Client(app)
    assert other.post("/demo/switch", {"persona": str(uid)}).status_code == 400


def test_inactive_user_session_is_dropped(app):
    c = Client(app).switch("participant")
    cx = connect(app.config["DATABASE"])
    cx.execute("UPDATE users SET active=0 WHERE email='participant@ichemc.example'")
    cx.commit()
    assert c.get("/dashboard").status_code == 302


# ---------- admin management of users ----------
def test_last_admin_guard_and_self_protection(app):
    c = Client(app).switch("admin")
    aid = one(app, "SELECT id FROM users WHERE email='admin@ichemc.example'")[0]
    r = c.post(f"/admin/users/{aid}/edit", {"display_name": "Admin Demo", "role_editor": "on"})  # drops admin + active off
    assert r.status_code == 400
    assert one(app, "SELECT COUNT(*) FROM user_roles WHERE user_id=? AND role='admin'", aid)[0] == 1
    assert one(app, "SELECT active FROM users WHERE id=?", aid)[0] == 1
    # grant admin to someone else, then demoting them is allowed
    pid = one(app, "SELECT id FROM users WHERE email='participant@ichemc.example'")[0]
    assert c.post(f"/admin/users/{pid}/edit", {"display_name": "Nimali Participant", "role_admin": "on", "active": "on"}).status_code == 302
    assert c.post(f"/admin/users/{pid}/edit", {"display_name": "Nimali Participant", "active": "on"}).status_code == 302
    assert one(app, "SELECT COUNT(*) FROM audit_events WHERE action='user.roles'")[0] == 2


def test_non_admin_cannot_change_roles(app):
    c = Client(app).switch("editor")
    pid = one(app, "SELECT id FROM users WHERE email='participant@ichemc.example'")[0]
    assert c.post(f"/admin/users/{pid}/edit", {"display_name": "x", "role_admin": "on", "active": "on"}).status_code == 403
    assert one(app, "SELECT COUNT(*) FROM user_roles WHERE user_id=? AND role='admin'", pid)[0] == 0


# ---------- password reset ----------
def _reset_link(app, email):
    c = connect(app.config["DATABASE"])
    body = c.execute("SELECT body FROM notifications WHERE kind='password_reset' AND user_id=(SELECT id FROM users WHERE email=?) ORDER BY id DESC", (email,)).fetchone()[0]
    return re.search(r"(/auth/reset/\S+)", body).group(1)


def test_password_reset_generic_single_use_expiry(app):
    anon = Client(app)
    a = anon.post("/auth/forgot", {"email": "participant@ichemc.example"}).get_data(as_text=True)
    b = anon.post("/auth/forgot", {"email": "nobody@example.org"}).get_data(as_text=True)
    strip = lambda s: re.sub(r'value="[^"]*"|csrf-token" content="[^"]*"', "", s)
    assert strip(a) == strip(b)  # identical public response
    assert one(app, "SELECT COUNT(*) FROM notifications WHERE kind='password_reset'")[0] == 1
    assert one(app, "SELECT COUNT(*) FROM password_resets")[0] == 1
    link = _reset_link(app, "participant@ichemc.example")
    tok = link.rsplit("/", 1)[1]
    raw = connect(app.config["DATABASE"]).execute("SELECT token_hash FROM password_resets").fetchone()[0]
    assert tok not in raw and len(raw) == 64  # only a hash is stored
    assert anon.get(link).status_code == 200
    assert anon.post(link, {"password": "weak", "password2": "weak"}).status_code == 400
    assert anon.post(link, {"password": "Brand#New123", "password2": "Brand#New123"}).status_code == 302
    assert anon.get(link).status_code == 400  # reused
    assert anon.post(link, {"password": "Another#Pass12", "password2": "Another#Pass12"}).status_code == 400
    assert Client(app).login("participant", "Brand#New123")
    # expiry
    anon.post("/auth/forgot", {"email": "author@ichemc.example"})
    link2 = _reset_link(app, "author@ichemc.example")
    cx = connect(app.config["DATABASE"])
    cx.execute("UPDATE password_resets SET expires_at='2000-01-01T00:00:00Z'")
    cx.commit()
    assert anon.get(link2).status_code == 400
    assert anon.get("/auth/reset/garbage").status_code == 400


def test_reset_inbox_is_owner_only(app):
    Client(app).post("/auth/forgot", {"email": "participant@ichemc.example"})
    nid = one(app, "SELECT id FROM notifications WHERE kind='password_reset'")[0]
    assert Client(app).get(f"/inbox/{nid}").status_code == 302  # anonymous
    assert Client(app).switch("author").get(f"/inbox/{nid}").status_code == 404
    assert Client(app).switch("participant").get(f"/inbox/{nid}").status_code == 200


# ---------- MFA ----------
def test_totp_enrolment_login_challenge_and_no_bypass(app):
    c = Client(app).login("admin")
    sec = lambda: one(app, "SELECT mfa_secret FROM users WHERE email='admin@ichemc.example'")[0]
    assert c.post("/account/security", {"action": "begin", "password": "wrong"}).status_code == 302
    assert sec() is None
    c.post("/account/security", {"action": "begin", "password": PW})
    secret = sec()
    page = c.get("/account/security").get_data(as_text=True)
    assert secret in page and c.get("/account/security/mfa-qr.png").content_type == "image/png"
    c.post("/account/security", {"action": "confirm", "code": "000000"})
    assert one(app, "SELECT mfa_enabled FROM users WHERE email='admin@ichemc.example'")[0] == 0
    c.post("/account/security", {"action": "confirm", "code": pyotp.TOTP(secret).now()})
    assert one(app, "SELECT mfa_enabled FROM users WHERE email='admin@ichemc.example'")[0] == 1
    assert secret not in c.get("/account/security").get_data(as_text=True)  # hidden after enrolment
    assert c.get("/account/security/mfa-qr.png").status_code == 404
    # fresh password login now needs a code; admin routes are unreachable meanwhile
    n = Client(app)
    r = n.post("/auth/login", {"email": "admin@ichemc.example", "password": PW})
    assert r.status_code == 302 and "/auth/mfa" in r.headers["Location"]
    assert n.get("/admin").status_code == 302 and "/auth/mfa" in n.get("/admin").headers["Location"]
    assert n.get("/admin/backups").status_code == 302
    assert n.post("/auth/mfa", {"code": "123456"}).status_code == 401
    assert n.get("/admin").status_code == 302
    assert n.post("/auth/mfa", {"code": pyotp.TOTP(secret).now()}).status_code == 302
    assert n.get("/admin").status_code == 200
    # no secret in audit trail
    assert secret not in "".join(str(r) for r in connect(app.config["DATABASE"]).execute("SELECT summary FROM audit_events"))


def test_mfa_disable_needs_password_and_code(app):
    c = Client(app).login("admin")
    c.post("/account/security", {"action": "begin", "password": PW})
    sec = one(app, "SELECT mfa_secret FROM users WHERE email='admin@ichemc.example'")[0]
    c.post("/account/security", {"action": "confirm", "code": pyotp.TOTP(sec).now()})
    c.post("/account/security", {"action": "disable", "password": "wrong", "code": pyotp.TOTP(sec).now()})
    assert one(app, "SELECT mfa_enabled FROM users WHERE email='admin@ichemc.example'")[0] == 1
    c.post("/account/security", {"action": "disable", "password": PW, "code": pyotp.TOTP(sec).now()})
    assert one(app, "SELECT mfa_enabled, mfa_secret FROM users WHERE email='admin@ichemc.example'")[:] == (0, None)


def test_audit_is_append_only(app):
    c = connect(app.config["DATABASE"])
    with pytest.raises(Exception, match="append-only"):
        c.execute("UPDATE audit_events SET summary='x'")
    with pytest.raises(Exception, match="append-only"):
        c.execute("DELETE FROM audit_events")


def test_error_pages_are_branded_without_traces(app, cl):
    r = cl.get("/nope")
    assert r.status_code == 404 and b"IChemC" in r.data and b"Traceback" not in r.data
    assert cl.c.get("/auth/login", headers={"Host": "x.test"}).status_code == 400
    big = cl.c.post("/contact", data={"csrf_token": cl.token(), "message": "x" * (11 * 1024 * 1024)})
    assert big.status_code == 413


def test_flask_cli_seed_and_reminders(tmp_path):
    import os
    env = {**os.environ, "ICHEMC_INSTANCE": str(tmp_path / "cli-inst")}
    r = subprocess.run([sys.executable, "-m", "flask", "--app", "app", "seed"], cwd=ROOT, env=env, capture_output=True, text=True, timeout=120)
    assert r.returncode == 0 and "Demo data reset" in r.stdout, r.stderr[-400:]
    r = subprocess.run([sys.executable, "-m", "flask", "--app", "app", "reminders"], cwd=ROOT, env=env, capture_output=True, text=True, timeout=120)
    assert r.returncode == 0 and "Reminders created" in r.stdout, r.stderr[-400:]
    r2 = subprocess.run([sys.executable, "-m", "flask", "--app", "app", "reminders"], cwd=ROOT, env=env, capture_output=True, text=True, timeout=120)
    assert "Reminders created: 0" in r2.stdout  # deduped
    c = connect(tmp_path / "cli-inst" / "demo.sqlite")
    assert c.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 8
    c.close()
