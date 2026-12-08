"""Administration: allowlisted CRUD engine, users, reports, audit, operations, backups, reset, integrations, enquiries."""
import csv
import io
import re
import sqlite3
from datetime import datetime
from pathlib import Path

from flask import Blueprint, abort, current_app, flash, g, make_response, redirect, render_template, request, send_file, url_for
from werkzeug.security import generate_password_hash

from . import db as dbm
from .auth import EMAIL_RE, check_password_policy, login_required, roles_required
from .db import audit, ex, get_db, notify, q, q1
from .services import backup as bk
from .services import files as fsvc
from .services.reminders import run_reminders
from .util import csv_cell, fmt_dt, local_input_to_utc, money, now_iso, parse_money, utc_to_input

bp = Blueprint("admin", __name__)
PAGE = 25


def F(name, label=None, t="text", req=True, mx=200, **kw):
    return dict(name=name, label=label or name.replace("_id", "").replace("_", " ").capitalize(), t=t, req=req, mx=mx, **kw)


def FK(name, table, col, label=None, req=True):
    return F(name, label, "fk", req, fk=(table, col))


ASSET = lambda n="image_asset_id", label="Image": FK(n, "assets", "relative_path", label, req=False)
BOOL = lambda n, label=None: F(n, label, "bool", req=False)
EDIT = ("editor", "admin")

RESOURCES = {
    "pages": dict(table="pages", label="Pages", cols=["title", "slug", "kind", "published"], search="title", archive=("published", 0), roles=("admin",),
                  fields=[F("slug", t="slug"), F("title"), F("plain_body", "Body (plain text)", "textarea", mx=8000), F("kind", t="select", choices=["page", "policy", "info"]), BOOL("published")]),
    "announcements": dict(table="announcements", label="News", cols=["title", "published_at", "published"], search="title", archive=("published", 0), roles=("admin",),
                          fields=[F("title"), F("plain_body", "Body (plain text)", "textarea", mx=4000), F("published_at", "Publish date", "datetime"), BOOL("published"), ASSET("image_asset_id")]),
    "sponsors": dict(table="sponsors", label="Sponsors", cols=["name", "url", "active"], search="name", archive=("active", 0), roles=("admin",),
                     fields=[F("name"), F("description", t="textarea", req=False, mx=1000), F("url", "Website (https)", "url", req=False), ASSET("logo_asset_id", "Logo"), BOOL("active")]),
    "event_sponsors": dict(table="event_sponsors", label="Event sponsors", pk="rowid", cols=["event_id", "sponsor_id", "tier"], roles=("admin",),
                           fields=[FK("event_id", "events", "title"), FK("sponsor_id", "sponsors", "name"), F("tier", mx=40), F("sort_order", t="int", req=False, lo=0, hi=999)]),
    "events": dict(table="events", label="Events", cols=["title", "start_at", "published", "archived"], search="title", archive=("archived", 1), roles=("admin",),
                   fields=[F("slug", t="slug"), F("title"), F("summary", t="textarea", req=False, mx=2000), F("theme", req=False), F("start_at", t="datetime"), F("end_at", t="datetime"),
                           F("venue"), F("address", req=False), F("contact_email", t="email"), F("registration_open_at", t="datetime"), F("registration_close_at", t="datetime"),
                           F("abstract_deadline", t="datetime"), F("paper_deadline", t="datetime"), ASSET("banner_asset_id", "Banner"), BOOL("published"), BOOL("archived")]),
    "tracks": dict(table="tracks", label="Tracks", cols=["event_id", "name"], roles=("admin",), fields=[FK("event_id", "events", "title"), F("name"), F("description", t="textarea", req=False, mx=500)]),
    "people": dict(table="people", label="People", cols=["name", "affiliation", "active"], search="name", archive=("active", 0), roles=("admin",),
                   fields=[F("name"), F("affiliation", req=False), F("bio", t="textarea", req=False, mx=1500), ASSET("image_asset_id", "Photo"), BOOL("active")]),
    "event_people": dict(table="event_people", label="Speakers & committees", cols=["event_id", "person_id", "kind", "committee_name"], roles=("admin",),
                         fields=[FK("event_id", "events", "title"), FK("person_id", "people", "name"), F("kind", t="select", choices=["speaker", "organiser", "committee"]),
                                 F("committee_name", req=False, mx=80), F("sort_order", t="int", req=False, lo=0, hi=999)]),
    "sessions": dict(table="sessions", label="Sessions", cols=["event_id", "title", "start_at"], search="title", roles=("admin",),
                     fields=[FK("event_id", "events", "title"), F("title"), F("location", req=False), F("start_at", t="datetime"), F("end_at", t="datetime")]),
    "presentation_slots": dict(table="presentation_slots", label="Presentation slots", cols=["session_id", "title", "start_at"], search="title", roles=("admin",),
                               fields=[FK("session_id", "sessions", "title"), FK("submission_id", "submissions", "title", req=False), FK("person_id", "people", "name", req=False),
                                       F("title"), F("start_at", t="datetime"), F("end_at", t="datetime")]),
    "fee_categories": dict(table="fee_categories", label="Fee categories", cols=["event_id", "label", "amount_minor", "active"], search="label", archive=("active", 0), roles=("admin",),
                           fields=[FK("event_id", "events", "title"), F("label", mx=60), F("amount_minor", "Amount (LKR)", "money"), F("currency", t="select", choices=["LKR"]),
                                   BOOL("requires_membership", "Requires valid membership"), BOOL("requires_student_confirmation", "Requires student confirmation"), BOOL("active")]),
    "memberships": dict(table="memberships", label="Membership register (fictional)", cols=["member_number", "email", "category", "valid_until", "active"], search="member_number", archive=("active", 0), roles=("admin",),
                        fields=[F("member_number", mx=30), F("email", t="email"), F("category", mx=40), F("valid_until", t="date"), BOOL("active")]),
    "guidelines": dict(table="guidelines", label="Guidelines", cols=["title", "version", "event_id", "journal_id", "published"], search="title", archive=("published", 0), roles=EDIT,
                       fields=[FK("event_id", "events", "title", req=False), FK("journal_id", "journals", "title", req=False), F("title"), F("version", mx=20),
                               F("plain_body", t="textarea", mx=6000), F("file_id", "PDF template/guideline (optional)", "file", req=False), BOOL("published")]),
    "journals": dict(table="journals", label="Journals", cols=["title", "slug", "published"], search="title", archive=("published", 0), roles=EDIT,
                     fields=[F("slug", t="slug"), F("title"), F("description", t="textarea", mx=3000), F("editorial_policy", t="textarea", req=False, mx=3000), F("ethics_policy", t="textarea", req=False, mx=3000),
                             F("review_policy", t="textarea", req=False, mx=3000), F("licensing_policy", t="textarea", req=False, mx=3000), F("publication_fee_text", req=False, mx=300),
                             ASSET("cover_asset_id", "Cover"), BOOL("published")]),
    "journal_board": dict(table="journal_board", label="Editorial board", pk="rowid", cols=["journal_id", "person_id", "position"], roles=EDIT,
                          fields=[FK("journal_id", "journals", "title"), FK("person_id", "people", "name"), F("position", mx=60), F("sort_order", t="int", req=False, lo=0, hi=999)]),
    "issues": dict(table="issues", label="Issues (publish from Editor > Issues)", defaults={"state": "draft"}, cols=["journal_id", "volume", "number", "publication_year", "state"], roles=EDIT,
                   fields=[FK("journal_id", "journals", "title"), F("volume", t="int", lo=1, hi=999), F("number", t="int", lo=1, hi=99), F("title", req=False), F("publication_year", t="int", lo=1900, hi=2200), ASSET("cover_asset_id", "Cover")]),
    "articles": dict(table="articles", label="Articles (created by publishing a submission)", cols=["title", "state", "issue_id", "event_id"], search="title", can_new=False, archive=("state", "draft"), roles=EDIT,
                     fields=[F("title"), F("abstract", t="textarea", mx=3000), F("keywords"), F("state", t="select", choices=["draft", "published"])]),
    "external_services": dict(table="external_services", label="External services", cols=["service_key", "label", "mode", "enabled"], archive=("enabled", 0), roles=("admin",),
                              fields=[F("service_key", mx=40), F("label"), F("url", t="url", req=False), F("mode", t="select", choices=["link", "mock"]), BOOL("enabled")]),
    "assets": dict(table="assets", label="Assets", cols=["relative_path", "kind", "licensing_status"], search="relative_path", roles=("admin",),
                   fields=[F("relative_path", "Path under Assets/"), F("kind", t="select", choices=["logo", "banner", "conference", "photo", "cover", "other"]), F("alt_text", req=False),
                           F("licensing_status", t="select", choices=["unknown", "permission-granted", "own"])]),
}


# ---------- generic engine ----------
def columns(table):
    return {r["name"] for r in q(f"PRAGMA table_info({table})")}


def options(f):
    if f["t"] == "select":
        return [(c, c) for c in f["choices"]]
    if f["t"] == "fk":
        t, c = f["fk"]
        return [(str(r["id"]), r["label"]) for r in q(f"SELECT id, {c} AS label FROM {t} ORDER BY label")]
    return []


def parse(res, form, files, existing=None):
    vals, errors = {}, {}
    for f in res["fields"]:
        n, raw = f["name"], form.get(f["name"], "").strip()
        t = f["t"]
        try:
            if t == "bool":
                vals[n] = 1 if form.get(n) == "on" else 0
                continue
            if t == "file":
                up = files.get(n)
                if up and up.filename:
                    vals[n] = fsvc.save_upload(up, "guideline", g.user["id"], ("pdf",))
                elif existing:
                    vals[n] = existing[n]
                else:
                    vals[n] = None
                continue
            if not raw:
                if f["req"] and t != "int":
                    raise ValueError("This field is required.")
                if t == "int" and f["req"]:
                    raise ValueError("This field is required.")
                vals[n] = None if t in ("fk", "datetime", "date") or n.endswith("_id") else (0 if t == "int" else "")
                continue
            if len(raw) > f["mx"] and t in ("text", "textarea", "slug", "url", "email"):
                raise ValueError(f"At most {f['mx']} characters.")
            if t in ("text", "textarea"):
                vals[n] = raw
            elif t == "slug":
                if not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,78}", raw):
                    raise ValueError("Use lowercase letters, digits and hyphens.")
                vals[n] = raw
            elif t == "url":
                if not re.fullmatch(r"https?://[^\s<>\"']+", raw):
                    raise ValueError("Enter an http(s) URL.")
                vals[n] = raw
            elif t == "email":
                if not EMAIL_RE.match(raw):
                    raise ValueError("Enter a valid email address.")
                vals[n] = raw
            elif t == "int":
                if not re.fullmatch(r"\d{1,9}", raw) or not (f.get("lo", 0) <= int(raw) <= f.get("hi", 10**9)):
                    raise ValueError(f"Enter a whole number {f.get('lo', 0)}-{f.get('hi', 10**9)}.")
                vals[n] = int(raw)
            elif t == "money":
                vals[n] = parse_money(raw)
            elif t == "datetime":
                try:
                    vals[n] = local_input_to_utc(raw)
                except ValueError:
                    raise ValueError("Enter a valid date and time.")
            elif t == "date":
                try:
                    datetime.strptime(raw, "%Y-%m-%d")
                except ValueError:
                    raise ValueError("Enter a valid date.")
                vals[n] = raw
            elif t == "select":
                if raw not in f["choices"]:
                    raise ValueError("Choose a listed option.")
                vals[n] = raw
            elif t == "fk":
                tbl = f["fk"][0]
                if not raw.isdigit() or not q1(f"SELECT 1 FROM {tbl} WHERE id = ?", (int(raw),)):
                    raise ValueError("Choose an existing record.")
                vals[n] = int(raw)
        except ValueError as e:
            errors[n] = str(e)
    return vals, errors


def cross_check(name, v, errors):
    if name == "events" and not errors:
        if v["end_at"] < v["start_at"]:
            errors["end_at"] = "End must be after start."
        if v["registration_close_at"] < v["registration_open_at"]:
            errors["registration_close_at"] = "Registration must close after it opens."
    if name == "sessions" and not errors:
        e = q1("SELECT start_at, end_at FROM events WHERE id = ?", (v["event_id"],))
        if v["end_at"] <= v["start_at"]:
            errors["end_at"] = "End must be after start."
        elif v["start_at"][:10] < e["start_at"][:10] or v["end_at"] > e["end_at"][:10] + "T23:59:59Z":
            errors["start_at"] = "Session must fall within the event dates."
    if name == "presentation_slots" and not errors:
        s = q1("SELECT * FROM sessions WHERE id = ?", (v["session_id"],))
        if v["end_at"] <= v["start_at"] or v["start_at"] < s["start_at"] or v["end_at"] > s["end_at"]:
            errors["start_at"] = "Slot must be inside its session and end after it starts."
        if v.get("submission_id"):
            sub = q1("SELECT event_id FROM submissions WHERE id = ?", (v["submission_id"],))
            if not sub or sub["event_id"] != s["event_id"]:
                errors["submission_id"] = "Submission belongs to a different event."
    if name == "assets" and not errors:
        base = Path(current_app.config["ASSETS_DIR"]).resolve()
        p = (base / v["relative_path"]).resolve()
        if base not in p.parents or not p.is_file() or p.suffix.lower() not in (".jpg", ".jpeg", ".png", ".webp"):
            errors["relative_path"] = "Must be an existing image inside the project Assets folder."
        v["relative_path"] = p.relative_to(base).as_posix() if not errors else v["relative_path"]
    if name == "fee_categories" and not errors and v["requires_membership"] and v["requires_student_confirmation"]:
        errors["requires_membership"] = "Choose membership or student confirmation, not both."


def display(f, v):
    if v is None or v == "":
        return "—"
    t = f["t"]
    if t == "datetime":
        return fmt_dt(v, False)
    if t == "bool":
        return "Yes" if v else "No"
    if t == "money":
        return money(v)
    return v


def form_values(res, row):
    out = {}
    for f in res["fields"]:
        v = row[f["name"]]
        out[f["name"]] = ("on" if v else "") if f["t"] == "bool" else utc_to_input(v) if f["t"] == "datetime" else (f"{v // 100}.{v % 100:02d}" if f["t"] == "money" and v is not None else ("" if v is None else str(v)))
    return out


def res_or_404(name):
    r = RESOURCES.get(name)
    if not r:
        abort(404)
    if not (g.roles & set(r["roles"])):
        abort(403)
    return r


def pk(res):
    return res.get("pk", "id")


@bp.route("/admin")
@roles_required("editor", "admin")
def index():
    groups = [(n, r["label"], q1(f"SELECT COUNT(*) AS n FROM {r['table']}")["n"]) for n, r in RESOURCES.items() if g.roles & set(r["roles"])]
    return render_template("admin/index.html", groups=groups, is_admin="admin" in g.roles)


@bp.route("/admin/<name>")
@login_required
def res_list(name):
    res = res_or_404(name)
    pg = request.args.get("page", "1")
    page, term = (int(pg) if pg.isdigit() and int(pg) > 0 else 1), request.args.get("q", "").strip()[:60]
    where, args = "", []
    if term and res.get("search"):
        where, args = f"WHERE {res['search']} LIKE ? ESCAPE '\\'", ["%" + term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"]
    total = q1(f"SELECT COUNT(*) AS n FROM {res['table']} {where}", args)["n"]
    rows = q(f"SELECT rowid AS rid, * FROM {res['table']} {where} ORDER BY rid DESC LIMIT {PAGE} OFFSET {(page - 1) * PAGE}", args)
    fmap = {f["name"]: f for f in res["fields"]}
    labels = {}
    for c in res["cols"]:
        f = fmap.get(c)
        if f and f["t"] == "fk":
            labels[c] = {int(k): v for k, v in options(f)}
    return render_template("admin/list.html", name=name, res=res, rows=rows, total=total, page=page, pages=(total + PAGE - 1) // PAGE or 1, term=term, fmap=fmap, labels=labels, display=display)


@bp.route("/admin/<name>/new", methods=["GET", "POST"])
@bp.route("/admin/<name>/<int:rid>/edit", methods=["GET", "POST"])
@login_required
def res_form(name, rid=None):
    res = res_or_404(name)
    if rid is None and res.get("can_new") is False:
        abort(404)
    existing = q1(f"SELECT rowid AS rid, * FROM {res['table']} WHERE rowid = ?", (rid,)) if rid else None
    if rid and not existing:
        abort(404)
    errors, vals = {}, (form_values(res, existing) if existing else {})
    if request.method == "POST":
        try:
            v, errors = parse(res, request.form, request.files, existing)
        except fsvc.UploadError as e:
            v, errors = {}, {"file_id": str(e)}
        vals = request.form
        if not errors:
            cross_check(name, v, errors)
        if not errors:
            cols, t = columns(res["table"]), now_iso()
            try:
                if existing:
                    if "updated_at" in cols:
                        v["updated_at"] = t
                    ex(f"UPDATE {res['table']} SET " + ", ".join(f"{k} = ?" for k in v) + " WHERE rowid = ?", [*v.values(), rid])
                    audit("admin.update", res["table"], rid)
                else:
                    v.update(res.get("defaults", {}))
                    for s in ("created_at", "updated_at"):
                        if s in cols:
                            v[s] = t
                    new = ex(f"INSERT INTO {res['table']} (" + ", ".join(v) + ") VALUES (" + ", ".join("?" * len(v)) + ")", list(v.values())).lastrowid
                    audit("admin.create", res["table"], new)
                flash("Saved.", "success")
                return redirect(url_for("admin.res_list", name=name))
            except sqlite3.IntegrityError as e:
                get_db().rollback()
                errors["_form"] = "Could not save: a value duplicates an existing record or points to a missing one."
    opts = {f["name"]: options(f) for f in res["fields"] if f["t"] in ("select", "fk")}
    return render_template("admin/form.html", name=name, res=res, errors=errors, vals=vals, opts=opts, rid=rid), (400 if errors else 200)


@bp.route("/admin/<name>/<int:rid>/archive", methods=["POST"])
@login_required
def res_archive(name, rid):
    res = res_or_404(name)
    if not q1(f"SELECT 1 FROM {res['table']} WHERE rowid = ?", (rid,)):
        abort(404)
    try:
        if res.get("archive"):
            ex(f"UPDATE {res['table']} SET {res['archive'][0]} = ? WHERE rowid = ?", (res["archive"][1], rid))
            audit("admin.archive", res["table"], rid)
            flash("Archived. Existing links and history are kept.", "success")
        else:
            ex(f"DELETE FROM {res['table']} WHERE rowid = ?", (rid,))
            audit("admin.remove", res["table"], rid)
            flash("Removed.", "success")
    except sqlite3.IntegrityError:
        get_db().rollback()
        flash("This record is referenced by other data and cannot be removed.", "error")
    return redirect(url_for("admin.res_list", name=name))


# ---------- users ----------
ALL_ROLES = ["participant", "author", "reviewer", "editor", "admin"]


def active_admins(exclude=None):
    return q1("""SELECT COUNT(*) AS n FROM users u JOIN user_roles r ON r.user_id = u.id WHERE r.role = 'admin' AND u.active = 1 AND u.id != ?""", (exclude or 0,))["n"]


@bp.route("/admin/users")
@roles_required("admin")
def users():
    rows = q("""SELECT u.*, GROUP_CONCAT(r.role, ', ') AS roles FROM users u LEFT JOIN user_roles r ON r.user_id = u.id GROUP BY u.id ORDER BY u.id""")
    return render_template("admin/users.html", rows=rows)


@bp.route("/admin/users/new", methods=["GET", "POST"])
@bp.route("/admin/users/<int:uid>/edit", methods=["GET", "POST"])
@roles_required("admin")
def user_form(uid=None):
    u = q1("SELECT * FROM users WHERE id = ?", (uid,)) if uid else None
    if uid and not u:
        abort(404)
    cur_roles = {r["role"] for r in q("SELECT role FROM user_roles WHERE user_id = ?", (uid,))} if uid else {"participant"}
    f, errors = request.form, {}
    if request.method == "POST":
        name, email = f.get("display_name", "").strip(), f.get("email", "").strip()
        roles = {r for r in ALL_ROLES if f.get("role_" + r) == "on"} | {"participant"}
        active = f.get("active") == "on"
        if not (2 <= len(name) <= 80):
            errors["display_name"] = "Name must be 2 to 80 characters."
        if not u and (not EMAIL_RE.match(email) or q1("SELECT 1 FROM users WHERE email = ?", (email,))):
            errors["email"] = "Enter a valid, unused email."
        if not u and (msg := check_password_policy(f.get("password", ""))):
            errors["password"] = msg
        if u and (("admin" in cur_roles and "admin" not in roles) or (u["active"] and not active)) and "admin" in cur_roles and active_admins(uid) == 0:
            errors["_form"] = "At least one active administrator must remain."
        if u and u["id"] == g.user["id"] and (not active or "admin" not in roles):
            errors["_form"] = "You cannot remove your own administrator access or deactivate yourself."
        if not errors:
            t = now_iso()
            if not u:
                uid = ex("INSERT INTO users (email, display_name, affiliation, password_hash, active, created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
                         (email, name, f.get("affiliation", "").strip()[:120], generate_password_hash(f["password"]), int(active), t, t)).lastrowid
                audit("user.create", "user", uid)
            else:
                ex("UPDATE users SET display_name = ?, affiliation = ?, active = ?, updated_at = ? WHERE id = ?", (name, f.get("affiliation", "").strip()[:120], int(active), t, uid))
                audit("user.update", "user", uid, summary="active=%d" % active)
            if roles != cur_roles:
                ex("DELETE FROM user_roles WHERE user_id = ?", (uid,))
                for r in roles:
                    ex("INSERT INTO user_roles (user_id, role) VALUES (?,?)", (uid, r))
                audit("user.roles", "user", uid, summary="roles=" + ",".join(sorted(roles)))
            flash("User saved.", "success")
            return redirect(url_for("admin.users"))
        cur_roles = roles
    vals = f if request.method == "POST" else (u or {"active": 1})
    return render_template("admin/user_form.html", u=u, errors=errors, f=vals, roles=cur_roles, all_roles=ALL_ROLES, active=(f.get("active") == "on") if request.method == "POST" else bool(u["active"] if u else 1)), (400 if errors else 200)


# ---------- reports ----------
REPORTS = {
    "registrations": ("Registrations", "admin"), "submissions": ("Submissions", "editor"), "attendance": ("Attendance", "admin"), "payments": ("Payments", "admin")}


def dec(m):
    return f"{m // 100}.{m % 100:02d}"


def report_rows(kind, event_id, state):
    w, a = [], []
    if event_id:
        w.append("e.id = ?"); a.append(int(event_id))
    if kind == "registrations":
        if state:
            w.append("r.state = ?"); a.append(state)
        rows = q("""SELECT r.id, e.title, u.display_name, u.email, f.label, r.amount_minor_snapshot, r.currency, r.state, r.created_at FROM registrations r JOIN events e ON e.id = r.event_id
                    JOIN users u ON u.id = r.user_id JOIN fee_categories f ON f.id = r.fee_category_id """ + ("WHERE " + " AND ".join(w) if w else "") + " ORDER BY r.id", a)
        return ["registration_id", "event", "name", "email", "fee_category", "amount", "currency", "state", "created_at"], [[r[0], r[1], r[2], r[3], r[4], dec(r[5]), r[6], r[7], r[8]] for r in rows], None
    if kind == "payments":
        if state:
            w.append("p.state = ?"); a.append(state)
        rows = q("""SELECT p.id, e.title, u.display_name, p.amount_minor, p.currency, p.state, p.receipt_number, p.completed_at FROM payments p JOIN registrations r ON r.id = p.registration_id
                    JOIN events e ON e.id = r.event_id JOIN users u ON u.id = r.user_id """ + ("WHERE " + " AND ".join(w) if w else "") + " ORDER BY p.id", a)
        total = sum(r[3] for r in rows if r[5] == "succeeded")
        return ["payment_id", "event", "name", "amount", "currency", "state", "receipt_number", "completed_at"], [[r[0], r[1], r[2], dec(r[3]), r[4], r[5], r[6], r[7]] for r in rows], f"Succeeded total: {money(total)}"
    if kind == "attendance":
        rows = q("""SELECT a.id, e.title, u.display_name, a.checked_in_at FROM attendance a JOIN registrations r ON r.id = a.registration_id JOIN events e ON e.id = r.event_id
                    JOIN users u ON u.id = r.user_id """ + ("WHERE " + " AND ".join(w) if w else "") + " ORDER BY a.id", a)
        return ["attendance_id", "event", "name", "checked_in_at"], [list(r) for r in rows], None
    if state:
        w.append("s.state = ?"); a.append(state)
    rows = q("""SELECT s.id, COALESCE(e.title, j.title), s.kind, s.title, u.display_name, s.state, s.submitted_at FROM submissions s JOIN users u ON u.id = s.owner_id
                LEFT JOIN events e ON e.id = s.event_id LEFT JOIN journals j ON j.id = s.journal_id """ + ("WHERE " + " AND ".join(w).replace("e.id", "s.event_id") if w else "") + " ORDER BY s.id", a)
    return ["submission_id", "target", "kind", "title", "submitter", "state", "submitted_at"], [list(r) for r in rows], None


def report_args():
    kind = request.args.get("kind", "registrations")
    if kind not in REPORTS:
        abort(404)
    if REPORTS[kind][1] == "admin" and "admin" not in g.roles:
        abort(403)
    ev = request.args.get("event_id", "")
    return kind, ev if ev.isdigit() else "", request.args.get("state", "").strip()[:30]


@bp.route("/admin/reports")
@roles_required("editor", "admin")
def reports():
    kind, ev, st = report_args()
    head, rows, note = report_rows(kind, ev, st)
    kinds = [(k, v[0]) for k, v in REPORTS.items() if v[1] == "editor" or "admin" in g.roles]
    return render_template("admin/reports.html", kind=kind, ev=ev, st=st, head=head, rows=rows[:200], count=len(rows), note=note, kinds=kinds, events=q("SELECT id, title FROM events ORDER BY start_at"))


@bp.route("/admin/reports/<kind>.csv")
@roles_required("editor", "admin")
def report_csv(kind):
    if kind not in REPORTS:
        abort(404)
    if REPORTS[kind][1] == "admin" and "admin" not in g.roles:
        abort(403)
    ev, st = request.args.get("event_id", ""), request.args.get("state", "").strip()[:30]
    head, rows, _n = report_rows(kind, ev if ev.isdigit() else "", st)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(head)
    for r in rows:
        w.writerow([csv_cell(c) for c in r])
    audit("report.export", "report", kind, summary=f"{len(rows)} rows")
    resp = make_response(buf.getvalue())
    resp.headers["Content-Type"] = "text/csv; charset=utf-8"
    resp.headers["Content-Disposition"] = f'attachment; filename="{kind}.csv"'
    return resp


# ---------- audit / operations ----------
@bp.route("/admin/audit")
@roles_required("admin")
def audit_log():
    page = int(request.args.get("page", "1")) if request.args.get("page", "1").isdigit() else 1
    pre = request.args.get("action", "").strip()[:40]
    w, a = ("WHERE action LIKE ? ESCAPE '\\'", [pre.replace("%", "").replace("_", "") + "%"]) if pre else ("", [])
    total = q1(f"SELECT COUNT(*) AS n FROM audit_events {w}", a)["n"]
    rows = q(f"SELECT a.*, u.display_name FROM audit_events a LEFT JOIN users u ON u.id = a.actor_id {w} ORDER BY a.id DESC LIMIT 50 OFFSET {(page - 1) * 50}", a)
    return render_template("admin/audit.html", rows=rows, total=total, page=page, pages=(total + 49) // 50 or 1, pre=pre)


def health():
    cfg = current_app.config
    db_path, upl = Path(cfg["DATABASE"]), Path(cfg["UPLOAD_DIR"])
    c = get_db()
    names = {p.name for p in upl.iterdir() if p.is_file()}
    rows = [r["storage_name"] for r in c.execute("SELECT storage_name FROM files")]
    return dict(db_bytes=db_path.stat().st_size, upload_files=len(names), upload_bytes=sum((upl / n).stat().st_size for n in names),
                integrity=c.execute("PRAGMA integrity_check").fetchone()[0], fk_violations=len(c.execute("PRAGMA foreign_key_check").fetchall()),
                missing_files=len([n for n in rows if n not in names]), schema=c.execute("SELECT MAX(version) FROM schema_version").fetchone()[0],
                version=cfg["APP_VERSION"], counts={t: c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("users", "registrations", "submissions", "articles", "notifications", "audit_events")})


@bp.route("/admin/operations")
@roles_required("admin")
def operations():
    return render_template("admin/operations.html", h=health(), records=q("SELECT m.*, u.display_name FROM maintenance_records m LEFT JOIN users u ON u.id = m.performed_by ORDER BY m.id DESC LIMIT 20"))


@bp.route("/admin/operations/record", methods=["POST"])
@roles_required("admin")
def maintenance_record():
    t, d = request.form.get("title", "").strip(), request.form.get("description", "").strip()
    if not (3 <= len(t) <= 120) or len(d) > 1000:
        flash("Title must be 3-120 characters.", "error")
    else:
        ex("INSERT INTO maintenance_records (title, description, performed_by, performed_at, is_illustrative) VALUES (?,?,?,?,0)", (t, d, g.user["id"], now_iso()))
        audit("maintenance.record", "maintenance", None, summary=t)
        flash("Maintenance recorded.", "success")
    return redirect(url_for("admin.operations"))


@bp.route("/admin/reminders/run", methods=["POST"])
@roles_required("admin")
def reminders_run():
    n = run_reminders()
    audit("reminders.run", "notification", None, summary=f"{n} created")
    flash(f"{n} new reminder(s) created; already-sent reminders were skipped.", "success")
    return redirect(url_for("admin.operations"))


# ---------- backups / reset ----------
def _safe_backup_name(name):
    if not re.fullmatch(r"ichemc-[a-z-]+-\d{8}-\d{6}(-\d+)?\.zip", name):
        abort(404)
    p = Path(current_app.config["BACKUP_DIR"]) / name
    if not p.is_file():
        abort(404)
    return p


@bp.route("/admin/backups")
@roles_required("admin")
def backups():
    return render_template("admin/backups.html", runs=q("SELECT * FROM backup_runs ORDER BY id DESC LIMIT 30"), files=sorted(p.name for p in Path(current_app.config["BACKUP_DIR"]).glob("*.zip")))


@bp.route("/admin/backups/create", methods=["POST"])
@roles_required("admin")
def backup_create():
    name, checksum = bk.create_backup(current_app)
    ex("INSERT INTO backup_runs (filename, checksum, state, summary, created_by, created_at) VALUES (?,?, 'created', 'Database + private uploads (MFA secrets and reset tokens redacted)', ?, ?)", (name, checksum, g.user["id"], now_iso()))
    audit("backup.create", "backup", name)
    flash(f"Backup {name} created.", "success")
    return redirect(url_for("admin.backups"))


@bp.route("/admin/backups/<name>/download")
@roles_required("admin")
def backup_download(name):
    p = _safe_backup_name(name)
    audit("backup.download", "backup", name)
    return send_file(p, as_attachment=True, download_name=name)


@bp.route("/admin/backups/restore", methods=["POST"])
@roles_required("admin")
def backup_restore():
    if request.form.get("confirm") != "RESTORE":
        flash("Type RESTORE to confirm.", "error")
        return redirect(url_for("admin.backups"))
    up, chosen = request.files.get("archive"), request.form.get("existing", "")
    tmp = None
    try:
        if up and up.filename:
            tmp = Path(current_app.config["INSTANCE_DIR"]) / "upload-restore.tmp"
            up.save(tmp)
            src = tmp
        elif chosen:
            src = _safe_backup_name(chosen)
        else:
            flash("Choose a backup file or upload one.", "error")
            return redirect(url_for("admin.backups"))
        actor = g.user["id"]
        get_db().commit()
        dbm.close_db()  # release handle before the files are swapped
        try:
            snap = bk.restore(current_app, src)
        except bk.BackupError as e:
            flash(f"Restore refused: {e} Nothing was changed.", "error")
            return redirect(url_for("admin.backups"))
        except Exception:
            current_app.logger.exception("restore failed")
            flash("Restore failed and was rolled back. Current data is unchanged.", "error")
            return redirect(url_for("admin.backups"))
        if q1("SELECT 1 FROM users WHERE id = ?", (actor,)):
            audit("backup.restore", "backup", src.name if not tmp else "uploaded", summary=f"pre-restore snapshot {snap}", actor=actor)
        flash(f"Restore complete. Pre-restore snapshot: {snap}. Admin MFA and reset links were cleared and must be set up again.", "success")
        return redirect(url_for("admin.backups"))
    finally:
        if tmp:
            tmp.unlink(missing_ok=True)


@bp.route("/admin/demo/reset", methods=["GET", "POST"])
@roles_required("admin")
def demo_reset():
    if request.method == "POST":
        if request.form.get("confirm") != "RESET":
            flash("Type RESET to confirm.", "error")
            return redirect(url_for("admin.demo_reset"))
        from flask import session
        from .services.seed import reset_demo
        get_db().commit()
        dbm.close_db()
        snap, _ = bk.create_backup(current_app, "pre-reset")
        reset_demo(current_app)
        session.clear()
        flash(f"Demo data reset to the seed. A safety backup was kept: {snap}.", "success")
        return redirect(url_for("auth.login"))
    return render_template("admin/reset.html")


# ---------- integrations ----------
@bp.route("/admin/integrations")
@roles_required("admin")
def integrations():
    return render_template("admin/integrations.html", services=q("SELECT * FROM external_services ORDER BY id"),
                           runs=q("SELECT r.*, s.label FROM integration_runs r JOIN external_services s ON s.id = r.service_id ORDER BY r.id DESC LIMIT 20"))


@bp.route("/admin/integrations/<int:sid>/simulate", methods=["POST"])
@roles_required("admin")
def integration_simulate(sid):
    s = q1("SELECT * FROM external_services WHERE id = ?", (sid,))
    if not s:
        abort(404)
    if s["mode"] != "mock" or not s["enabled"]:
        flash("Only enabled simulated services can be run.", "error")
        return redirect(url_for("admin.integrations"))
    fail = request.form.get("outcome") == "fail"
    counts = {"repository_sync": f"{q1('SELECT COUNT(*) AS n FROM articles WHERE state = ' + chr(39) + 'published' + chr(39))['n']} published articles",
              "email_outbox": f"{q1('SELECT COUNT(*) AS n FROM notifications')['n']} messages in local outbox"}
    what = counts.get(s["service_key"], "handshake")
    summary = f"SIMULATED {s['label']}: {'failed (demo)' if fail else 'completed'} - {what}. No remote system was contacted."
    ex("INSERT INTO integration_runs (service_id, entity_type, entity_id, state, summary, created_at) VALUES (?,?,?,?,?,?)",
       (sid, "service", sid, "failed" if fail else "completed", summary, now_iso()))
    audit("integration.simulate", "service", sid, result="failed" if fail else "ok")
    flash(summary, "error" if fail else "success")
    return redirect(url_for("admin.integrations"))


# ---------- enquiries ----------
@bp.route("/admin/enquiries")
@roles_required("admin")
def enquiries():
    st = request.args.get("state", "")
    rows = q("SELECT * FROM enquiries " + ("WHERE state = ? " if st in ("new", "replied", "closed") else "") + "ORDER BY id DESC LIMIT 200", [st] if st in ("new", "replied", "closed") else [])
    return render_template("admin/enquiries.html", rows=rows, st=st)


@bp.route("/admin/enquiries/<int:eid>", methods=["GET", "POST"])
@roles_required("admin")
def enquiry(eid):
    e = q1("SELECT * FROM enquiries WHERE id = ?", (eid,))
    if not e:
        abort(404)
    error = None
    if request.method == "POST":
        reply = request.form.get("reply_text", "").strip()
        if request.form.get("action") == "close":
            ex("UPDATE enquiries SET state = 'closed', handled_by = ? WHERE id = ?", (g.user["id"], eid))
            audit("enquiry.close", "enquiry", eid)
            return redirect(url_for("admin.enquiry", eid=eid))
        if not (5 <= len(reply) <= 2000):
            error = "Reply must be 5 to 2000 characters."
        else:
            ex("UPDATE enquiries SET state = 'replied', reply_text = ?, handled_by = ? WHERE id = ?", (reply, g.user["id"], eid))
            notify(None, "enquiry_reply", f"Re: {e['subject']}", f"To {e['email']} (simulated email, not sent):\n{reply}", enquiry_id=eid)
            audit("enquiry.reply", "enquiry", eid)
            flash("Reply stored in the demo outbox. No email was sent.", "success")
            return redirect(url_for("admin.enquiry", eid=eid))
    return render_template("admin/enquiry.html", e=q1("SELECT * FROM enquiries WHERE id = ?", (eid,)), error=error,
                           sent=q("SELECT * FROM notifications WHERE enquiry_id = ? ORDER BY id", (eid,))), (400 if error else 200)
