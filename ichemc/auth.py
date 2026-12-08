"""Accounts, sessions, roles, password reset, TOTP MFA, dashboard, inbox, demo persona switch."""
import functools
import hashlib
import io
import re
import secrets
from datetime import timedelta

import pyotp
import qrcode
from flask import (Blueprint, abort, current_app, flash, g, redirect, render_template, request, send_file, session, url_for)
from werkzeug.security import check_password_hash, generate_password_hash

from .db import audit, ex, notify, q, q1
from .util import iso, now_iso, safe_next, utcnow

bp = Blueprint("auth", __name__)
EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]+\.[^@\s]{2,}$")
MAX_FAILS, WINDOW_MIN = 5, 10
_DUMMY_HASH = generate_password_hash("not-a-real-password")


# ---------- session / decorators ----------
def load_user():
    g.user, g.roles, g.mfa_pending = None, set(), False
    uid = session.get("uid")
    if not uid:
        return
    u = q1("SELECT * FROM users WHERE id = ? AND active = 1", (uid,))
    if not u:
        session.clear()
    elif u["mfa_enabled"] and not session.get("mfa_ok"):
        g.mfa_pending = True
    else:
        g.user = u
        g.roles = {r["role"] for r in q("SELECT role FROM user_roles WHERE user_id = ?", (uid,))} | {"participant"}


def login_required(f):
    @functools.wraps(f)
    def w(*a, **k):
        if g.mfa_pending:
            return redirect(url_for("auth.mfa"))
        if not g.user:
            nxt = request.full_path.rstrip("?") if request.method == "GET" else None
            return redirect(url_for("auth.login", next=nxt) if nxt else url_for("auth.login"))
        return f(*a, **k)
    return w


def roles_required(*need):
    def deco(f):
        @functools.wraps(f)
        @login_required
        def w(*a, **k):
            if not (g.roles & set(need)):
                abort(403)
            return f(*a, **k)
        return w
    return deco


def start_session(user, mfa_ok, bypass=False):
    session.clear()
    session.permanent = True
    session.update(uid=user["id"], mfa_ok=bool(mfa_ok))
    if bypass:
        session["demo_bypass"] = True


def persona_list():
    if "_personas" not in g:
        g._personas = q("""SELECT u.id, u.display_name, u.persona_label, GROUP_CONCAT(r.role) AS roles FROM users u
                           LEFT JOIN user_roles r ON r.user_id = u.id WHERE u.is_seeded_persona = 1 AND u.active = 1 GROUP BY u.id ORDER BY u.id""")
    return g._personas


# ---------- throttling ----------
def _digest(identity):
    return hashlib.sha256(identity.lower().encode()).hexdigest()


def throttled(identity, action):
    since = iso(utcnow() - timedelta(minutes=WINDOW_MIN))
    n = q1("SELECT COUNT(*) AS n FROM auth_attempts WHERE identity_digest = ? AND action = ? AND failed_at > ?", (_digest(identity), action, since))["n"]
    return n >= MAX_FAILS


def record_fail(identity, action):
    ex("DELETE FROM auth_attempts WHERE failed_at < ?", (iso(utcnow() - timedelta(days=1)),))
    ex("INSERT INTO auth_attempts (identity_digest, action, failed_at) VALUES (?,?,?)", (_digest(identity), action, now_iso()))


# ---------- signup / login ----------
def check_password_policy(pw):
    if len(pw) < 10 or len(pw) > 128:
        return "Password must be 10 to 128 characters."
    if pw.isalpha() or pw.isdigit():
        return "Mix letters with digits or symbols."


@bp.route("/auth/signup", methods=["GET", "POST"])
def signup():
    f = request.form
    errors = {}
    if request.method == "POST":
        email, name = f.get("email", "").strip(), f.get("display_name", "").strip()
        if not EMAIL_RE.match(email) or len(email) > 120:
            errors["email"] = "Enter a valid email address."
        elif q1("SELECT 1 FROM users WHERE email = ?", (email,)):
            errors["email"] = "An account with this email already exists."
        if not (2 <= len(name) <= 80):
            errors["display_name"] = "Name must be 2 to 80 characters."
        if msg := check_password_policy(f.get("password", "")):
            errors["password"] = msg
        elif f.get("password") != f.get("password2"):
            errors["password2"] = "Passwords do not match."
        if not errors:
            t = now_iso()
            uid = ex("INSERT INTO users (email, display_name, affiliation, password_hash, created_at, updated_at) VALUES (?,?,?,?,?,?)",
                     (email, name, f.get("affiliation", "").strip()[:120], generate_password_hash(f["password"]), t, t)).lastrowid
            for r in ("participant", "author"):  # public signup never gets higher roles
                ex("INSERT INTO user_roles (user_id, role) VALUES (?,?)", (uid, r))
            audit("auth.signup", "user", uid, actor=uid)
            notify(uid, "account", "Welcome to the IChemC demo", "Your account is ready. All data here is fictional and emails are simulated.")
            start_session(q1("SELECT * FROM users WHERE id = ?", (uid,)), True)
            flash("Account created. You are signed in.", "success")
            return redirect(url_for("auth.dashboard"))
    return render_template("auth/signup.html", errors=errors, f=f), (400 if errors else 200)


@bp.route("/auth/login", methods=["GET", "POST"])
def login():
    f = request.form
    error = None
    if request.method == "POST":
        email = f.get("email", "").strip()[:120]
        u = q1("SELECT * FROM users WHERE email = ?", (email,))
        if throttled(email, "login"):
            error = "Too many failed attempts. Wait 10 minutes and try again."
            audit("auth.throttled", "user", None, result="denied", actor=None)
        else:
            ok = check_password_hash(u["password_hash"] if u else _DUMMY_HASH, f.get("password", ""))
            if u and ok and u["active"]:
                start_session(u, not u["mfa_enabled"])
                audit("auth.login", "user", u["id"], actor=u["id"])
                nxt = safe_next(f.get("next") or request.args.get("next"))
                return redirect(url_for("auth.mfa", next=nxt) if u["mfa_enabled"] else nxt)
            record_fail(email, "login")
            audit("auth.login", "user", u["id"] if u else None, result="denied", actor=None, summary="failed login")
            error = "Email or password is incorrect, or the account is inactive."
    return render_template("auth/login.html", error=error, f=f, next=request.args.get("next", "")), (401 if error else 200)


@bp.route("/auth/logout", methods=["POST"])
def logout():
    if g.get("user"):
        audit("auth.logout", "user", g.user["id"])
    session.clear()
    flash("Signed out.", "success")
    return redirect(url_for("public.home"))


# ---------- MFA ----------
@bp.route("/auth/mfa", methods=["GET", "POST"])
def mfa():
    uid = session.get("uid")
    u = q1("SELECT * FROM users WHERE id = ? AND active = 1", (uid,)) if uid else None
    if not u or not u["mfa_enabled"]:
        return redirect(url_for("auth.login"))
    error = None
    if request.method == "POST":
        if throttled(u["email"], "mfa"):
            error = "Too many failed codes. Wait 10 minutes."
        elif pyotp.TOTP(u["mfa_secret"]).verify(request.form.get("code", "").strip(), valid_window=1):
            session["mfa_ok"] = True
            audit("auth.mfa", "user", u["id"], actor=u["id"])
            return redirect(safe_next(request.args.get("next")))
        else:
            record_fail(u["email"], "mfa")
            audit("auth.mfa", "user", u["id"], result="denied", actor=u["id"])
            error = "That code is not valid."
    return render_template("auth/mfa.html", error=error), (401 if error else 200)


@bp.route("/account/security", methods=["GET", "POST"])
@roles_required("admin")
def security():
    u = g.user
    pending = bool(u["mfa_secret"]) and not u["mfa_enabled"]
    if request.method == "POST":
        act = request.form.get("action")
        pw_ok = check_password_hash(u["password_hash"], request.form.get("password", ""))
        code = request.form.get("code", "").strip()
        if act == "begin" and pw_ok:
            ex("UPDATE users SET mfa_secret = ?, mfa_enabled = 0 WHERE id = ?", (pyotp.random_base32(), u["id"]))
            flash("Scan the QR code, then enter a code to activate.", "success")
        elif act == "confirm" and pending and pyotp.TOTP(u["mfa_secret"]).verify(code, valid_window=1):
            ex("UPDATE users SET mfa_enabled = 1 WHERE id = ?", (u["id"],))
            session["mfa_ok"] = True
            audit("mfa.enable", "user", u["id"])
            flash("MFA is now required at sign-in.", "success")
        elif act == "disable" and u["mfa_enabled"] and pw_ok and pyotp.TOTP(u["mfa_secret"]).verify(code, valid_window=1):
            ex("UPDATE users SET mfa_enabled = 0, mfa_secret = NULL WHERE id = ?", (u["id"],))
            audit("mfa.disable", "user", u["id"])
            flash("MFA disabled.", "success")
        elif act == "cancel" and pending:
            ex("UPDATE users SET mfa_secret = NULL WHERE id = ?", (u["id"],))
        else:
            audit("mfa.change", "user", u["id"], result="denied")
            flash("Check your password and code and try again.", "error")
        return redirect(url_for("auth.security"))
    return render_template("auth/security.html", pending=pending, secret=u["mfa_secret"] if pending else None)


@bp.route("/account/security/mfa-qr.png")
@roles_required("admin")
def mfa_qr():
    u = g.user
    if not (u["mfa_secret"] and not u["mfa_enabled"]):
        abort(404)
    uri = pyotp.TOTP(u["mfa_secret"]).provisioning_uri(name=u["email"], issuer_name="IChemC Demo")
    buf = io.BytesIO()
    qrcode.make(uri).save(buf, format="PNG")
    buf.seek(0)
    return send_file(buf, mimetype="image/png", max_age=0)


# ---------- password reset ----------
@bp.route("/auth/forgot", methods=["GET", "POST"])
def forgot():
    sent = False
    if request.method == "POST":
        email = request.form.get("email", "").strip()[:120]
        sent = True  # identical public response whether or not the account exists
        u = q1("SELECT * FROM users WHERE email = ? AND active = 1", (email,))
        if u and not throttled(email, "reset"):
            record_fail(email, "reset")
            tok = secrets.token_urlsafe(32)
            ex("INSERT INTO password_resets (user_id, token_hash, expires_at, created_at) VALUES (?,?,?,?)",
               (u["id"], hashlib.sha256(tok.encode()).hexdigest(), iso(utcnow() + timedelta(minutes=30)), now_iso()))
            notify(u["id"], "password_reset", "Password reset link (simulated email)",
                   f"Open this link within 30 minutes to choose a new password: {url_for('auth.reset', token=tok)}\nIf you did not ask for this, ignore it.")
            audit("auth.reset_request", "user", u["id"], actor=u["id"])
    return render_template("auth/forgot.html", sent=sent)


def _valid_reset(token):
    return q1("SELECT * FROM password_resets WHERE token_hash = ? AND used_at IS NULL AND expires_at > ?",
              (hashlib.sha256(token.encode()).hexdigest(), now_iso()))


@bp.route("/auth/reset/<token>", methods=["GET", "POST"])
def reset(token):
    r = _valid_reset(token)
    if not r:
        return render_template("auth/reset.html", valid=False, error=None), 400
    error = None
    if request.method == "POST":
        pw = request.form.get("password", "")
        error = check_password_policy(pw) or (None if pw == request.form.get("password2") else "Passwords do not match.")
        if not error:
            ex("UPDATE users SET password_hash = ?, updated_at = ? WHERE id = ?", (generate_password_hash(pw), now_iso(), r["user_id"]))
            ex("UPDATE password_resets SET used_at = ? WHERE user_id = ? AND used_at IS NULL", (now_iso(), r["user_id"]))
            audit("auth.reset_done", "user", r["user_id"], actor=r["user_id"])
            flash("Password changed. Sign in with the new password.", "success")
            return redirect(url_for("auth.login"))
    return render_template("auth/reset.html", valid=True, error=error, token=token), (400 if error else 200)


# ---------- demo persona switch ----------
@bp.route("/demo/switch", methods=["POST"])
def demo_switch():
    cfg = current_app.config
    if not cfg["DEMO_MODE"] or request.remote_addr not in cfg["ALLOWED_PEERS"]:
        abort(404)
    pid = request.form.get("persona", "")
    if pid == "anonymous":
        session.clear()
        flash("Viewing as a visitor.", "success")
        return redirect(url_for("public.home"))
    u = q1("SELECT * FROM users WHERE id = ? AND is_seeded_persona = 1 AND active = 1", (pid,)) if pid.isdigit() else None
    if not u:
        abort(400)
    start_session(u, True, bypass=True)
    audit("demo.switch", "user", u["id"], summary="DEMO persona switch (bypasses password/MFA)", actor=u["id"])
    flash(f"DEMO switch: now acting as {u['display_name']}. This bypasses normal login.", "success")
    return redirect(url_for("auth.dashboard"))


# ---------- dashboard / profile / inbox ----------
@bp.route("/dashboard")
@login_required
def dashboard():
    uid = g.user["id"]
    regs = q("""SELECT r.*, e.title AS etitle, e.slug, e.start_at, f.label AS fee_label,
                (SELECT id FROM payments p WHERE p.registration_id = r.id AND p.state = 'succeeded') AS paid_id,
                (SELECT 1 FROM attendance a WHERE a.registration_id = r.id) AS attended
                FROM registrations r JOIN events e ON e.id = r.event_id JOIN fee_categories f ON f.id = r.fee_category_id WHERE r.user_id = ? ORDER BY r.id DESC""", (uid,))
    subs = q("SELECT id, title, state, kind, updated_at FROM submissions WHERE owner_id = ? ORDER BY id DESC", (uid,))
    pays = q("""SELECT p.* FROM payments p JOIN registrations r ON r.id = p.registration_id WHERE r.user_id = ? ORDER BY p.id DESC""", (uid,))
    certs = q("""SELECT c.*, e.title AS etitle FROM certificates c JOIN registrations r ON r.id = c.registration_id JOIN events e ON e.id = r.event_id
                 WHERE r.user_id = ? AND c.revoked_at IS NULL""", (uid,))
    reviews = q("""SELECT ra.id, ra.state, ra.due_at, s.title FROM review_assignments ra JOIN submissions s ON s.id = ra.submission_id
                   WHERE ra.reviewer_id = ? AND ra.state IN ('invited','accepted') ORDER BY ra.due_at""", (uid,))
    notes = q("SELECT * FROM notifications WHERE user_id = ? ORDER BY id DESC LIMIT 5", (uid,))
    unread = q1("SELECT COUNT(*) AS n FROM notifications WHERE user_id = ? AND read_at IS NULL", (uid,))["n"]
    staff = None
    if g.roles & {"editor", "admin"}:
        staff = dict(queue=q1("SELECT COUNT(*) AS n FROM submissions WHERE state IN ('submitted','revised','under_review')")["n"],
                     refunds=q1("SELECT COUNT(*) AS n FROM refunds WHERE state = 'requested'")["n"] if "admin" in g.roles else None,
                     enquiries=q1("SELECT COUNT(*) AS n FROM enquiries WHERE state = 'new'")["n"] if "admin" in g.roles else None)
    return render_template("dashboard.html", regs=regs, subs=subs, pays=pays, certs=certs, reviews=reviews, notes=notes, unread=unread, staff=staff)


@bp.route("/profile", methods=["GET", "POST"])
@login_required
def profile():
    errors = {}
    if request.method == "POST":
        f = request.form
        name, aff = f.get("display_name", "").strip(), f.get("affiliation", "").strip()
        if not (2 <= len(name) <= 80):
            errors["display_name"] = "Name must be 2 to 80 characters."
        if len(aff) > 120:
            errors["affiliation"] = "Affiliation is too long."
        if f.get("new_password"):
            if not check_password_hash(g.user["password_hash"], f.get("current_password", "")):
                errors["current_password"] = "Current password is incorrect."
            elif msg := check_password_policy(f["new_password"]):
                errors["new_password"] = msg
        if not errors:
            ex("UPDATE users SET display_name = ?, affiliation = ?, updated_at = ? WHERE id = ?", (name, aff, now_iso(), g.user["id"]))
            if f.get("new_password"):
                ex("UPDATE users SET password_hash = ? WHERE id = ?", (generate_password_hash(f["new_password"]), g.user["id"]))
                audit("auth.password_change", "user", g.user["id"])
            audit("profile.update", "user", g.user["id"])
            flash("Profile saved.", "success")
            return redirect(url_for("auth.profile"))
    return render_template("profile.html", errors=errors, f=request.form if request.method == "POST" else g.user), (400 if errors else 200)


@bp.route("/inbox")
@login_required
def inbox():
    return render_template("inbox.html", items=q("SELECT * FROM notifications WHERE user_id = ? ORDER BY id DESC LIMIT 200", (g.user["id"],)))


@bp.route("/inbox/<int:nid>")
@login_required
def inbox_item(nid):
    n = q1("SELECT * FROM notifications WHERE id = ? AND user_id = ?", (nid, g.user["id"]))
    if not n:
        abort(404)
    return render_template("inbox_item.html", n=n)


@bp.route("/notifications/<int:nid>/read", methods=["POST"])
@login_required
def mark_read(nid):
    n = ex("UPDATE notifications SET read_at = ? WHERE id = ? AND user_id = ? AND read_at IS NULL", (now_iso(), nid, g.user["id"]))
    if n.rowcount == 0 and not q1("SELECT 1 FROM notifications WHERE id = ? AND user_id = ?", (nid, g.user["id"])):
        abort(404)
    return redirect(url_for("auth.inbox_item", nid=nid))
