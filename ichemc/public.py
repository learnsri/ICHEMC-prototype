"""Public pages, search, published downloads, media, certificate verification, help."""
import io
import re
import hashlib
from pathlib import Path

from flask import Blueprint, abort, current_app, g, jsonify, make_response, redirect, render_template, request, send_file, url_for
from pypdf import PdfReader, PdfWriter
from werkzeug.security import safe_join

from .db import audit, ex, q, q1
from .services import files as fsvc
from .services import pdfs
from .services.assets import ALLOWED_EXT
from .util import now_iso

bp = Blueprint("public", __name__)
HELP_ROLES = ["visitor", "participant", "author", "reviewer", "editor", "admin"]


def event_or_404(slug):
    e = q1("SELECT * FROM events WHERE slug = ? AND published = 1", (slug,))
    if not e:
        abort(404)
    return e


def authors_of(sub_id):
    return ", ".join(r["name"] for r in q("SELECT name FROM submission_authors WHERE submission_id = ? ORDER BY sort_order", (sub_id,)))


@bp.route("/")
def home():
    now = now_iso()
    return render_template(
        "home.html", news=q("SELECT * FROM announcements WHERE published = 1 ORDER BY published_at DESC LIMIT 4"),
        events=q("SELECT * FROM events WHERE published = 1 AND archived = 0 AND end_at >= ? ORDER BY start_at LIMIT 3", (now,)),
        articles=q("""SELECT a.*, COALESCE(i.publication_year, 0) AS yr FROM articles a LEFT JOIN issues i ON i.id = a.issue_id LEFT JOIN journals j ON j.id = i.journal_id
                      WHERE a.state = 'published' AND (a.event_id IS NOT NULL OR (i.state = 'published' AND j.published = 1)) ORDER BY a.publication_date DESC, a.id DESC LIMIT 4"""),
        journals=q("SELECT * FROM journals WHERE published = 1 ORDER BY id"),
        sponsors=q("SELECT * FROM sponsors WHERE active = 1 ORDER BY id LIMIT 6"))


@bp.route("/about")
def about():
    return page("about")


@bp.route("/pages/<slug>")
def page(slug):
    p = q1("SELECT * FROM pages WHERE slug = ? AND published = 1", (slug,))
    if not p:
        abort(404)
    return render_template("page.html", p=p)


@bp.route("/news")
def news():
    return render_template("news.html", items=q("SELECT * FROM announcements WHERE published = 1 ORDER BY published_at DESC"))


@bp.route("/news/<int:nid>")
def news_item(nid):
    n = q1("SELECT * FROM announcements WHERE id = ? AND published = 1", (nid,))
    if not n:
        abort(404)
    return render_template("news_item.html", n=n)


@bp.route("/contact", methods=["GET", "POST"])
def contact():
    f, errors = request.form, {}
    if request.method == "POST":
        name, email, subj, msg = (f.get(k, "").strip() for k in ("name", "email", "subject", "message"))
        if not (2 <= len(name) <= 80):
            errors["name"] = "Enter your name (2-80 characters)."
        if not re.match(r"^[^@\s]{1,64}@[^@\s]+\.[^@\s]{2,}$", email) or len(email) > 120:
            errors["email"] = "Enter a valid email address."
        if not (3 <= len(subj) <= 120):
            errors["subject"] = "Subject must be 3 to 120 characters."
        if not (10 <= len(msg) <= 2000):
            errors["message"] = "Message must be 10 to 2000 characters."
        if not errors:
            eid = ex("INSERT INTO enquiries (name, email, subject, message, created_at) VALUES (?,?,?,?,?)", (name, email, subj, msg, now_iso())).lastrowid
            audit("enquiry.create", "enquiry", eid, actor=None)
            return render_template("contact.html", done=True, errors={}, f={})
    return render_template("contact.html", done=False, errors=errors, f=f), (400 if errors else 200)


# ---------- conferences ----------
@bp.route("/conferences")
def conferences():
    now = now_iso()
    return render_template("conferences.html", upcoming=q("SELECT * FROM events WHERE published = 1 AND archived = 0 AND end_at >= ? ORDER BY start_at", (now,)),
                           past_n=q1("SELECT COUNT(*) AS n FROM events WHERE published = 1 AND (archived = 1 OR end_at < ?)", (now,))["n"])


@bp.route("/conferences/archive")
def conference_archive():
    now = now_iso()
    rows = q("""SELECT e.*, (SELECT COUNT(*) FROM articles a WHERE a.event_id = e.id AND a.state = 'published') AS n_articles
                FROM events e WHERE e.published = 1 AND (e.archived = 1 OR e.end_at < ?) ORDER BY e.start_at DESC""", (now,))
    return render_template("archive.html", events=rows)


@bp.route("/conferences/<slug>")
def conference(slug):
    e = event_or_404(slug)
    return render_template(
        "conference.html", e=e, tracks=q("SELECT * FROM tracks WHERE event_id = ? ORDER BY name", (e["id"],)),
        fees=q("SELECT * FROM fee_categories WHERE event_id = ? AND active = 1 ORDER BY amount_minor", (e["id"],)),
        sponsors=q("""SELECT s.*, es.tier FROM sponsors s JOIN event_sponsors es ON es.sponsor_id = s.id WHERE es.event_id = ? AND s.active = 1 ORDER BY es.sort_order""", (e["id"],)),
        speakers=q("""SELECT p.* FROM people p JOIN event_people ep ON ep.person_id = p.id WHERE ep.event_id = ? AND ep.kind = 'speaker' AND p.active = 1 ORDER BY ep.sort_order LIMIT 4""", (e["id"],)),
        n_articles=q1("SELECT COUNT(*) AS n FROM articles WHERE event_id = ? AND state = 'published'", (e["id"],))["n"],
        my_reg=q1("SELECT id FROM registrations WHERE event_id = ? AND user_id = ?", (e["id"], g.user["id"])) if g.user else None, now=now_iso())


def _programme_data(e):
    sessions = q("SELECT * FROM sessions WHERE event_id = ? ORDER BY start_at", (e["id"],))
    slots = {}
    for s in q("""SELECT ps.*, p.name AS person_name FROM presentation_slots ps JOIN sessions se ON se.id = ps.session_id LEFT JOIN people p ON p.id = ps.person_id
                  WHERE se.event_id = ? ORDER BY ps.start_at""", (e["id"],)):
        slots.setdefault(s["session_id"], []).append(s)
    return sessions, slots


@bp.route("/conferences/<slug>/programme")
def programme(slug):
    e = event_or_404(slug)
    sessions, slots = _programme_data(e)
    return render_template("programme.html", e=e, sessions=sessions, slots=slots)


@bp.route("/conferences/<slug>/programme.pdf")
def programme_pdf(slug):
    e = event_or_404(slug)
    sessions, slots = _programme_data(e)
    return pdf_response(pdfs.programme(e, sessions, slots), f"programme-{slug}.pdf")


@bp.route("/conferences/<slug>/people")
def people(slug):
    e = event_or_404(slug)
    rows = q("""SELECT p.*, ep.kind, ep.committee_name FROM event_people ep JOIN people p ON p.id = ep.person_id
                WHERE ep.event_id = ? AND p.active = 1 ORDER BY ep.kind, ep.committee_name, ep.sort_order""", (e["id"],))
    groups = {}
    for r in rows:
        key = {"speaker": "Speakers", "organiser": "Organising committee"}.get(r["kind"], r["committee_name"] or "Technical committee")
        groups.setdefault(key, []).append(r)
    return render_template("people.html", e=e, groups=groups)


@bp.route("/conferences/<slug>/guidelines")
def guidelines(slug):
    e = event_or_404(slug)
    gl = q("SELECT * FROM guidelines WHERE published = 1 AND (event_id = ? OR (event_id IS NULL AND journal_id IS NULL)) ORDER BY id DESC", (e["id"],))
    return render_template("guidelines.html", e=e, gl=gl)


# ---------- journals / articles ----------
@bp.route("/journals")
def journals():
    return render_template("journals.html", items=q("""SELECT j.*, (SELECT COUNT(*) FROM issues i WHERE i.journal_id = j.id AND i.state = 'published') AS n_issues
                                                       FROM journals j WHERE j.published = 1 ORDER BY j.id"""))


@bp.route("/journals/<slug>")
def journal(slug):
    j = q1("SELECT * FROM journals WHERE slug = ? AND published = 1", (slug,))
    if not j:
        abort(404)
    return render_template(
        "journal.html", j=j, issues=q("SELECT * FROM issues WHERE journal_id = ? AND state = 'published' ORDER BY publication_year DESC, volume DESC, number DESC", (j["id"],)),
        board=q("""SELECT p.name, p.affiliation, jb.position FROM journal_board jb JOIN people p ON p.id = jb.person_id WHERE jb.journal_id = ? ORDER BY jb.sort_order""", (j["id"],)),
        gl=q("SELECT * FROM guidelines WHERE journal_id = ? AND published = 1 ORDER BY id DESC", (j["id"],)),
        services=q("SELECT * FROM external_services WHERE enabled = 1 ORDER BY id"))


@bp.route("/issues/<int:iid>")
def issue(iid):
    i = q1("SELECT i.*, j.title AS jtitle, j.slug AS jslug FROM issues i JOIN journals j ON j.id = i.journal_id WHERE i.id = ? AND i.state = 'published' AND j.published = 1", (iid,))
    if not i:
        abort(404)
    arts = q("SELECT * FROM articles WHERE issue_id = ? AND state = 'published' ORDER BY id", (iid,))
    return render_template("issue.html", i=i, arts=arts, authors=authors_of)


def _article(slug):
    a = q1("""SELECT a.*, i.volume, i.number, i.publication_year, i.id AS iid, j.title AS jtitle, j.slug AS jslug, e.title AS etitle, e.slug AS eslug, e.id AS eid
              FROM articles a LEFT JOIN issues i ON i.id = a.issue_id LEFT JOIN journals j ON j.id = i.journal_id LEFT JOIN events e ON e.id = a.event_id
              WHERE a.slug = ? AND a.state = 'published' AND (a.event_id IS NOT NULL OR (i.state = 'published' AND j.published = 1))""", (slug,))
    if not a:
        abort(404)
    return a


@bp.route("/articles/<slug>")
def article(slug):
    a = _article(slug)
    auth = q("SELECT * FROM submission_authors WHERE submission_id = ? ORDER BY sort_order", (a["submission_id"],))
    return render_template("article.html", a=a, authors=auth, doi=q1("SELECT * FROM doi_records WHERE article_id = ?", (a["id"],)))


@bp.route("/articles/<slug>/pdf")
def article_pdf(slug):
    a = _article(slug)
    if not a["approved_file_id"]:
        abort(404)
    return send_file_row(q1("SELECT * FROM files WHERE id = ?", (a["approved_file_id"],)))


def like(term):
    return "%" + term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


@bp.route("/publications/search")
def search():
    a = request.args
    title, author, kw, year = (a.get(k, "").strip()[:100] for k in ("title", "author", "keyword", "year"))
    sql = ["""SELECT a.*, COALESCE(i.publication_year, CAST(substr(a.publication_date,1,4) AS INTEGER)) AS yr,
              (SELECT GROUP_CONCAT(name, ', ') FROM (SELECT name FROM submission_authors WHERE submission_id = a.submission_id ORDER BY sort_order)) AS authors
              FROM articles a LEFT JOIN issues i ON i.id = a.issue_id LEFT JOIN journals j ON j.id = i.journal_id
              WHERE a.state = 'published' AND (a.event_id IS NOT NULL OR (i.state = 'published' AND j.published = 1))"""]
    args = []
    if title:
        sql.append("AND a.title LIKE ? ESCAPE '\\'"); args.append(like(title))
    if kw:
        sql.append("AND (a.keywords LIKE ? ESCAPE '\\' OR a.abstract LIKE ? ESCAPE '\\')"); args += [like(kw)] * 2
    if author:
        sql.append("AND EXISTS (SELECT 1 FROM submission_authors sa WHERE sa.submission_id = a.submission_id AND sa.name LIKE ? ESCAPE '\\')"); args.append(like(author))
    if year.isdigit():
        sql.append("AND COALESCE(i.publication_year, CAST(substr(a.publication_date,1,4) AS INTEGER)) = ?"); args.append(int(year))
    rows = q(" ".join(sql) + " ORDER BY a.publication_date DESC, a.id DESC LIMIT 100", args)
    return render_template("search.html", rows=rows, f=a, filtered=any([title, author, kw, year]), bad_year=bool(year) and not year.isdigit())


@bp.route("/proceedings/<int:eid>")
def proceedings(eid):
    e = q1("SELECT * FROM events WHERE id = ? AND published = 1", (eid,))
    if not e:
        abort(404)
    rows = q("SELECT * FROM articles WHERE event_id = ? AND state = 'published' ORDER BY id", (eid,))
    return render_template("proceedings.html", e=e, rows=rows, authors=authors_of)


@bp.route("/proceedings/<int:eid>.pdf")
def proceedings_pdf(eid):
    e = q1("SELECT * FROM events WHERE id = ? AND published = 1", (eid,))
    if not e:
        abort(404)
    rows = q("""SELECT a.*, s.kind, d.local_identifier AS doi FROM articles a JOIN submissions s ON s.id = a.submission_id LEFT JOIN doi_records d ON d.article_id = a.id
                WHERE a.event_id = ? AND a.state = 'published' ORDER BY a.id""", (eid,))
    items = [dict(title=r["title"], abstract=r["abstract"], keywords=r["keywords"], authors=authors_of(r["submission_id"]), doi=r["doi"]) for r in rows]
    w = PdfWriter()
    w.append(PdfReader(io.BytesIO(pdfs.proceedings_front(e, items))))
    for r in rows:
        if r["kind"] == "full_paper" and r["approved_file_id"]:
            try:
                w.append(PdfReader(str(fsvc.disk_path(q1("SELECT * FROM files WHERE id = ?", (r["approved_file_id"],))))))
            except Exception:
                continue  # unreadable member PDF is skipped; abstract is still in the front matter
    buf = io.BytesIO()
    w.write(buf)
    return pdf_response(buf.getvalue(), f"proceedings-{e['slug']}.pdf")


# ---------- files / media ----------
def pdf_response(data, name):
    resp = make_response(data)
    resp.headers["Content-Type"] = "application/pdf"
    resp.headers["Content-Disposition"] = f'inline; filename="{name}"'
    return resp


def send_file_row(f):
    return send_file(fsvc.disk_path(f), mimetype=f["mime"], download_name=f["original_name"], as_attachment=False, max_age=0)


@bp.route("/files/<int:fid>")
def file_download(fid):
    f = q1("SELECT * FROM files WHERE id = ?", (fid,))
    if not f or not fsvc.can_read(g.user, g.roles, f):
        abort(404)
    return send_file_row(f)


@bp.route("/media/<path:rel>")
def media(rel):
    base = Path(current_app.config["ASSETS_DIR"])
    p = safe_join(str(base), rel)
    if not p or Path(rel).suffix.lower() not in ALLOWED_EXT:
        abort(404)
    p = Path(p)
    if not p.is_file():
        return redirect("/static/img/fallback.svg")
    return send_file(_web_copy(p), max_age=3600)


def _web_copy(p, limit=250_000, max_px=1600):
    """Oversized originals (MBs) block the single-threaded server: serve a cached downscaled copy; originals untouched."""
    st = p.stat()
    if st.st_size <= limit:
        return p
    out = Path(current_app.config["INSTANCE_DIR"]) / "media-cache" / f"{hashlib.sha1(str(p).encode()).hexdigest()[:16]}-{st.st_mtime_ns}{p.suffix.lower()}"
    if not out.is_file():
        try:
            from PIL import Image, ImageOps
            out.parent.mkdir(exist_ok=True)
            with Image.open(p) as im:
                im = ImageOps.exif_transpose(im)
                im.thumbnail((max_px, max_px))
                if p.suffix.lower() in (".jpg", ".jpeg"):
                    im.convert("RGB").save(out, "JPEG", quality=82, optimize=True, progressive=True)
                else:
                    im.save(out, optimize=True)
        except Exception:
            out.unlink(missing_ok=True)
            return p
    return out


# ---------- verification, connections, help, health ----------
@bp.route("/verify/certificate/<code>")
def verify_certificate(code):
    c = q1("""SELECT c.*, u.display_name, e.title AS etitle FROM certificates c JOIN registrations r ON r.id = c.registration_id
              JOIN users u ON u.id = r.user_id JOIN events e ON e.id = r.event_id WHERE c.verification_code = ?""", (code[:40],))
    return render_template("verify.html", c=c, code=code[:40]), (200 if c else 404)


@bp.route("/connections")
def connections():
    runs = q("""SELECT r.*, s.label FROM integration_runs r JOIN external_services s ON s.id = r.service_id ORDER BY r.id DESC LIMIT 5""")
    return render_template("connections.html", services=q("SELECT * FROM external_services WHERE enabled = 1 ORDER BY id"), runs=runs)


@bp.route("/help")
@bp.route("/help/<role>")
def help_page(role=None):
    if role is not None and role not in HELP_ROLES:
        abort(404)
    return render_template("help.html", role=role, roles=HELP_ROLES)


@bp.route("/healthz")
def healthz():
    try:
        q1("SELECT 1")
        ok = True
    except Exception:
        ok = False
    return jsonify(status="ok" if ok else "error", version=current_app.config["APP_VERSION"]), (200 if ok else 503)
