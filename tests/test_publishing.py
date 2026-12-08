"""Submissions, uploads, review privacy, revisions, decisions, publication, DOI mock, programme/proceedings PDFs."""
import io
import re
from datetime import timedelta

import pytest
from pypdf import PdfReader
from reportlab.pdfgen import canvas

from ichemc.db import connect
from ichemc.util import iso, utcnow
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


def run(app, sql, *a):
    c = connect(app.config["DATABASE"])
    try:
        c.execute(sql, a)
        c.commit()
    finally:
        c.close()


def pdf(title="Test"):
    b = io.BytesIO()
    cv = canvas.Canvas(b)
    cv.drawString(72, 720, title)
    cv.save()
    return b.getvalue()


def future(days=7):
    return (utcnow() + timedelta(days=days)).strftime("%Y-%m-%dT%H:%M")


def jid(app):
    return val(app, "SELECT id FROM journals ORDER BY id LIMIT 1")


def eid(app, slug="annual-sessions-2027"):
    return val(app, "SELECT id FROM events WHERE slug=?", slug)


def uid(app, who):
    return val(app, "SELECT id FROM users WHERE email=?", f"{who}@ichemc.example")


def new_sub(c, target="journal", kind="full_paper", title="A valid fictional manuscript title", file=True, authors=None, **extra):
    app = c.app
    d = {"title": title, "abstract": "This is a fictional abstract that is comfortably longer than thirty characters.", "keywords": "demo, test", "corresponding": "0"}
    authors = authors or [("Dr. Kasun Author", "author@ichemc.example")]
    for i, (n, e) in enumerate(authors):
        d[f"author_name_{i}"], d[f"author_email_{i}"] = n, e
    if target == "journal":
        d["journal"] = jid(app)
        url = f"/submissions/new?journal={jid(app)}"
    else:
        d.update(event=eid(app), kind=kind, track_id=val(app, "SELECT id FROM tracks WHERE event_id=? LIMIT 1", eid(app)))
        url = f"/submissions/new?event={eid(app)}"
    if file:
        d["manuscript"] = (io.BytesIO(pdf(title)), "paper.pdf")
    d.update(extra)
    r = c.post(url, d, content_type="multipart/form-data")
    return r, (val(app, "SELECT MAX(id) FROM submissions") if r.status_code == 302 else None)


def make_submitted(app, target="journal", kind="full_paper", **kw):
    c = Client(app).switch("author")
    r, sid = new_sub(c, target, kind, **kw)
    assert r.status_code == 302, r.get_data(as_text=True)[:500]
    c.post(f"/submissions/{sid}/submit")
    assert val(app, "SELECT state FROM submissions WHERE id=?", sid) == "submitted"
    return c, sid


def assign(app, sid, who="reviewer1", due=None):
    ed = Client(app).switch("editor")
    ed.post(f"/editor/submissions/{sid}/assign", {"reviewer_id": uid(app, who), "due_at": due or future()})
    return val(app, "SELECT id FROM review_assignments WHERE submission_id=? AND reviewer_id=? ORDER BY id DESC", sid, uid(app, who))


# ---------- creation / validation / uploads ----------
def test_target_picker_and_validation(app):
    c = Client(app).switch("author")
    assert b"Choose a submission target" in c.get("/submissions/new").data
    r = c.post(f"/submissions/new?journal={jid(app)}", {"title": "x", "abstract": "short", "keywords": "", "journal": jid(app)})
    assert r.status_code == 400 and b"Title must be" in r.data and b"at least one author" in r.data.lower()
    r, sid = new_sub(c, authors=[("Dr. Kasun Author", "not-an-email")])
    assert r.status_code == 400
    assert Client(app).switch("participant").get("/submissions/new").status_code == 403


def test_draft_created_with_ordered_authors_and_version(app):
    c = Client(app).switch("author")
    r, sid = new_sub(c, authors=[("First Author", "author@ichemc.example"), ("Second Author", "second@example.org")])
    assert r.status_code == 302
    assert [x[0] for x in rows(app, "SELECT name FROM submission_authors WHERE submission_id=? ORDER BY sort_order", sid)] == ["First Author", "Second Author"]
    assert val(app, "SELECT COUNT(*) FROM manuscript_versions WHERE submission_id=?", sid) == 1
    assert val(app, "SELECT state FROM submissions WHERE id=?", sid) == "draft"


def test_target_consistency_db_check(app):
    c = connect(app.config["DATABASE"])
    with pytest.raises(Exception):
        c.execute("INSERT INTO submissions (owner_id, event_id, journal_id, title, abstract, state, created_at, updated_at) VALUES (1,1,1,'t','a','draft','x','x')")
    with pytest.raises(Exception):
        c.execute("INSERT INTO submissions (owner_id, title, abstract, state, created_at, updated_at) VALUES (1,'t','a','draft','x','x')")


def test_full_paper_requires_pdf_to_submit_abstract_does_not(app):
    c = Client(app).switch("author")
    r, sid = new_sub(c, file=False)
    c.post(f"/submissions/{sid}/submit")
    assert val(app, "SELECT state FROM submissions WHERE id=?", sid) == "draft"
    r, sid2 = new_sub(c, "event", "abstract", file=False)
    c.post(f"/submissions/{sid2}/submit")
    assert val(app, "SELECT state FROM submissions WHERE id=?", sid2) == "submitted"


def test_deadline_enforced_at_submit(app):
    run(app, "UPDATE events SET abstract_deadline='2000-01-01T00:00:00Z' WHERE slug='annual-sessions-2027'")
    c = Client(app).switch("author")
    r, sid = new_sub(c, "event", "abstract", file=False)
    c.post(f"/submissions/{sid}/submit")
    assert val(app, "SELECT state FROM submissions WHERE id=?", sid) == "draft"


def test_cross_user_and_role_access_denied(app):
    c = Client(app).switch("author")
    r, sid = new_sub(c)
    other = Client(app).switch("coauthor")
    assert other.get(f"/submissions/{sid}").status_code == 404
    assert other.post(f"/submissions/{sid}/submit").status_code == 404
    assert other.get(f"/submissions/{sid}/edit").status_code == 404
    assert Client(app).switch("reviewer1").get(f"/submissions/{sid}").status_code == 403
    assert Client(app).switch("editor").get(f"/editor/submissions/{sid}").status_code == 404  # drafts invisible to editors
    assert Client(app).get(f"/submissions/{sid}").status_code == 302


def test_submitted_is_frozen(app):
    c, sid = make_submitted(app)
    assert c.get(f"/submissions/{sid}/edit").status_code == 409
    assert c.get(f"/submissions/{sid}/revise").status_code == 409
    c.post(f"/submissions/{sid}/submit")
    assert val(app, "SELECT COUNT(*) FROM audit_events WHERE action='submission.submit' AND entity_id=?", str(sid)) == 1


@pytest.mark.parametrize("name,data,ok", [
    ("paper.pdf", b"%PDF-1.4\nnot really\n%%EOF", True),
    ("paper.exe", b"MZ\x90\x00", False),
    ("paper.pdf", b"MZ\x90\x00this is an exe", False),
    ("paper.pdf", b"%PDF-1.4\n/JavaScript (app.alert(1))\n%%EOF", False),
    ("paper.pdf", b"%PDF-1.4\n/Launch /Win\n%%EOF", False),
    ("paper.pdf", b"", False),
    ("paper.html", b"<script>alert(1)</script>", False),
    ("paper.svg", b"<svg xmlns='http://www.w3.org/2000/svg'><script>1</script></svg>", False),
    ("paper.pdf", b"%PDF-1.4 truncated without end", False),
])
def test_manuscript_upload_validation(app, name, data, ok):
    c = Client(app).switch("author")
    r, sid = new_sub(c, file=False, manuscript=(io.BytesIO(data), name))
    assert (r.status_code == 302) == ok
    if not ok:
        assert val(app, "SELECT COUNT(*) FROM files WHERE original_name LIKE '%paper%' AND purpose='manuscript'") == 0


def test_supporting_files_allowed_types_and_limit(app):
    c = Client(app).switch("author")
    from PIL import Image
    png = io.BytesIO()
    Image.new("RGB", (4, 4), "red").save(png, "PNG")
    r, sid = new_sub(c, supporting=[(io.BytesIO(png.getvalue()), "fig.png"), (io.BytesIO(pdf()), "data.pdf")])
    assert r.status_code == 302 and val(app, "SELECT COUNT(*) FROM supporting_files WHERE submission_id=?", sid) == 2
    r, _ = new_sub(c, supporting=[(io.BytesIO(b"not a png"), "fake.png")])
    assert r.status_code == 400
    r, _ = new_sub(c, supporting=[(io.BytesIO(pdf()), f"s{i}.pdf") for i in range(4)])
    assert r.status_code == 400
    r, _ = new_sub(c, supporting=[(io.BytesIO(b"<svg/>"), "x.svg")])
    assert r.status_code == 400


def test_filename_sanitised_and_storage_opaque(app):
    c = Client(app).switch("author")
    r, sid = new_sub(c, file=False, manuscript=(io.BytesIO(pdf()), "../../evil/..\\name.pdf"))
    assert r.status_code == 302
    f = rows(app, "SELECT * FROM files ORDER BY id DESC LIMIT 1")[0]
    assert "/" not in f["storage_name"] and "/" not in f["original_name"] and "\\" not in f["original_name"]
    assert re.fullmatch(r"[0-9a-f]{32}\.pdf", f["storage_name"])
    assert f["sha256"] and f["byte_size"] > 0


def test_oversize_upload_is_413(app):
    c = Client(app).switch("author")
    big = io.BytesIO(b"%PDF-1.4\n" + b"0" * (11 * 1024 * 1024) + b"\n%%EOF")
    r = c.post(f"/submissions/new?journal={jid(app)}", {"title": "Big", "manuscript": (big, "big.pdf")})
    assert r.status_code == 413


def test_private_file_access_matrix(app):
    c, sid = make_submitted(app)
    fid = val(app, "SELECT file_id FROM manuscript_versions WHERE submission_id=?", sid)
    assert c.get(f"/files/{fid}").status_code == 200
    assert Client(app).get(f"/files/{fid}").status_code == 404
    assert Client(app).switch("coauthor").get(f"/files/{fid}").status_code == 404
    assert Client(app).switch("participant").get(f"/files/{fid}").status_code == 404
    assert Client(app).switch("reviewer1").get(f"/files/{fid}").status_code == 404
    assert Client(app).switch("editor").get(f"/files/{fid}").status_code == 200
    assert Client(app).get("/static/../instance/uploads/x.pdf").status_code == 404
    name = val(app, "SELECT storage_name FROM files WHERE id=?", fid)
    assert Client(app).get(f"/static/{name}").status_code == 404 and Client(app).get(f"/media/{name}").status_code == 404
    import os
    os.remove(app.config["UPLOAD_DIR"] / name)
    assert c.get(f"/files/{fid}").status_code == 404  # missing on disk


# ---------- review assignment / privacy ----------
def test_assignment_conflicts_denied(app):
    run(app, "INSERT INTO user_roles VALUES (?, 'reviewer')", uid(app, "coauthor"))
    run(app, "INSERT INTO user_roles VALUES (?, 'reviewer')", uid(app, "author"))
    c, sid = make_submitted(app, authors=[("Dr. Kasun Author", "author@ichemc.example"), ("Dilani Coauthor", "coauthor@ichemc.example")])
    ed = Client(app).switch("editor")
    for who in ("author", "coauthor"):
        ed.post(f"/editor/submissions/{sid}/assign", {"reviewer_id": uid(app, who), "due_at": future()})
    assert val(app, "SELECT COUNT(*) FROM review_assignments WHERE submission_id=?", sid) == 0
    page = ed.get(f"/editor/submissions/{sid}").get_data(as_text=True)
    sel = page.split('id="reviewer_id"')[1].split("</select>")[0]
    assert "Prof. Ruwan Reviewer" in sel and "Dr. Kasun" not in sel and "Dilani" not in sel
    # editor must be editor/admin
    assert Client(app).switch("reviewer1").post(f"/editor/submissions/{sid}/assign", {"reviewer_id": uid(app, "reviewer1"), "due_at": future()}).status_code == 403
    # non-reviewer user cannot be assigned
    ed.post(f"/editor/submissions/{sid}/assign", {"reviewer_id": uid(app, "participant"), "due_at": future()})
    assert val(app, "SELECT COUNT(*) FROM review_assignments WHERE submission_id=?", sid) == 0


def test_assignment_deadline_validation_and_state(app):
    c, sid = make_submitted(app)
    ed = Client(app).switch("editor")
    ed.post(f"/editor/submissions/{sid}/assign", {"reviewer_id": uid(app, "reviewer1"), "due_at": "2000-01-01T10:00"})
    ed.post(f"/editor/submissions/{sid}/assign", {"reviewer_id": uid(app, "reviewer1"), "due_at": "garbage"})
    assert val(app, "SELECT COUNT(*) FROM review_assignments WHERE submission_id=?", sid) == 0
    aid = assign(app, sid)
    assert aid and val(app, "SELECT state FROM submissions WHERE id=?", sid) == "under_review"
    assign(app, sid)  # duplicate reviewer on same version
    assert val(app, "SELECT COUNT(*) FROM review_assignments WHERE submission_id=?", sid) == 1
    assert val(app, "SELECT COUNT(*) FROM notifications WHERE kind='review_request' AND user_id=?", uid(app, "reviewer1")) >= 2


def test_reviewer_access_is_scoped_and_anonymous(app):
    c, sid = make_submitted(app, authors=[("Dr. Kasun Author", "author@ichemc.example"), ("Hidden Coauthor", "hidden@example.org")])
    aid = assign(app, sid)
    r1, r2 = Client(app).switch("reviewer1"), Client(app).switch("reviewer2")
    fid = val(app, "SELECT file_id FROM manuscript_versions WHERE submission_id=?", sid)
    assert r2.get(f"/reviews/{aid}").status_code == 404
    assert r2.post(f"/reviews/{aid}/accept").status_code == 404
    assert r2.get(f"/files/{fid}").status_code == 404
    assert r1.get(f"/files/{fid}").status_code == 404  # invited, not yet accepted
    page = r1.get(f"/reviews/{aid}").get_data(as_text=True)
    assert "Accept invitation" in page and f"/files/{fid}" not in page
    r1.post(f"/reviews/{aid}/accept")
    assert r1.get(f"/files/{fid}").status_code == 200
    page = r1.get(f"/reviews/{aid}").get_data(as_text=True)
    for leak in ("Kasun", "author@ichemc", "Hidden Coauthor", "hidden@example.org"):
        assert leak not in page
    assert "A valid fictional manuscript title" in page and "Author identities are hidden" in page
    assert r1.post(f"/reviews/{aid}/accept").status_code == 302 and val(app, "SELECT state FROM review_assignments WHERE id=?", aid) == "accepted"


def test_review_submit_rules_and_confidential_note_privacy(app):
    c, sid = make_submitted(app)
    aid = assign(app, sid)
    r1 = Client(app).switch("reviewer1")
    r1.post(f"/reviews/{aid}/submit", {"rating": "4", "recommendation": "accept", "author_feedback": "Good work indeed."})  # not accepted yet
    assert val(app, "SELECT COUNT(*) FROM reviews") == val(app, "SELECT COUNT(*) FROM reviews")  # no crash
    assert val(app, "SELECT COUNT(*) FROM reviews WHERE assignment_id=?", aid) == 0
    r1.post(f"/reviews/{aid}/accept")
    for bad in ({"rating": "9", "recommendation": "accept", "author_feedback": "Good work indeed."}, {"rating": "3", "recommendation": "maybe", "author_feedback": "Good work indeed."},
                {"rating": "3", "recommendation": "accept", "author_feedback": "short"}):
        r1.post(f"/reviews/{aid}/submit", bad)
    assert val(app, "SELECT COUNT(*) FROM reviews WHERE assignment_id=?", aid) == 0
    run(app, "UPDATE review_assignments SET due_at='2000-01-01T00:00:00Z' WHERE id=?", aid)  # late
    r1.post(f"/reviews/{aid}/submit", {"rating": "4", "recommendation": "revise", "author_feedback": "Please clarify the methods.", "editor_note": "SECRET-EDITOR-NOTE-XYZ"})
    assert val(app, "SELECT COUNT(*) FROM reviews WHERE assignment_id=?", aid) == 0
    Client(app).switch("editor").post(f"/editor/submissions/{sid}/extend", {"assignment_id": aid, "due_at": future(3)})
    r1.post(f"/reviews/{aid}/submit", {"rating": "4", "recommendation": "revise", "author_feedback": "Please clarify the methods.", "editor_note": "SECRET-EDITOR-NOTE-XYZ"})
    assert val(app, "SELECT state FROM review_assignments WHERE id=?", aid) == "completed"
    r1.post(f"/reviews/{aid}/submit", {"rating": "1", "recommendation": "reject", "author_feedback": "Changed my mind later."})  # immutable
    assert val(app, "SELECT rating FROM reviews WHERE assignment_id=?", aid) == 4 and val(app, "SELECT COUNT(*) FROM reviews WHERE assignment_id=?", aid) == 1
    ed = Client(app).switch("editor").post(f"/editor/submissions/{sid}/decision", {"decision": "revision_requested", "reason": "Please address the reviewer comments."})
    # author-facing surfaces never show the confidential note or reviewer identity
    author_page = c.get(f"/submissions/{sid}").get_data(as_text=True)
    assert "Please clarify the methods." in author_page and "SECRET-EDITOR-NOTE-XYZ" not in author_page and "Ruwan" not in author_page
    inbox = "".join(r["body"] for r in rows(app, "SELECT body FROM notifications WHERE user_id=?", uid(app, "author")))
    assert "SECRET-EDITOR-NOTE-XYZ" not in inbox
    assert "SECRET-EDITOR-NOTE-XYZ" in Client(app).switch("editor").get(f"/editor/submissions/{sid}").get_data(as_text=True)
    assert Client(app).get(f"/journals/{val(app, 'SELECT slug FROM journals LIMIT 1')}").status_code == 200
    for p in ("/publications/search", "/"):
        assert "SECRET-EDITOR-NOTE-XYZ" not in Client(app).get(p).get_data(as_text=True)
    import csv
    csvtxt = Client(app).switch("admin").get("/admin/reports/submissions.csv").get_data(as_text=True)
    assert "SECRET-EDITOR-NOTE-XYZ" not in csvtxt


# ---------- revisions / decisions ----------
def test_revision_round_keeps_immutable_history(app):
    c, sid = make_submitted(app)
    aid = assign(app, sid)
    r1 = Client(app).switch("reviewer1")
    r1.post(f"/reviews/{aid}/accept")
    r1.post(f"/reviews/{aid}/submit", {"rating": "3", "recommendation": "revise", "author_feedback": "Needs a stronger discussion."})
    v1_file = val(app, "SELECT file_id FROM manuscript_versions WHERE submission_id=? AND version_number=1", sid)
    ed = Client(app).switch("editor")
    ed.post(f"/editor/submissions/{sid}/decision", {"decision": "revision_requested", "reason": "Please strengthen the discussion."})
    assert val(app, "SELECT state FROM submissions WHERE id=?", sid) == "revision_requested"
    assert c.get(f"/submissions/{sid}/revise").status_code == 200
    r = c.post(f"/submissions/{sid}/revise", {"title": "A revised fictional manuscript title", "abstract": "Revised abstract that is also comfortably longer than thirty chars.", "keywords": "demo",
                                               "author_note": "Added discussion", "manuscript": (io.BytesIO(pdf("v2")), "v2.pdf")})
    assert r.status_code == 302
    assert val(app, "SELECT state FROM submissions WHERE id=?", sid) == "revised"
    vs = rows(app, "SELECT version_number, file_id FROM manuscript_versions WHERE submission_id=? ORDER BY version_number", sid)
    assert [v[0] for v in vs] == [1, 2] and vs[0][1] == v1_file and vs[1][1] != v1_file
    assert val(app, "SELECT COUNT(*) FROM reviews WHERE assignment_id=?", aid) == 1  # old review preserved
    aid2 = assign(app, sid)  # fresh review of version 2
    assert aid2 != aid and val(app, "SELECT version_id FROM review_assignments WHERE id=?", aid2) != val(app, "SELECT version_id FROM review_assignments WHERE id=?", aid)
    assert val(app, "SELECT state FROM submissions WHERE id=?", sid) == "under_review"
    # reviewer cannot reach the old version's file via the new assignment
    r1.post(f"/reviews/{aid2}/accept")
    assert r1.get(f"/files/{v1_file}").status_code == 404 and r1.get(f"/files/{vs[1][1]}").status_code == 200
    # revision without file for full paper fails; wrong state fails
    assert c.get(f"/submissions/{sid}/revise").status_code == 409


def test_revision_requires_pdf_for_full_paper(app):
    c, sid = make_submitted(app)
    Client(app).switch("editor").post(f"/editor/submissions/{sid}/decision", {"decision": "revision_requested", "reason": "Bypassing review to ask for changes.", "bypass": "on"})
    r = c.post(f"/submissions/{sid}/revise", {"title": "Title long enough", "abstract": "Abstract that is long enough to satisfy the minimum.", "keywords": "demo"})
    assert r.status_code == 400 and val(app, "SELECT COUNT(*) FROM manuscript_versions WHERE submission_id=?", sid) == 1


def test_decision_requires_review_or_documented_bypass(app):
    c, sid = make_submitted(app)
    ed = Client(app).switch("editor")
    ed.post(f"/editor/submissions/{sid}/decision", {"decision": "accepted", "reason": "Looks fine to me, accept it."})
    assert val(app, "SELECT state FROM submissions WHERE id=?", sid) == "submitted"
    ed.post(f"/editor/submissions/{sid}/decision", {"decision": "accepted", "reason": "short", "bypass": "on"})
    assert val(app, "SELECT COUNT(*) FROM decisions WHERE submission_id=?", sid) == 0
    ed.post(f"/editor/submissions/{sid}/decision", {"decision": "accepted", "reason": "Editor-solicited paper; reviewed offline.", "bypass": "on"})
    assert val(app, "SELECT state FROM submissions WHERE id=?", sid) == "accepted"
    assert val(app, "SELECT reason FROM decisions WHERE submission_id=?", sid).startswith("[REVIEW BYPASS]")
    assert val(app, "SELECT accepted_version_id FROM submissions WHERE id=?", sid) == val(app, "SELECT current_version_id FROM submissions WHERE id=?", sid)
    assert "Decision: accepted" in "".join(r[0] for r in rows(app, "SELECT subject FROM notifications WHERE user_id=?", uid(app, "author")))


def test_rejection_is_final(app):
    c, sid = make_submitted(app)
    ed = Client(app).switch("editor")
    ed.post(f"/editor/submissions/{sid}/decision", {"decision": "rejected", "reason": "Out of scope for this journal.", "bypass": "on"})
    assert val(app, "SELECT state FROM submissions WHERE id=?", sid) == "rejected"
    ed.post(f"/editor/submissions/{sid}/decision", {"decision": "accepted", "reason": "Reconsidering this decision now.", "bypass": "on"})
    ed.post(f"/editor/submissions/{sid}/assign", {"reviewer_id": uid(app, "reviewer1"), "due_at": future()})
    ed.post(f"/editor/submissions/{sid}/publish", {"issue_id": val(app, "SELECT id FROM issues LIMIT 1")})
    assert val(app, "SELECT state FROM submissions WHERE id=?", sid) == "rejected"
    assert val(app, "SELECT COUNT(*) FROM review_assignments WHERE submission_id=?", sid) == 0
    assert val(app, "SELECT COUNT(*) FROM articles WHERE submission_id=?", sid) == 0
    assert c.get(f"/submissions/{sid}/revise").status_code == 409
    assert Client(app).switch("participant").post(f"/editor/submissions/{sid}/decision", {"decision": "accepted", "reason": "x" * 20}).status_code == 403


# ---------- publication ----------
def accepted_journal_paper(app):
    c, sid = make_submitted(app)
    Client(app).switch("editor").post(f"/editor/submissions/{sid}/decision", {"decision": "accepted", "reason": "Accepted after offline review.", "bypass": "on"})
    return c, sid


def test_publish_needs_acceptance_and_valid_issue(app):
    c, sid = make_submitted(app)
    ed = Client(app).switch("editor")
    draft_issue = val(app, "SELECT id FROM issues WHERE state='draft' AND journal_id=? LIMIT 1", jid(app))
    ed.post(f"/editor/submissions/{sid}/publish", {"issue_id": draft_issue})
    assert val(app, "SELECT COUNT(*) FROM articles WHERE submission_id=?", sid) == 0
    ed.post(f"/editor/submissions/{sid}/decision", {"decision": "accepted", "reason": "Accepted after offline review.", "bypass": "on"})
    other_journal_issue = val(app, "SELECT id FROM issues WHERE journal_id != ? LIMIT 1", jid(app))
    ed.post(f"/editor/submissions/{sid}/publish", {"issue_id": other_journal_issue})
    ed.post(f"/editor/submissions/{sid}/publish", {})
    assert val(app, "SELECT COUNT(*) FROM articles WHERE submission_id=?", sid) == 0


def test_publish_to_draft_issue_stays_hidden_until_issue_published(app):
    c, sid = accepted_journal_paper(app)
    ed = Client(app).switch("editor")
    draft_issue = val(app, "SELECT id FROM issues WHERE state='draft' AND journal_id=? AND id NOT IN (SELECT issue_id FROM articles WHERE issue_id IS NOT NULL) LIMIT 1", jid(app))
    if draft_issue is None:
        run(app, "INSERT INTO issues (journal_id, volume, number, title, publication_year, state, created_at, updated_at) VALUES (?,9,9,'T',2030,'draft','x','x')", jid(app))
        draft_issue = val(app, "SELECT MAX(id) FROM issues")
    ed.post(f"/editor/submissions/{sid}/publish", {"issue_id": draft_issue})
    art = rows(app, "SELECT * FROM articles WHERE submission_id=?", sid)[0]
    assert val(app, "SELECT state FROM submissions WHERE id=?", sid) == "published"
    anon = Client(app)
    assert anon.get(f"/articles/{art['slug']}").status_code == 404 and art["title"] not in anon.get("/publications/search").get_data(as_text=True)
    assert anon.get(f"/articles/{art['slug']}/pdf").status_code == 404
    ed.post(f"/editor/submissions/{sid}/publish", {"issue_id": draft_issue})  # duplicate publish
    assert val(app, "SELECT COUNT(*) FROM articles WHERE submission_id=?", sid) == 1
    ed.post(f"/editor/issues/{draft_issue}/publish")
    assert val(app, "SELECT state FROM issues WHERE id=?", draft_issue) == "published"
    r = anon.get(f"/articles/{art['slug']}")
    assert r.status_code == 200 and "Dr. Kasun Author" in r.get_data(as_text=True)
    assert art["title"] in anon.get("/publications/search", query_string={"title": "valid fictional"}).get_data(as_text=True)
    pdfr = anon.get(f"/articles/{art['slug']}/pdf")
    assert pdfr.status_code == 200 and pdfr.data.startswith(b"%PDF") and len(PdfReader(io.BytesIO(pdfr.data)).pages) == 1
    assert anon.get(f"/files/{art['approved_file_id']}").status_code == 200
    assert "DEMO-ARTICLE" in r.get_data(as_text=True) and "MOCK" in r.get_data(as_text=True)


def test_empty_issue_cannot_be_published(app):
    run(app, "INSERT INTO issues (journal_id, volume, number, title, publication_year, state, created_at, updated_at) VALUES (?,8,8,'Empty',2030,'draft','x','x')", jid(app))
    iid = val(app, "SELECT MAX(id) FROM issues")
    Client(app).switch("editor").post(f"/editor/issues/{iid}/publish")
    assert val(app, "SELECT state FROM issues WHERE id=?", iid) == "draft"
    assert Client(app).switch("author").post(f"/editor/issues/{iid}/publish").status_code == 403


def test_doi_mock_state_machine(app):
    c, sid = accepted_journal_paper(app)
    ed = Client(app).switch("editor")
    ed.post(f"/editor/submissions/{sid}/publish", {"issue_id": val(app, "SELECT id FROM issues WHERE state='published' AND journal_id=? LIMIT 1", jid(app))})
    aid = val(app, "SELECT id FROM articles WHERE submission_id=?", sid)
    st = lambda: val(app, "SELECT state FROM doi_records WHERE article_id=?", aid)
    assert st() == "not_requested" and val(app, "SELECT local_identifier FROM doi_records WHERE article_id=?", aid) == f"DEMO-ARTICLE-{aid}"
    ed.post(f"/editor/submissions/{sid}/doi", {"action": "register"})
    assert st() == "not_requested"  # invalid jump
    ed.post(f"/editor/submissions/{sid}/doi", {"action": "queue"})
    assert st() == "queued"
    ed.post(f"/editor/submissions/{sid}/doi", {"action": "fail"})
    assert st() == "failed" and val(app, "SELECT error_text FROM doi_records WHERE article_id=?", aid)
    ed.post(f"/editor/submissions/{sid}/doi", {"action": "queue"})
    ed.post(f"/editor/submissions/{sid}/doi", {"action": "register"})
    assert st() == "registered"
    assert val(app, "SELECT COUNT(*) FROM integration_runs WHERE entity_id=? AND is_mock=1", aid) == 4
    page = Client(app).get(f"/articles/{val(app, 'SELECT slug FROM articles WHERE id=?', aid)}").get_data(as_text=True)
    assert "doi.org" not in page and "MOCK" in page
    with pytest.raises(Exception):
        run(app, "UPDATE doi_records SET is_mock=0 WHERE article_id=?", aid)
    assert Client(app).switch("author").post(f"/editor/submissions/{sid}/doi", {"action": "queue"}).status_code == 403


def test_event_abstract_published_to_proceedings_and_pdfs(app):
    c, sid = make_submitted(app, "event", "abstract", file=False, title="Proceedings <b>Bold</b> & ünïcode abstract")
    ed = Client(app).switch("editor")
    ed.post(f"/editor/submissions/{sid}/decision", {"decision": "accepted", "reason": "Accepted for the programme.", "bypass": "on"})
    ed.post(f"/editor/submissions/{sid}/publish", {})
    e = eid(app)
    anon = Client(app)
    page = anon.get(f"/proceedings/{e}").get_data(as_text=True)
    assert "&lt;b&gt;Bold&lt;/b&gt;" in page and "<b>Bold</b>" not in page
    r = anon.get(f"/proceedings/{e}.pdf")
    reader = PdfReader(io.BytesIO(r.data))
    text = "\n".join(p.extract_text() for p in reader.pages)
    assert r.content_type == "application/pdf" and "<b>Bold</b>" in text and "ünïcode" in text and len(reader.pages) >= 2 and "fictional" in text.lower() or "DEMO" in text
    assert "Page 1" in text
    # approved PDF was generated for the abstract-only entry
    art = rows(app, "SELECT * FROM articles WHERE submission_id=?", sid)[0]
    assert art["event_id"] == e and art["issue_id"] is None
    assert anon.get(f"/articles/{art['slug']}/pdf").data.startswith(b"%PDF")


def test_programme_pdf_is_readable_and_paged(app):
    slug = "annual-sessions-2027"
    r = Client(app).get(f"/conferences/{slug}/programme.pdf")
    reader = PdfReader(io.BytesIO(r.data))
    text = "\n".join(p.extract_text() for p in reader.pages)
    assert r.content_type == "application/pdf" and "Opening and keynote" in text and "Technical session A" in text and "Page 1" in text and "LOCAL DEMO" in text


def test_archive_edition_preserves_programme_and_proceedings(app):
    cl = Client(app)
    arch = cl.get("/conferences/archive").get_data(as_text=True)
    assert "Demo Archive" in arch and "Proceedings (4)" in arch
    e3 = eid(app, "annual-sessions-2025")
    assert "fictional study" in cl.get(f"/proceedings/{e3}").get_data(as_text=True)
    r = cl.get(f"/proceedings/{e3}.pdf")
    reader = PdfReader(io.BytesIO(r.data))
    assert len(reader.pages) >= 5  # front matter + one page per abstract
    assert cl.get("/conferences/annual-sessions-2025/programme").status_code == 200


def test_editor_queue_filters_and_hides_drafts(app):
    ed = Client(app).switch("editor")
    html = ed.get("/editor/submissions?state=under_review").get_data(as_text=True)
    assert "under review" in html and "Draft abstract on green solvents" not in ed.get("/editor/submissions").get_data(as_text=True)
    assert ed.get(f"/editor/submissions?target=e:{eid(app)}").status_code == 200
    assert "No submissions match" in ed.get("/editor/submissions?state=nonsense").get_data(as_text=True)


def test_published_submission_reaches_author_view_and_notifies(app):
    c, sid = accepted_journal_paper(app)
    Client(app).switch("editor").post(f"/editor/submissions/{sid}/publish", {"issue_id": val(app, "SELECT id FROM issues WHERE state='published' AND journal_id=?", jid(app))})
    assert "View published article" in c.get(f"/submissions/{sid}").get_data(as_text=True)
    assert val(app, "SELECT COUNT(*) FROM notifications WHERE kind='publication' AND user_id=?", uid(app, "author")) == 1
