"""Submissions, peer review, revisions, decisions, publication, local DOI simulation."""
import os
import re
from datetime import timedelta
from pathlib import Path

from flask import Blueprint, abort, current_app, flash, g, redirect, render_template, request, url_for

from .auth import login_required, roles_required
from .db import audit, ex, get_db, notify, q, q1
from .services import files as fsvc
from .services import pdfs
from .services.files import UploadError
from .util import iso, local_input_to_utc, now_iso, parse_iso, slugify, utcnow

bp = Blueprint("publishing", __name__)
EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]+\.[^@\s]{2,}$")
MAX_AUTHORS, MAX_SUPPORT = 5, 3


class Flow(Exception):
    pass


def my_sub(sid):
    s = q1("SELECT * FROM submissions WHERE id = ? AND owner_id = ?", (sid, g.user["id"]))
    if not s:
        abort(404)
    return s


def target_of(s):
    if s["event_id"]:
        e = q1("SELECT * FROM events WHERE id = ?", (s["event_id"],))
        return dict(kind="event", id=e["id"], title=e["title"], row=e)
    j = q1("SELECT * FROM journals WHERE id = ?", (s["journal_id"],))
    return dict(kind="journal", id=j["id"], title=j["title"], row=j)


def staff_notify(subject, body):
    for u in q("SELECT DISTINCT u.id FROM users u JOIN user_roles r ON r.user_id = u.id WHERE r.role IN ('editor','admin') AND u.active = 1"):
        notify(u["id"], "submission", subject, body)


def read_authors(f):
    out, errors = [], {}
    for i in range(MAX_AUTHORS):
        name, email = f.get(f"author_name_{i}", "").strip(), f.get(f"author_email_{i}", "").strip()
        if not name and not email:
            continue
        if not (2 <= len(name) <= 80) or not EMAIL_RE.match(email):
            errors["authors"] = "Each author needs a name (2-80 chars) and a valid email."
        out.append(dict(name=name, email=email, affiliation=f.get(f"author_aff_{i}", "").strip()[:120], corr=f.get("corresponding") == str(i)))
    if not out:
        errors["authors"] = "Add at least one author."
    return out, errors


def read_meta(f, errors):
    title, abstract, kw = f.get("title", "").strip(), f.get("abstract", "").strip(), f.get("keywords", "").strip()
    if not (5 <= len(title) <= 200):
        errors["title"] = "Title must be 5 to 200 characters."
    if not (30 <= len(abstract) <= 3000):
        errors["abstract"] = "Abstract must be 30 to 3000 characters."
    if not (2 <= len(kw) <= 200):
        errors["keywords"] = "Add keywords (comma separated)."
    return title, abstract, kw


def save_files(main, extra, owner_id, need_main):
    """Validate+store uploads; on failure remove files already written. Returns (main_id, [support_ids])."""
    saved = []
    try:
        mid = None
        if main and main.filename:
            mid = fsvc.save_upload(main, "manuscript", owner_id, ("pdf",)); saved.append(mid)
        elif need_main:
            raise UploadError("A PDF manuscript is required for a full paper.")
        extras = [x for x in extra if x and x.filename][:MAX_SUPPORT + 1]
        if len(extras) > MAX_SUPPORT:
            raise UploadError(f"At most {MAX_SUPPORT} supporting files are allowed.")
        sids = []
        for x in extras:
            sids.append(fsvc.save_upload(x, "supporting", owner_id, ("pdf", "png", "jpg", "jpeg"))); saved.append(sids[-1])
        return mid, sids
    except UploadError:
        for fid in saved:
            r = q1("SELECT storage_name FROM files WHERE id = ?", (fid,))
            try:
                os.remove(Path(current_app.config["UPLOAD_DIR"]) / r["storage_name"])
            except OSError:
                pass
        raise


def add_version(sid, file_id, support_ids, note, user_id):
    n = q1("SELECT COALESCE(MAX(version_number),0)+1 AS n FROM manuscript_versions WHERE submission_id = ?", (sid,))["n"]
    vid = ex("INSERT INTO manuscript_versions (submission_id, version_number, file_id, author_note, created_by, created_at) VALUES (?,?,?,?,?,?)",
             (sid, n, file_id, note[:1000], user_id, now_iso())).lastrowid
    for s in support_ids:
        ex("INSERT INTO supporting_files (submission_id, version_id, file_id) VALUES (?,?,?)", (sid, vid, s))
    ex("UPDATE submissions SET current_version_id = ?, updated_at = ? WHERE id = ?", (vid, now_iso(), sid))
    return vid


def deadline_info(s):
    if not s["event_id"]:
        return None
    e = q1("SELECT abstract_deadline, paper_deadline FROM events WHERE id = ?", (s["event_id"],))
    return e["abstract_deadline"] if s["kind"] == "abstract" else e["paper_deadline"]


# ---------- author ----------
@bp.route("/submissions")
@roles_required("author")
def submissions():
    rows = q("SELECT s.*, (SELECT COUNT(*) FROM manuscript_versions v WHERE v.submission_id = s.id) AS nver FROM submissions s WHERE owner_id = ? ORDER BY id DESC", (g.user["id"],))
    return render_template("submissions.html", rows=rows)


@bp.route("/submissions/new", methods=["GET", "POST"])
@roles_required("author")
def submission_new():
    eid, jid = request.values.get("event", ""), request.values.get("journal", "")
    event = q1("SELECT * FROM events WHERE id = ? AND published = 1 AND archived = 0", (eid,)) if eid.isdigit() else None
    journal = q1("SELECT * FROM journals WHERE id = ? AND published = 1", (jid,)) if jid.isdigit() else None
    if not event and not journal:
        return render_template("submission_picker.html", events=q("SELECT * FROM events WHERE published = 1 AND archived = 0 AND paper_deadline > ? ORDER BY start_at", (now_iso(),)),
                               journals=q("SELECT * FROM journals WHERE published = 1"))
    gl = q("SELECT * FROM guidelines WHERE published = 1 AND (event_id IS ? OR journal_id IS ?) ORDER BY id DESC", (event["id"] if event else None, journal["id"] if journal else None))
    tracks = q("SELECT * FROM tracks WHERE event_id = ?", (event["id"],)) if event else []
    f, errors = request.form, {}
    if request.method == "POST":
        title, abstract, kw = read_meta(f, errors)
        authors, aerr = read_authors(f)
        errors.update(aerr)
        kind = f.get("kind", "full_paper") if event else "full_paper"
        if kind not in ("abstract", "full_paper"):
            errors["kind"] = "Choose a submission type."
        track = f.get("track_id", "")
        if event and tracks and not any(str(t["id"]) == track for t in tracks):
            errors["track_id"] = "Choose a track for this event."
        if not errors:
            try:
                mid, sids = save_files(request.files.get("manuscript"), request.files.getlist("supporting"), g.user["id"], need_main=False)
            except UploadError as e:
                errors["manuscript"] = str(e)
        if not errors:
            t = now_iso()
            sid = ex("""INSERT INTO submissions (owner_id, event_id, journal_id, track_id, kind, title, abstract, keywords, state, created_at, updated_at)
                        VALUES (?,?,?,?,?,?,?,?, 'draft', ?, ?)""",
                     (g.user["id"], event["id"] if event else None, journal["id"] if journal else None, int(track) if event and tracks else None, kind, title, abstract, kw, t, t)).lastrowid
            for i, a in enumerate(authors):
                ex("INSERT INTO submission_authors (submission_id, user_id, name, email, affiliation, is_corresponding, sort_order) VALUES (?,?,?,?,?,?,?)",
                   (sid, (q1("SELECT id FROM users WHERE email = ?", (a["email"],)) or {"id": None})["id"], a["name"], a["email"], a["affiliation"], int(a["corr"] or (i == 0 and not any(x["corr"] for x in authors))), i))
            add_version(sid, mid, sids, f.get("author_note", ""), g.user["id"])
            audit("submission.create", "submission", sid, summary=kind)
            flash("Draft saved. Review it, then submit when ready.", "success")
            return redirect(url_for("publishing.submission", sid=sid))
        get_db().rollback()
    return render_template("submission_form.html", event=event, journal=journal, gl=gl, tracks=tracks, errors=errors, f=f, edit=None,
                           me=g.user), (400 if errors else 200)


@bp.route("/submissions/<int:sid>")
@roles_required("author")
def submission(sid):
    s = my_sub(sid)
    versions = q("""SELECT v.*, f.original_name, f.id AS fid FROM manuscript_versions v LEFT JOIN files f ON f.id = v.file_id WHERE v.submission_id = ? ORDER BY v.version_number""", (sid,))
    decisions = q("SELECT d.*, v.version_number FROM decisions d JOIN manuscript_versions v ON v.id = d.version_id WHERE d.submission_id = ? ORDER BY d.id", (sid,))
    # author-safe projection: no reviewer identity, no editor_note column selected
    reviews = q("""SELECT rv.rating, rv.recommendation, rv.author_feedback, rv.submitted_at, v.version_number FROM reviews rv
                   JOIN review_assignments ra ON ra.id = rv.assignment_id JOIN manuscript_versions v ON v.id = ra.version_id
                   WHERE ra.submission_id = ? ORDER BY v.version_number, rv.id""", (sid,))
    return render_template("submission.html", s=s, t=target_of(s), versions=versions, decisions=decisions, reviews=reviews, deadline=deadline_info(s), now=now_iso(),
                           authors=q("SELECT * FROM submission_authors WHERE submission_id = ? ORDER BY sort_order", (sid,)),
                           article=q1("""SELECT a.slug, (a.event_id IS NOT NULL OR i.state = 'published') AS public FROM articles a LEFT JOIN issues i ON i.id = a.issue_id
                                   WHERE a.submission_id = ? AND a.state = 'published'""", (sid,)))


@bp.route("/submissions/<int:sid>/edit", methods=["GET", "POST"])
@roles_required("author")
def submission_edit(sid):
    s = my_sub(sid)
    if s["state"] != "draft":
        abort(409)
    t = target_of(s)
    f, errors = request.form, {}
    if request.method == "POST":
        title, abstract, kw = read_meta(f, errors)
        authors, aerr = read_authors(f)
        errors.update(aerr)
        if not errors:
            try:
                mid, sids = save_files(request.files.get("manuscript"), request.files.getlist("supporting"), g.user["id"], need_main=False)
            except UploadError as e:
                errors["manuscript"] = str(e)
        if not errors:
            ex("UPDATE submissions SET title = ?, abstract = ?, keywords = ?, updated_at = ? WHERE id = ?", (title, abstract, kw, now_iso(), sid))
            ex("DELETE FROM submission_authors WHERE submission_id = ?", (sid,))
            for i, a in enumerate(authors):
                ex("INSERT INTO submission_authors (submission_id, user_id, name, email, affiliation, is_corresponding, sort_order) VALUES (?,?,?,?,?,?,?)",
                   (sid, (q1("SELECT id FROM users WHERE email = ?", (a["email"],)) or {"id": None})["id"], a["name"], a["email"], a["affiliation"], int(a["corr"] or (i == 0 and not any(x["corr"] for x in authors))), i))
            if mid or sids:  # draft only: replace file on the draft version rather than adding history
                v = q1("SELECT * FROM manuscript_versions WHERE id = ?", (s["current_version_id"],))
                if mid:
                    ex("UPDATE manuscript_versions SET file_id = ? WHERE id = ?", (mid, v["id"]))
                for x in sids:
                    ex("INSERT INTO supporting_files (submission_id, version_id, file_id) VALUES (?,?,?)", (sid, v["id"], x))
            audit("submission.edit", "submission", sid)
            flash("Draft updated.", "success")
            return redirect(url_for("publishing.submission", sid=sid))
        get_db().rollback()
    if request.method == "GET":
        auths = q("SELECT * FROM submission_authors WHERE submission_id = ? ORDER BY sort_order", (sid,))
        f = {"title": s["title"], "abstract": s["abstract"], "keywords": s["keywords"], "corresponding": str(next((i for i, a in enumerate(auths) if a["is_corresponding"]), 0))}
        for i, a in enumerate(auths):
            f.update({f"author_name_{i}": a["name"], f"author_email_{i}": a["email"], f"author_aff_{i}": a["affiliation"]})
    return render_template("submission_form.html", event=t["row"] if t["kind"] == "event" else None, journal=t["row"] if t["kind"] == "journal" else None,
                           gl=[], tracks=[], errors=errors, f=f, edit=s, me=g.user), (400 if errors else 200)


@bp.route("/submissions/<int:sid>/submit", methods=["POST"])
@roles_required("author")
def submission_submit(sid):
    s = my_sub(sid)
    try:
        if s["state"] != "draft":
            raise Flow("Only a draft can be submitted.")
        v = q1("SELECT * FROM manuscript_versions WHERE id = ?", (s["current_version_id"],))
        if s["kind"] == "full_paper" and not v["file_id"]:
            raise Flow("Upload the PDF manuscript before submitting.")
        if not q1("SELECT 1 FROM submission_authors WHERE submission_id = ?", (sid,)):
            raise Flow("Add at least one author.")
        dl = deadline_info(s)
        if dl and dl < now_iso():
            raise Flow("The submission deadline for this event has passed.")
        ex("UPDATE submissions SET state = 'submitted', submitted_at = ?, updated_at = ? WHERE id = ?", (now_iso(), now_iso(), sid))
        audit("submission.submit", "submission", sid)
        staff_notify("New submission awaiting editor", f"“{s['title']}” was submitted. Open /editor/submissions/{sid}.")
        notify(g.user["id"], "submission", "Submission received", f"“{s['title']}” is submitted and now frozen until an editor responds.")
        flash("Submitted. Your manuscript is now frozen for editorial review.", "success")
    except Flow as e:
        get_db().rollback()
        flash(str(e), "error")
    return redirect(url_for("publishing.submission", sid=sid))


@bp.route("/submissions/<int:sid>/revise", methods=["GET", "POST"])
@roles_required("author")
def submission_revise(sid):
    s = my_sub(sid)
    if s["state"] != "revision_requested":
        abort(409)
    f, errors = request.form, {}
    if request.method == "POST":
        title, abstract, kw = read_meta(f, errors)
        if not errors:
            try:
                mid, sids = save_files(request.files.get("manuscript"), request.files.getlist("supporting"), g.user["id"], need_main=s["kind"] == "full_paper")
            except UploadError as e:
                errors["manuscript"] = str(e)
        if not errors:
            ex("UPDATE submissions SET title = ?, abstract = ?, keywords = ?, state = 'revised', updated_at = ? WHERE id = ?", (title, abstract, kw, now_iso(), sid))
            add_version(sid, mid, sids, f.get("author_note", ""), g.user["id"])  # new immutable version; history kept
            audit("submission.revise", "submission", sid)
            staff_notify("Revised manuscript received", f"A new version of “{title}” awaits re-review at /editor/submissions/{sid}.")
            flash("Revision uploaded as a new version.", "success")
            return redirect(url_for("publishing.submission", sid=sid))
        get_db().rollback()
    if request.method == "GET":
        f = s
    return render_template("revise.html", s=s, errors=errors, f=f), (400 if errors else 200)


# ---------- reviewer ----------
def my_assignment(aid):
    a = q1("""SELECT ra.*, s.title, s.abstract, s.keywords, s.kind, v.version_number, v.file_id FROM review_assignments ra JOIN submissions s ON s.id = ra.submission_id
              JOIN manuscript_versions v ON v.id = ra.version_id WHERE ra.id = ? AND ra.reviewer_id = ?""", (aid, g.user["id"]))
    if not a:
        abort(404)
    return a


@bp.route("/reviews")
@roles_required("reviewer")
def reviews():
    return render_template("reviews.html", rows=q("""SELECT ra.*, s.title FROM review_assignments ra JOIN submissions s ON s.id = ra.submission_id
                                                     WHERE ra.reviewer_id = ? ORDER BY ra.state = 'completed', ra.due_at""", (g.user["id"],)), now=now_iso())


@bp.route("/reviews/<int:aid>")
@roles_required("reviewer")
def review(aid):
    a = my_assignment(aid)  # authors and owner are deliberately never loaded here
    support = q("SELECT f.id, f.original_name FROM supporting_files sf JOIN files f ON f.id = sf.file_id WHERE sf.version_id = ?", (a["version_id"],))
    done = q1("SELECT * FROM reviews WHERE assignment_id = ?", (aid,))
    return render_template("review.html", a=a, support=support, done=done, now=now_iso())


@bp.route("/reviews/<int:aid>/<action>", methods=["POST"])
@roles_required("reviewer")
def review_action(aid, action):
    a = my_assignment(aid)
    back = redirect(url_for("publishing.review", aid=aid))
    try:
        if action in ("accept", "decline"):
            n = ex("UPDATE review_assignments SET state = ? WHERE id = ? AND state = 'invited'", ("accepted" if action == "accept" else "declined", aid)).rowcount
            if n != 1:
                raise Flow("This invitation has already been answered.")
            audit("review." + action, "assignment", aid)
            staff_notify(f"Reviewer {action}ed invitation", f"Assignment #{aid} for submission #{a['submission_id']} was {action}ed.")
            flash("Invitation " + action + "ed.", "success")
        elif action == "submit":
            f = request.form
            if a["state"] != "accepted":
                raise Flow("Accept the invitation before submitting a review.")
            if a["due_at"] < now_iso():
                raise Flow("The review deadline has passed. Ask the editor for an extension.")
            rating = f.get("rating", "")
            if not (rating.isdigit() and 1 <= int(rating) <= 5) or f.get("recommendation") not in ("accept", "revise", "reject"):
                raise Flow("Give a rating from 1 to 5 and a recommendation.")
            fb, note = f.get("author_feedback", "").strip(), f.get("editor_note", "").strip()
            if not (10 <= len(fb) <= 4000) or len(note) > 2000:
                raise Flow("Feedback for the author must be 10 to 4000 characters.")
            ex("INSERT INTO reviews (assignment_id, rating, recommendation, author_feedback, editor_note, submitted_at) VALUES (?,?,?,?,?,?)",
               (aid, int(rating), f["recommendation"], fb, note, now_iso()))
            ex("UPDATE review_assignments SET state = 'completed' WHERE id = ?", (aid,))
            audit("review.submit", "assignment", aid)
            staff_notify("Review submitted", f"A review for submission #{a['submission_id']} is ready at /editor/submissions/{a['submission_id']}.")
            flash("Review submitted. It can no longer be edited.", "success")
        else:
            abort(404)
    except Flow as e:
        get_db().rollback()
        flash(str(e), "error")
    return back


# ---------- editor ----------
def sub_or_404(sid):
    s = q1("SELECT s.*, u.display_name AS owner_name FROM submissions s JOIN users u ON u.id = s.owner_id WHERE s.id = ? AND s.state != 'draft'", (sid,))
    if not s:
        abort(404)
    return s


@bp.route("/editor/submissions")
@roles_required("editor", "admin")
def editor_queue():
    st, tgt = request.args.get("state", ""), request.args.get("target", "")
    sql, args = ["SELECT s.*, e.title AS etitle, j.title AS jtitle FROM submissions s LEFT JOIN events e ON e.id = s.event_id LEFT JOIN journals j ON j.id = s.journal_id WHERE s.state != 'draft'"], []
    if st:
        sql.append("AND s.state = ?"); args.append(st)
    if tgt[:2] in ("e:", "j:") and tgt[2:].isdigit():
        sql.append("AND s." + ("event_id" if tgt[0] == "e" else "journal_id") + " = ?"); args.append(int(tgt[2:]))
    rows = q(" ".join(sql) + " ORDER BY s.id DESC", args)
    return render_template("editor/queue.html", rows=rows, st=st, tgt=tgt, events=q("SELECT id, title FROM events"), journals=q("SELECT id, title FROM journals"))


@bp.route("/editor/submissions/<int:sid>")
@roles_required("editor", "admin")
def editor_submission(sid):
    s = sub_or_404(sid)
    cur = s["current_version_id"]
    assigns = q("""SELECT ra.*, u.display_name AS reviewer_name, v.version_number, rv.rating, rv.recommendation, rv.author_feedback, rv.editor_note
                   FROM review_assignments ra JOIN users u ON u.id = ra.reviewer_id JOIN manuscript_versions v ON v.id = ra.version_id
                   LEFT JOIN reviews rv ON rv.assignment_id = ra.id WHERE ra.submission_id = ? ORDER BY ra.id""", (sid,))
    authors = q("SELECT * FROM submission_authors WHERE submission_id = ? ORDER BY sort_order", (sid,))
    emails = {a["email"].lower() for a in authors} | {s["owner_id"]}
    cand = [r for r in q("SELECT u.id, u.display_name, u.email FROM users u JOIN user_roles r ON r.user_id = u.id WHERE r.role = 'reviewer' AND u.active = 1 ORDER BY u.display_name")
            if r["email"].lower() not in emails and r["id"] not in emails and not q1("SELECT 1 FROM submission_authors WHERE submission_id = ? AND user_id = ?", (sid, r["id"]))]
    t = target_of(s)
    issues = q("SELECT i.*, j.title AS jtitle FROM issues i JOIN journals j ON j.id = i.journal_id WHERE i.journal_id = ? ORDER BY i.publication_year DESC, i.volume DESC", (s["journal_id"],)) if s["journal_id"] else []
    art = q1("""SELECT a.*, (a.event_id IS NOT NULL OR i.state = 'published') AS public FROM articles a LEFT JOIN issues i ON i.id = a.issue_id WHERE a.submission_id = ?""", (sid,))
    return render_template("editor/submission.html", s=s, t=t, authors=authors, assigns=assigns, cand=cand, issues=issues, art=art, now=now_iso(),
                           versions=q("""SELECT v.*, f.original_name, f.id AS fid FROM manuscript_versions v LEFT JOIN files f ON f.id = v.file_id WHERE v.submission_id = ? ORDER BY v.version_number""", (sid,)),
                           decisions=q("SELECT d.*, u.display_name AS editor FROM decisions d JOIN users u ON u.id = d.editor_id WHERE d.submission_id = ? ORDER BY d.id", (sid,)),
                           doi=q1("SELECT * FROM doi_records WHERE article_id = ?", (art["id"],)) if art else None, cur=cur)


def conflicted(s, reviewer_id):
    r = q1("SELECT email FROM users WHERE id = ?", (reviewer_id,))
    if not r:
        return True
    return (s["owner_id"] == reviewer_id or q1("SELECT 1 FROM submission_authors WHERE submission_id = ? AND (user_id = ? OR lower(email) = lower(?))", (s["id"], reviewer_id, r["email"])) is not None)


@bp.route("/editor/submissions/<int:sid>/assign", methods=["POST"])
@roles_required("editor", "admin")
def editor_assign(sid):
    s = sub_or_404(sid)
    f = request.form
    try:
        rid = f.get("reviewer_id", "")
        if s["state"] not in ("submitted", "revised", "under_review"):
            raise Flow("Reviewers can only be assigned to a submitted or revised manuscript under review.")
        if not rid.isdigit() or not q1("SELECT 1 FROM user_roles WHERE user_id = ? AND role = 'reviewer'", (rid,)):
            raise Flow("Choose a valid reviewer.")
        rid = int(rid)
        if conflicted(s, rid):
            audit("review.assign", "submission", sid, result="denied", summary="author/reviewer conflict")
            raise Flow("Conflict of interest: that reviewer is an author or the submitter.")
        try:
            due = local_input_to_utc(f.get("due_at", ""))
        except ValueError:
            raise Flow("Enter a valid review deadline.")
        if not (now_iso() < due < iso(utcnow() + timedelta(days=366))):
            raise Flow("Review deadline must be in the future and within a year.")
        if q1("SELECT 1 FROM review_assignments WHERE version_id = ? AND reviewer_id = ?", (s["current_version_id"], rid)):
            raise Flow("That reviewer is already assigned to this version.")
        aid = ex("INSERT INTO review_assignments (submission_id, version_id, reviewer_id, assigned_by, due_at, state, created_at) VALUES (?,?,?,?,?, 'invited', ?)",
                 (sid, s["current_version_id"], rid, g.user["id"], due, now_iso())).lastrowid
        ex("UPDATE submissions SET state = 'under_review', updated_at = ? WHERE id = ? AND state IN ('submitted','revised')", (now_iso(), sid))
        audit("review.assign", "assignment", aid)
        notify(rid, "review_request", "Review invitation", f"You are invited to review “{s['title']}”. Open /reviews/{aid} to accept or decline. Due {due}.")
        flash("Reviewer assigned and notified.", "success")
    except Flow as e:
        get_db().rollback()
        flash(str(e), "error")
    return redirect(url_for("publishing.editor_submission", sid=sid))


@bp.route("/editor/submissions/<int:sid>/extend", methods=["POST"])
@roles_required("editor", "admin")
def editor_extend(sid):
    sub_or_404(sid)
    a = q1("SELECT * FROM review_assignments WHERE id = ? AND submission_id = ?", (request.form.get("assignment_id", 0), sid))
    try:
        if not a or a["state"] in ("completed", "declined"):
            raise Flow("That assignment cannot be extended.")
        due = local_input_to_utc(request.form.get("due_at", ""))
        if due <= now_iso():
            raise Flow("New deadline must be in the future.")
        ex("UPDATE review_assignments SET due_at = ? WHERE id = ?", (due, a["id"]))
        audit("review.extend", "assignment", a["id"], summary=due)
        notify(a["reviewer_id"], "review_request", "Review deadline extended", f"The deadline for assignment #{a['id']} is now {due}.")
        flash("Deadline extended.", "success")
    except (Flow, ValueError) as e:
        get_db().rollback()
        flash(str(e) if isinstance(e, Flow) else "Enter a valid deadline.", "error")
    return redirect(url_for("publishing.editor_submission", sid=sid))


@bp.route("/editor/submissions/<int:sid>/decision", methods=["POST"])
@roles_required("editor", "admin")
def editor_decision(sid):
    s = sub_or_404(sid)
    f = request.form
    try:
        dec, reason = f.get("decision", ""), f.get("reason", "").strip()
        if dec not in ("revision_requested", "accepted", "rejected"):
            raise Flow("Choose a decision.")
        if len(reason) < 10 or len(reason) > 2000:
            raise Flow("Give a reason of 10 to 2000 characters.")
        if s["state"] in ("submitted", "revised"):
            if f.get("bypass") != "on":
                raise Flow("No review has taken place. Tick the bypass box and explain why in the reason to decide without review.")
            reason = "[REVIEW BYPASS] " + reason
        elif s["state"] != "under_review":
            raise Flow("A decision cannot be recorded in the current state.")
        ex("INSERT INTO decisions (submission_id, version_id, editor_id, decision, reason, created_at) VALUES (?,?,?,?,?,?)",
           (sid, s["current_version_id"], g.user["id"], dec, reason, now_iso()))
        ex("UPDATE submissions SET state = ?, accepted_version_id = ?, updated_at = ? WHERE id = ?",
           (dec, s["current_version_id"] if dec == "accepted" else s["accepted_version_id"], now_iso(), sid))
        audit("decision." + dec, "submission", sid)
        label = {"revision_requested": "revisions requested", "accepted": "accepted", "rejected": "rejected"}[dec]
        notify(s["owner_id"], "decision", f"Decision: {label}", f"Decision on “{s['title']}”: {label}.\nReason: {reason}\nOpen /submissions/{sid} for reviewer feedback.")
        flash("Decision recorded and author notified.", "success")
    except Flow as e:
        get_db().rollback()
        flash(str(e), "error")
    return redirect(url_for("publishing.editor_submission", sid=sid))


def authors_text(sid):
    return ", ".join(r["name"] for r in q("SELECT name FROM submission_authors WHERE submission_id = ? ORDER BY sort_order", (sid,)))


@bp.route("/editor/submissions/<int:sid>/publish", methods=["POST"])
@roles_required("editor", "admin")
def editor_publish(sid):
    s = sub_or_404(sid)
    try:
        if s["state"] != "accepted" or not s["accepted_version_id"]:
            raise Flow("Only an accepted submission can be published.")
        if q1("SELECT 1 FROM articles WHERE submission_id = ?", (sid,)):
            raise Flow("An article already exists for this submission.")
        v = q1("SELECT * FROM manuscript_versions WHERE id = ?", (s["accepted_version_id"],))
        issue_id = event_id = None
        if s["journal_id"]:
            i = q1("SELECT * FROM issues WHERE id = ? AND journal_id = ?", (request.form.get("issue_id", 0), s["journal_id"]))
            if not i:
                raise Flow("Choose an issue of this journal.")
            issue_id = i["id"]
        else:
            event_id = s["event_id"]
        if not s["title"] or not s["abstract"] or not s["keywords"] or not authors_text(sid):
            raise Flow("Metadata incomplete: title, abstract, keywords and authors are required.")
        file_id = v["file_id"]
        if s["kind"] == "abstract" or not file_id:
            data = pdfs.generic_paper(s["title"], authors_text(sid), s["abstract"], s["keywords"], note="Approved abstract generated by the demo.")
            file_id = fsvc.save_bytes(data, f"abstract-{sid}.pdf", "approved", s["owner_id"])
        t = now_iso()
        aid = ex("""INSERT INTO articles (submission_id, issue_id, event_id, slug, title, abstract, keywords, approved_file_id, publication_date, state, created_at, updated_at)
                    VALUES (?,?,?,?,?,?,?,?,?, 'published', ?, ?)""",
                 (sid, issue_id, event_id, f"{slugify(s['title'])[:60]}-{sid}", s["title"], s["abstract"], s["keywords"], file_id, t[:10], t, t)).lastrowid
        ex("INSERT INTO doi_records (article_id, local_identifier, state, updated_at) VALUES (?,?, 'not_requested', ?)", (aid, f"DEMO-ARTICLE-{aid}", t))
        ex("UPDATE submissions SET state = 'published', updated_at = ? WHERE id = ?", (t, sid))
        audit("article.publish", "article", aid)
        notify(s["owner_id"], "publication", "Your article is published", f"“{s['title']}” has been prepared for publication. Public visibility follows the issue or proceedings status.")
        flash("Article prepared and published to its destination.", "success")
    except Flow as e:
        get_db().rollback()
        flash(str(e), "error")
    return redirect(url_for("publishing.editor_submission", sid=sid))


@bp.route("/editor/submissions/<int:sid>/doi", methods=["POST"])
@roles_required("editor", "admin")
def editor_doi(sid):
    sub_or_404(sid)
    art = q1("""SELECT a.*, (a.event_id IS NOT NULL OR i.state = 'published') AS public FROM articles a LEFT JOIN issues i ON i.id = a.issue_id WHERE a.submission_id = ?""", (sid,))
    if not art:
        abort(404)
    d = q1("SELECT * FROM doi_records WHERE article_id = ?", (art["id"],))
    act, svc = request.form.get("action", ""), q1("SELECT id FROM external_services WHERE service_key = 'doi_mock'")
    nxt = {("not_requested", "queue"): "queued", ("failed", "queue"): "queued", ("queued", "register"): "registered", ("queued", "fail"): "failed"}.get((d["state"], act))
    if not nxt:
        flash("That DOI step is not allowed from the current status.", "error")
    else:
        err = "Simulated registry error (demo)" if nxt == "failed" else None
        ex("UPDATE doi_records SET state = ?, error_text = ?, updated_at = ? WHERE id = ?", (nxt, err, now_iso(), d["id"]))
        ex("INSERT INTO integration_runs (service_id, entity_type, entity_id, state, summary, created_at) VALUES (?,?,?,?,?,?)",
           (svc["id"], "article", art["id"], {"queued": "queued", "registered": "completed", "failed": "failed"}[nxt], f"MOCK DOI {d['local_identifier']} -> {nxt}", now_iso()))
        audit("doi." + nxt, "article", art["id"], summary="MOCK only; nothing deposited")
        flash(f"MOCK DOI status is now {nxt}. Nothing was sent to any registry.", "success")
    return redirect(url_for("publishing.editor_submission", sid=sid))


@bp.route("/editor/issues")
@roles_required("editor", "admin")
def editor_issues():
    return render_template("editor/issues.html", rows=q("""SELECT i.*, j.title AS jtitle, (SELECT COUNT(*) FROM articles a WHERE a.issue_id = i.id AND a.state = 'published') AS n
                                                           FROM issues i JOIN journals j ON j.id = i.journal_id ORDER BY i.state, i.publication_year DESC"""))


@bp.route("/editor/issues/<int:iid>/publish", methods=["POST"])
@roles_required("editor", "admin")
def issue_publish(iid):
    i = q1("SELECT * FROM issues WHERE id = ?", (iid,))
    if not i:
        abort(404)
    n = q1("SELECT COUNT(*) AS n FROM articles WHERE issue_id = ? AND state = 'published'", (iid,))["n"]
    if i["state"] != "draft":
        flash("Issue is already published.", "error")
    elif n < 1:
        flash("Attach at least one article before publishing the issue.", "error")
    else:
        ex("UPDATE issues SET state = 'published', publication_date = ?, updated_at = ? WHERE id = ?", (now_iso()[:10], now_iso(), iid))
        audit("issue.publish", "issue", iid)
        flash("Issue published. Its articles are now public and searchable.", "success")
    return redirect(url_for("publishing.editor_issues"))
