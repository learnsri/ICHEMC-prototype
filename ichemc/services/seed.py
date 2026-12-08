"""Deterministic fictional sample data. Seeds only when the DB is absent; reset_demo() restores it."""
import os
import secrets
import shutil
import uuid
from datetime import timedelta
from pathlib import Path

from PIL import Image, ImageDraw
from werkzeug.security import generate_password_hash

from ..db import connect, init_schema
from ..util import iso, slugify, utcnow
from . import pdfs
from .commerce import ticket_token, token_hash

ASSET_LIST = [  # (relative path, kind, alt)
    ("logos/Web-ichem-logo-wht.png", "logo", "IChemC logo (white)"), ("logos/ichemc-logo-M-n-01.png", "logo", "IChemC logo"),
    ("logos/ichemc-logo-set.png", "logo", "IChemC logo set"), ("logos/cropped-site-icon.png", "logo", "IChemC site icon"),
    ("logos/RSC-accredition-web.jpg", "logo", "Accreditation reference image"),
    ("banners/ichemc-header-building2.jpg", "banner", "IChemC building header"), ("banners/2027-Web-cover.jpg", "banner", "Annual sessions cover"),
    ("banners/heroimage-2.jpg", "banner", "Hero image"), ("banners/unnamed.jpg", "banner", "Banner"),
    ("conferences/theme-seminar-v2-01.jpg", "conference", "Theme seminar poster"), ("conferences/ichemc.jpg", "conference", "Conference poster"),
    ("conferences/GIC-2024-new.jpg", "conference", "GIC poster"), ("conferences/wcc-n.jpg", "conference", "WCC poster"),
    ("conferences/2023-3-01.jpg", "conference", "Conference poster"), ("conferences/IMG-20240212-WA0003.jpg", "conference", "Symposium poster"),
    ("conferences/DLT-advert-paper-2022-VChem.jpg", "conference", "Advert"), ("conferences/Titration-competition0001-1.webp", "conference", "Titration competition"),
    ("images/Centrifuge-new.jpg", "photo", "Instrument (neutral stand-in image, not a person)"), ("images/IMG_0849.jpg", "photo", "Instrument centre (stand-in image)"),
    ("images/IMG_0865.jpg", "photo", "Instrument centre (stand-in image)"), ("images/IMG_0890.jpg", "photo", "Instrument centre (stand-in image)"),
    ("images/IMG_0808.jpg", "photo", "Instrument centre (stand-in image)"), ("images/DSC_7613.jpg", "photo", "Institute photograph"),
    ("images/MDH_6670.jpg", "photo", "Institute photograph"), ("images/CHR_3645.jpg", "photo", "Institute photograph"),
    ("publications/vol-23-no-1.jpg", "cover", "Existing IChemC newsletter cover (reference)"), ("publications/vol-22-no-1.jpg", "cover", "Existing IChemC newsletter cover (reference)"),
    ("publications/vol-21-no-1.jpg", "cover", "Existing IChemC newsletter cover (reference)"), ("publications/vol-20-no-1.jpg", "cover", "Existing IChemC newsletter cover (reference)"),
]
TOPICS = ["adsorption kinetics on a model biochar", "green solvent selection for extraction", "titration error analysis in teaching laboratories", "spectrophotometric sensing of nitrate",
          "photocatalytic degradation of a model dye", "corrosion inhibition by plant extracts", "microwave-assisted synthesis of a model ligand", "chromatographic separation of a standard mixture",
          "sol-gel coatings for glassware", "kinetics of ester hydrolysis", "electrochemical detection of a model analyte", "water quality screening workflows",
          "polymer blends from agricultural residues", "pedagogy of limiting-reagent concepts", "calibration strategies for small laboratories", "thermal analysis of fictional composites",
          "ion exchange in model clays", "safety culture in teaching labs", "carbon capture sorbent screening", "fragrance compound stability (model)"]


def _put(conn, upl, data, name, purpose, owner):
    storage = f"{uuid.uuid4().hex}.pdf"
    (upl / storage).write_bytes(data)
    import hashlib
    return conn.execute("INSERT INTO files (storage_name, original_name, mime, byte_size, sha256, owner_id, purpose, created_at) VALUES (?,?,?,?,?,?,?,?)",
                        (storage, name, "application/pdf", len(data), hashlib.sha256(data).hexdigest(), owner, purpose, iso(utcnow()))).lastrowid


def _logo_png(path, text, colour):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        return
    im = Image.new("RGB", (320, 120), "white")
    d = ImageDraw.Draw(im)
    d.rectangle([0, 0, 319, 119], outline=colour, width=4)
    d.text((16, 48), text, fill=colour)
    im.save(path)


def seed_all(app):
    db_path = Path(app.config["DATABASE"])
    if db_path.exists():
        return
    upl = Path(app.config["UPLOAD_DIR"])
    upl.mkdir(parents=True, exist_ok=True)
    conn = connect(db_path)
    try:
        with app.app_context():
            init_schema(conn)
            _populate(conn, app, upl)
        conn.commit()
    except Exception:
        conn.close()
        db_path.unlink(missing_ok=True)
        raise
    conn.close()


def reset_demo(app):
    db_path, upl = Path(app.config["DATABASE"]), Path(app.config["UPLOAD_DIR"])
    db_path.unlink(missing_ok=True)
    for p in upl.iterdir():  # only private uploads; secret key, backups and Assets are untouched
        if p.is_file():
            p.unlink()
    seed_all(app)


def _populate(conn, app, upl):
    NOW = utcnow().replace(hour=4, minute=0, second=0)
    day = lambda n, h=0: iso(NOW + timedelta(days=n, hours=h))
    T = iso(utcnow())

    def ins(table, **c):
        return conn.execute(f"INSERT INTO {table} ({', '.join(c)}) VALUES ({', '.join('?' * len(c))})", list(c.values())).lastrowid

    def aud(actor, action, et, eid, summary="", result="ok", when=T):
        conn.execute("INSERT INTO audit_events (actor_id, action, entity_type, entity_id, result, summary, created_at) VALUES (?,?,?,?,?,?,?)", (actor, action, et, str(eid), result, summary, when))

    def note(uid, kind, subj, body, read=False, key=None, enquiry=None, when=T):
        conn.execute("INSERT INTO notifications (user_id, enquiry_id, kind, subject, body, read_at, created_at, dedupe_key) VALUES (?,?,?,?,?,?,?,?)",
                     (uid, enquiry, kind, subj, body, when if read else None, when, key))

    secret = app.config["SECRET_KEY"]
    # assets
    A = {}
    for rel, kind, alt in ASSET_LIST:
        A[rel] = ins("assets", relative_path=rel, kind=kind, alt_text=alt, source_url=None, licensing_status="unknown")
    for i, (nm, col) in enumerate([("Demo Labware Ltd", "#3d0000"), ("Fictional Analytics Co", "#082b57"), ("Sample Reagents PLC", "#218c50"), ("Mock Instruments", "#5c0000")]):
        rel = f"static/img/sponsors/sponsor{i + 1}.png"
        _logo_png(Path(__file__).resolve().parent.parent / "static" / "img" / "sponsors" / f"sponsor{i + 1}.png", nm, col)
        A[f"S{i + 1}"] = ins("assets", relative_path=rel, kind="logo", alt_text=f"{nm} (fictional sponsor logo)", licensing_status="own")
    # users
    pw = os.environ.get("ICHEMC_DEMO_PASSWORD")
    if not pw:  # no preset password: generate one and show it once on the console
        pw = secrets.token_urlsafe(12)
        print(f"ICHEMC_DEMO_PASSWORD not set; seeded accounts use the generated password: {pw}")
    ph = generate_password_hash(pw)
    personas = [("participant", "Nimali Participant", "Participant", ["participant"], 1), ("author", "Dr. Kasun Author", "Author (IChemC member)", ["participant", "author"], 1),
                ("coauthor", "Dilani Coauthor", "Second author / coauthor", ["participant", "author"], 1), ("reviewer1", "Prof. Ruwan Reviewer", "Reviewer 1", ["participant", "reviewer"], 1),
                ("reviewer2", "Dr. Sithara Reviewer", "Reviewer 2", ["participant", "reviewer"], 1), ("editor", "Editor Demo", "Editor", ["participant", "editor"], 1),
                ("admin", "Admin Demo", "Administrator", ["participant", "admin"], 1), ("inactive", "Inactive Demo", "Inactive account", ["participant"], 0)]
    U = {}
    for key, name, label, roles, active in personas:
        U[key] = ins("users", email=f"{key}@ichemc.example", display_name=name, affiliation="Demo University of Chemistry (fictional)", password_hash=ph, active=active,
                     is_seeded_persona=1, persona_label=label, created_at=T, updated_at=T)
        for r in roles:
            conn.execute("INSERT INTO user_roles VALUES (?,?)", (U[key], r))
    # memberships
    for num, key, cat, until, act in [("MEM-1001", "author", "Member", day(365)[:10], 1), ("MEM-1002", "coauthor", "Member", day(-60)[:10], 1), ("MEM-1004", "reviewer1", "Member", day(200)[:10], 1)]:
        ins("memberships", member_number=num, email=f"{key}@ichemc.example", category=cat, valid_until=until, active=act, created_at=T, updated_at=T)
    # people
    pimg = ["images/Centrifuge-new.jpg", "images/IMG_0849.jpg", "images/IMG_0865.jpg", "images/IMG_0890.jpg", "images/IMG_0808.jpg"]
    names = [("Dr. Amali Wijesekara", "Analytical chemistry"), ("Prof. Chaminda Demo", "Green chemistry"), ("Dr. Thilini Example", "Chemical education"), ("Prof. Nuwan Sample", "Materials chemistry"),
             ("Dr. Priyanka Fictional", "Process technology"), ("Prof. Harsha Mock", "Environmental chemistry"), ("Dr. Lakmal Placeholder", "Electrochemistry"), ("Prof. Sanduni Demo", "Polymer science"),
             ("Dr. Ishara Test", "Spectroscopy"), ("Prof. Malith Sample", "Catalysis"), ("Dr. Rashmi Example", "Computational chemistry"), ("Prof. Tharindu Mock", "Biochemistry")]
    P = []
    for i, (n, field) in enumerate(names):
        P.append(ins("people", name=n, affiliation="Demo University of Chemistry (fictional)", bio=f"Fictional profile for demonstration only. Research interest: {field}.",
                     image_asset_id=A[pimg[i % 5]], active=1, created_at=T, updated_at=T))
    # events
    def event(slug, title, theme, start, dur, reg_open, reg_close, abs_dl, paper_dl, banner):
        s = NOW + timedelta(days=start)
        return ins("events", slug=slug, title=title, summary="Fictional demonstration edition. Dates are relative to the seed time.", theme=theme, start_at=iso(s), end_at=iso(s + timedelta(days=dur, hours=8)),
                   venue="IChemC Auditorium, Colombo (demonstration venue)", address="Demo address, Colombo, Sri Lanka", contact_email="events@ichemc.example",
                   registration_open_at=day(reg_open), registration_close_at=day(reg_close), abstract_deadline=day(abs_dl), paper_deadline=day(paper_dl), archived=0, published=1,
                   banner_asset_id=A[banner], created_at=T, updated_at=T)
    E1 = event("annual-sessions-2027", "IChemC Annual Sessions 2027 (Demo Edition)", "Chemistry for a sustainable decade", 21, 2, -30, 18, 5, 9, "banners/2027-Web-cover.jpg")
    E2 = event("fct-2027", "Frontiers in Chemical Technology Symposium 2027 (Demo)", "Technology translation in chemistry", 75, 1, -2, 70, 40, 55, "conferences/theme-seminar-v2-01.jpg")
    E3 = event("annual-sessions-2025", "IChemC Annual Sessions 2025 (Demo Archive)", "Archive edition", -400, 2, -440, -410, -430, -420, "conferences/ichemc.jpg")
    TR = {}
    for eid, tracks in [(E1, ["Analytical Chemistry", "Green Chemistry", "Chemical Education"]), (E2, ["Materials", "Process Technology"]), (E3, ["Analytical Chemistry", "Environmental Chemistry"])]:
        for t in tracks:
            TR[(eid, t)] = ins("tracks", event_id=eid, name=t, description=f"Fictional track: {t}.")
    fees = {}
    for eid in (E1, E2, E3):
        fees[(eid, "student")] = ins("fee_categories", event_id=eid, label="Student", amount_minor=300000, currency="LKR", requires_membership=0, requires_student_confirmation=1, active=1)
        fees[(eid, "member")] = ins("fee_categories", event_id=eid, label="IChemC member", amount_minor=500000, currency="LKR", requires_membership=1, requires_student_confirmation=0, active=1)
        fees[(eid, "non")] = ins("fee_categories", event_id=eid, label="Non-member", amount_minor=800000, currency="LKR", requires_membership=0, requires_student_confirmation=0, active=1)
        fees[(eid, "intl")] = ins("fee_categories", event_id=eid, label="International delegate", amount_minor=2000000, currency="LKR", requires_membership=0, requires_student_confirmation=0, active=1)
    for eid, idxs in [(E1, [0, 1, 2, 3]), (E2, [3, 4, 5, 6]), (E3, [7, 8, 9, 10])]:
        for k, pi in enumerate(idxs):
            ins("event_people", event_id=eid, person_id=P[pi], kind="speaker", committee_name="", sort_order=k)
        for k, pi in enumerate([4, 5, 11]):
            ins("event_people", event_id=eid, person_id=P[pi], kind="organiser", committee_name="", sort_order=k)
        for k, pi in enumerate([6, 7, 8, 9, 10]):
            ins("event_people", event_id=eid, person_id=P[pi], kind="committee", committee_name="Technical committee", sort_order=k)
    SES = {}
    for eid, st in [(E1, 21), (E2, 75), (E3, -400)]:
        for k, (title, loc, h0, h1) in enumerate([("Opening and keynote", "Main hall", 3, 5), ("Technical session A", "Room 1", 5.5, 7.5), ("Technical session B", "Room 2", 8, 10)]):
            base = NOW + timedelta(days=st)
            sid = ins("sessions", event_id=eid, title=title, location=loc, start_at=iso(base + timedelta(hours=h0 - 3)), end_at=iso(base + timedelta(hours=h1 - 3)))
            SES[(eid, k)] = sid
            for m in range(2):
                s0 = base + timedelta(hours=h0 - 3 + m)
                ins("presentation_slots", session_id=sid, person_id=P[(k + m) % 4 if eid == E1 else 4 + (k + m) % 4], title=f"{title} talk {m + 1} (fictional)", start_at=iso(s0), end_at=iso(s0 + timedelta(minutes=50)))
    # sponsors
    for i, (nm, d) in enumerate([("Demo Labware Ltd", "Fictional supplier of teaching-laboratory glassware."), ("Fictional Analytics Co", "Fictional analytical instruments company."),
                                 ("Sample Reagents PLC", "Fictional reagent distributor."), ("Mock Instruments", "Fictional instrument maker.")]):
        sp = ins("sponsors", name=nm, description=d + " Not a real organisation.", url="https://example.com/", logo_asset_id=A[f"S{i + 1}"], active=1)
        for eid, tier in [(E1, ["Gold", "Silver", "Silver", "Supporter"][i]), (E2, "Supporter" if i < 2 else None), (E3, "Supporter" if i % 2 == 0 else None)]:
            if tier:
                ins("event_sponsors", event_id=eid, sponsor_id=sp, tier=tier, sort_order=i)
    # journals / issues / board
    pol = "Fictional policy text for demonstration. Not an actual IChemC policy."
    J = [ins("journals", slug=s, title=t, description=d + " Demonstration journal with fictional content.", editorial_policy=pol, ethics_policy=pol, review_policy="Single-anonymous peer review (demo): reviewers do not see author identity in this application. " + pol,
             licensing_policy="Demo content, fictional. " + pol, publication_fee_text="No publication fee (demo).", cover_asset_id=A["publications/vol-23-no-1.jpg"], published=1, created_at=T, updated_at=T)
         for s, t, d in [("demo-journal-chemical-sciences", "Demo Journal of Chemical Sciences", "Research articles in chemical sciences."),
                         ("demo-applied-chemistry-letters", "Demo Applied Chemistry Letters", "Short communications in applied chemistry."),
                         ("demo-chemistry-education-review", "Demo Chemistry Education Review", "Scholarship of chemistry teaching.")]]
    yr = NOW.year
    covers = ["publications/vol-23-no-1.jpg", "publications/vol-22-no-1.jpg", "publications/vol-21-no-1.jpg", "publications/vol-20-no-1.jpg"]
    I = {}
    for key, j, vol, num, y, state, cv in [("cur", J[0], 2, 1, yr, "published", 0), ("arch", J[0], 1, 2, yr - 1, "published", 1), ("draft1", J[0], 2, 2, yr, "draft", 2), ("j2", J[1], 1, 1, yr, "published", 3), ("j3", J[2], 1, 1, yr, "draft", 0)]:
        I[key] = ins("issues", journal_id=j, volume=vol, number=num, title=f"Volume {vol} Issue {num}", publication_year=y, publication_date=day(-30 * (vol + num))[:10] if state == "published" else None,
                     state=state, cover_asset_id=A[covers[cv]], created_at=T, updated_at=T)
    for j in J:
        for k, (pi, pos) in enumerate([(0, "Editor-in-chief"), (1, "Associate editor"), (2, "Editorial board member")]):
            ins("journal_board", journal_id=j, person_id=P[pi + (j % 3)], position=pos, sort_order=k)
    # services
    S = {}
    for key, label, url, mode in [("submission_portal", "Official IChemC website (external link)", "https://ichemc.ac.lk/", "link"), ("repository_link", "Official IChemC repository information (external link)", "https://ichemc.ac.lk/", "link"),
                                  ("payment_gateway", "Payment gateway (MOCK)", "", "mock"), ("email_outbox", "Email delivery (MOCK outbox)", "", "mock"), ("doi_mock", "DOI registration (MOCK)", "", "mock"),
                                  ("sso_federation", "Federated login / SSO (MOCK)", "", "mock"), ("repository_sync", "Repository synchronisation (MOCK)", "", "mock")]:
        S[key] = ins("external_services", service_key=key, label=label, url=url, mode=mode, enabled=1)
    # content
    for slug, title, body, kind in [("about", "About the Institute (demo summary)", "This demonstration site reconstructs the look of the Institute of Chemistry Ceylon website for a local presentation.\n\nAll people, papers, payments and results are fictional. Branding and images come from the project Assets folder; their licensing status is unknown, so do not publish this demo.", "page"),
                                    ("privacy", "Privacy and demo notice", "This local demo stores fictional data in a local database. Nothing is sent to any external service. Emails, payments, DOIs, SSO and repository sync are simulated.", "info"),
                                    ("ethics", "Publication ethics (demo text)", pol, "policy")]:
        ins("pages", slug=slug, title=title, plain_body=body, kind=kind, published=1, updated_at=T)
    imgs = ["banners/ichemc-header-building2.jpg", "conferences/theme-seminar-v2-01.jpg", "images/DSC_7613.jpg", "conferences/wcc-n.jpg", "images/MDH_6670.jpg"]
    for k, t in enumerate(["Registration open for the 2027 Annual Sessions (demo)", "Call for abstracts: deadlines this week (demo)", "New demo issue published", "Symposium programme draft available (demo)", "Welcome to the IChemC local demo"]):
        ins("announcements", title=t, plain_body="Fictional announcement for demonstration purposes.\n\nFollow the links on the conference pages for fees, programme and deadlines.", published=1, published_at=day(-k * 6), image_asset_id=A[imgs[k]])
    for k, v in [("tagline", "Institute of Chemistry Ceylon - local demonstration"), ("address", "Demo address, Colombo, Sri Lanka"), ("phone", "+94 00 000 0000 (fictional)"), ("email", "info@ichemc.example")]:
        conn.execute("INSERT INTO settings VALUES (?,?)", (k, v))
    # guidelines (with real PDFs)
    gpdf = pdfs.generic_paper("Submission template (demo)", "IChemC demo", "Template placeholder for authors. Fictional demonstration document describing the expected manuscript layout.", "template, demo")
    ins("guidelines", event_id=E1, title="Annual Sessions submission guidelines", version="1.2", plain_body="Abstracts are due before the abstract deadline; full papers (PDF) before the paper deadline.\n\nAll submissions are peer reviewed. Remove author names from the PDF; the system hides authors from reviewers but cannot scrub uploaded files.\n\nEthics, licensing and review policies are described on the journal pages (demo text).",
        file_id=_put(conn, upl, gpdf, "template-annual-sessions.pdf", "guideline", U["admin"]), published=1, created_at=T)
    ins("guidelines", journal_id=J[0], title="Journal author instructions", version="1.0", plain_body="Submit a full paper as PDF. Reviewers see title and abstract only. Revisions create a new immutable version.", file_id=_put(conn, upl, gpdf, "template-journal.pdf", "guideline", U["admin"]), published=1, created_at=T)
    ins("guidelines", title="General ethics and licensing policy", version="1.0", plain_body=pol, published=1, created_at=T)
    # submissions
    cnt = {"n": 0}

    def submission(owner, target, kind, state, authors, title=None, topic=None, track=None, pubdate_off=-20):
        cnt["n"] += 1
        n = cnt["n"]
        topic = topic or TOPICS[n % len(TOPICS)]
        title = title or f"A fictional study of {topic}"
        abstract = f"This fictional demonstration abstract examines {topic}. No real data exist; the text stands in for research content so that workflows, search and downloads can be demonstrated."
        kw = f"demo, {topic.split()[0]}, fictional"
        ev, jr = (target[1], None) if target[0] == "e" else (None, target[1])
        sid = ins("submissions", owner_id=U[owner], event_id=ev, journal_id=jr, track_id=track, kind=kind, title=title, abstract=abstract, keywords=kw, state=state,
                  submitted_at=None if state == "draft" else day(-40 + n), created_at=day(-45 + n), updated_at=day(-30 + n))
        for i, (nm, em, aff) in enumerate(authors):
            ins("submission_authors", submission_id=sid, user_id=U.get(em.split("@")[0]) if em.endswith("@ichemc.example") else None, name=nm, email=em, affiliation=aff, is_corresponding=int(i == 0), sort_order=i)
        fid = _put(conn, upl, pdfs.generic_paper(title, ", ".join(a[0] for a in authors), abstract, kw), f"manuscript-{sid}.pdf", "manuscript", U[owner]) if kind == "full_paper" else None
        vid = ins("manuscript_versions", submission_id=sid, version_number=1, file_id=fid, author_note="Initial version (fictional).", created_by=U[owner], created_at=day(-44 + n))
        conn.execute("UPDATE submissions SET current_version_id = ? WHERE id = ?", (vid, sid))
        return sid, vid, fid, title, abstract, kw

    AU = lambda key, nm, extra=(): [(nm, f"{key}@ichemc.example", "Demo University of Chemistry (fictional)")] + list(extra)
    CO = ("Dilani Coauthor", "coauthor@ichemc.example", "Demo University of Chemistry (fictional)")
    ext = ("Visiting Researcher", "visitor@example.org", "Fictional Institute")

    def assign(sid, vid, rev, state, due_off, review=None):
        aid = ins("review_assignments", submission_id=sid, version_id=vid, reviewer_id=U[rev], assigned_by=U["editor"], due_at=day(due_off), state=state, created_at=day(-20))
        if review:
            ins("reviews", assignment_id=aid, rating=review[0], recommendation=review[1], author_feedback=review[2], editor_note=review[3], submitted_at=day(-10))
        return aid

    def decide(sid, vid, dec, reason):
        ins("decisions", submission_id=sid, version_id=vid, editor_id=U["editor"], decision=dec, reason=reason, created_at=day(-8))

    def publish(sid, vid, fid, title, abstract, kw, dest, off, doi="not_requested"):
        decide(sid, vid, "accepted", "Accepted after review (fictional).")
        conn.execute("UPDATE submissions SET accepted_version_id = ? WHERE id = ?", (vid, sid))
        if not fid:
            fid = _put(conn, upl, pdfs.generic_paper(title, "Fictional authors", abstract, kw, note="Approved abstract."), f"abstract-{sid}.pdf", "approved", U["editor"])
        aid = ins("articles", submission_id=sid, issue_id=dest[1] if dest[0] == "i" else None, event_id=dest[1] if dest[0] == "e" else None, slug=f"{slugify(title)[:60]}-{sid}", title=title,
                  abstract=abstract, keywords=kw, approved_file_id=fid, publication_date=day(off)[:10], state="published", created_at=day(off), updated_at=day(off))
        ins("doi_records", article_id=aid, local_identifier=f"DEMO-ARTICLE-{aid}", state=doi, error_text="Simulated registry error (demo)" if doi == "failed" else None, updated_at=T)
        return aid

    good = (4, "accept", "Clear and well organised fictional study. Minor wording suggestions only.", "Confidential: fine to accept.")
    pubs = []
    for k in range(4):
        pubs.append((("author", "coauthor", "author", "coauthor")[k], ("i", I["cur"]), "J0"))
    plan = [("author", ("j", J[0]), "i", I["cur"]), ("coauthor", ("j", J[0]), "i", I["cur"]), ("author", ("j", J[0]), "i", I["cur"]), ("coauthor", ("j", J[0]), "i", I["cur"]),
            ("author", ("j", J[0]), "i", I["arch"]), ("coauthor", ("j", J[0]), "i", I["arch"]), ("author", ("j", J[0]), "i", I["arch"]),
            ("author", ("j", J[1]), "i", I["j2"]), ("coauthor", ("j", J[1]), "i", I["j2"]), ("author", ("j", J[1]), "i", I["j2"]),
            ("author", ("j", J[0]), "i", I["draft1"]), ("coauthor", ("j", J[2]), "i", I["j3"])]
    article_ids = []
    for k, (owner, tgt, _, dest) in enumerate(plan):
        sid, vid, fid, title, ab, kw = submission(owner, tgt, "full_paper", "published", AU(owner, "Dr. Kasun Author" if owner == "author" else "Dilani Coauthor", [CO if owner == "author" else ("Dr. Kasun Author", "author@ichemc.example", "Demo University of Chemistry (fictional)")]))
        assign(sid, vid, "reviewer1", "completed", -12, good)
        aid = publish(sid, vid, fid, title, ab, kw, ("i", dest), -15 - 20 * k, doi=["registered", "not_requested", "queued", "failed"][k % 4])
        article_ids.append(aid)
    for k in range(4):  # past-event proceedings (abstracts)
        sid, vid, fid, title, ab, kw = submission(("author", "coauthor")[k % 2], ("e", E3), "abstract", "published", AU("author", "Dr. Kasun Author", [ext]), track=TR[(E3, "Analytical Chemistry")])
        article_ids.append(publish(sid, vid, fid, title, ab, kw, ("e", E3), -400 + k))
        conn.execute("UPDATE presentation_slots SET submission_id = ? WHERE id = (SELECT id FROM presentation_slots WHERE session_id = ? AND submission_id IS NULL LIMIT 1)", (sid, SES[(E3, k % 3)]))
    # workflow-state submissions (10)
    t1 = TR[(E1, "Green Chemistry")]
    submission("author", ("e", E1), "abstract", "draft", AU("author", "Dr. Kasun Author"), title="Draft abstract on green solvents (fictional)", track=t1)
    submission("author", ("e", E1), "full_paper", "submitted", AU("author", "Dr. Kasun Author", [CO]), track=t1)
    submission("coauthor", ("e", E2), "abstract", "submitted", AU("coauthor", "Dilani Coauthor"), track=TR[(E2, "Materials")])
    sid, vid, *_ = submission("coauthor", ("j", J[0]), "full_paper", "under_review", AU("coauthor", "Dilani Coauthor"))
    assign(sid, vid, "reviewer1", "accepted", 7)
    assign(sid, vid, "reviewer2", "invited", 9)
    sid, vid, *_ = submission("author", ("e", E1), "full_paper", "under_review", AU("author", "Dr. Kasun Author", [ext]), track=t1)
    assign(sid, vid, "reviewer1", "completed", -2, (3, "revise", "Methods need more detail. Please clarify the fictional sampling plan.", "Confidential: borderline, would like a revision."))
    assign(sid, vid, "reviewer2", "accepted", 5)
    sid, vid, *_ = submission("author", ("j", J[0]), "full_paper", "revision_requested", AU("author", "Dr. Kasun Author"))
    assign(sid, vid, "reviewer2", "completed", -10, (3, "revise", "Please strengthen the discussion section of this fictional paper.", "Confidential: authors are responsive; revise."))
    decide(sid, vid, "revision_requested", "Revisions requested: strengthen the discussion (fictional).")
    sid, vid, *_ = submission("coauthor", ("e", E1), "full_paper", "revised", AU("coauthor", "Dilani Coauthor"), track=TR[(E1, "Analytical Chemistry")])
    assign(sid, vid, "reviewer1", "completed", -15, (3, "revise", "Add error bars to the fictional figures.", "Confidential: ok after revision."))
    decide(sid, vid, "revision_requested", "Revisions requested: add error analysis.")
    fid2 = _put(conn, upl, pdfs.generic_paper("Revised manuscript (fictional)", "Dilani Coauthor", "Revised abstract text for the fictional study, now including error analysis.", "demo, revision"), f"manuscript-{sid}-v2.pdf", "manuscript", U["coauthor"])
    v2 = ins("manuscript_versions", submission_id=sid, version_number=2, file_id=fid2, author_note="Added error analysis (fictional).", created_by=U["coauthor"], created_at=day(-3))
    conn.execute("UPDATE submissions SET current_version_id = ? WHERE id = ?", (v2, sid))
    sid, vid, *_ = submission("author", ("j", J[0]), "full_paper", "accepted", AU("author", "Dr. Kasun Author"))
    assign(sid, vid, "reviewer1", "completed", -9, good)
    decide(sid, vid, "accepted", "Accepted (fictional). Ready for issue assignment.")
    conn.execute("UPDATE submissions SET accepted_version_id = ? WHERE id = ?", (vid, sid))
    sid, vid, *_ = submission("coauthor", ("j", J[1]), "full_paper", "rejected", AU("coauthor", "Dilani Coauthor"))
    assign(sid, vid, "reviewer2", "completed", -14, (1, "reject", "The fictional study does not support its conclusions.", "Confidential: recommend rejection."))
    decide(sid, vid, "rejected", "Rejected: scope and methodology (fictional).")
    submission("coauthor", ("j", J[1]), "full_paper", "draft", AU("coauthor", "Dilani Coauthor"), title="Draft letter on sorbent screening (fictional)")
    # registrations / payments
    def tokenise(rid):
        nonce = uuid.uuid4().hex[:16]
        ins("tickets", registration_id=rid, token_hash=token_hash(ticket_token(rid, nonce, secret)), nonce=nonce, active=1, created_at=T)

    def reg(user, event, fee, state, amount=None, member=None, student=0):
        amt = conn.execute("SELECT amount_minor FROM fee_categories WHERE id = ?", (fees[(event, fee)],)).fetchone()[0]
        return ins("registrations", event_id=event, user_id=U[user], fee_category_id=fees[(event, fee)], member_id=member, student_confirmed=student, amount_minor_snapshot=amt, currency="LKR",
                   state=state, created_at=day(-20), updated_at=day(-19)), amt

    def pay(rid, amt, state, key):
        pid = ins("payments", registration_id=rid, attempt_key=f"seed-{key}", amount_minor=amt, currency="LKR", state=state, receipt_number=None, completed_at=None if state == "pending" else day(-19), created_at=day(-19))
        if state == "succeeded":
            conn.execute("UPDATE payments SET receipt_number = ? WHERE id = ?", (f"RCT-{pid:06d}", pid))
        return pid

    def cert(rid, code):
        ins("certificates", registration_id=rid, verification_code=code, issued_at=day(-1))

    mem1 = conn.execute("SELECT id FROM memberships WHERE member_number = 'MEM-1001'").fetchone()[0]
    r, a = reg("participant", E1, "non", "confirmed"); p = pay(r, a, "succeeded", "p1"); tokenise(r)
    r, a = reg("author", E1, "member", "pending_payment", member=mem1); pay(r, a, "failed", "a1"); pay(r, a, "cancelled", "a2"); pay(r, a, "pending", "a3")
    r, a = reg("coauthor", E1, "student", "refunded", student=1); p = pay(r, a, "succeeded", "c1"); tokenise(r); conn.execute("UPDATE tickets SET active = 0 WHERE registration_id = ?", (r,))
    ins("refunds", payment_id=p, requested_by=U["coauthor"], reason="Cannot attend (fictional).", amount_minor=a, state="approved", decided_by=U["admin"], decided_at=day(-5), created_at=day(-6))
    r, a = reg("reviewer1", E1, "non", "confirmed"); pay(r, a, "succeeded", "r1"); tokenise(r)
    ins("attendance", registration_id=r, checked_in_by=U["admin"], checked_in_at=day(-1)); cert(r, "CERT-SEED000001")
    r, a = reg("reviewer2", E1, "non", "confirmed"); p = pay(r, a, "succeeded", "r2"); tokenise(r)
    ins("refunds", payment_id=p, requested_by=U["reviewer2"], reason="Schedule clash (fictional).", amount_minor=a, state="requested", created_at=day(-1))
    r, a = reg("editor", E1, "non", "confirmed"); pay(r, a, "succeeded", "e1"); tokenise(r)
    for user, att, code in [("participant", 1, "CERT-SEED000002"), ("author", 1, "CERT-SEED000003"), ("coauthor", 0, None)]:
        r, a = reg(user, E3, "non", "confirmed"); pay(r, a, "succeeded", "old-" + user); tokenise(r)
        if att:
            ins("attendance", registration_id=r, checked_in_by=U["admin"], checked_in_at=day(-399)); cert(r, code)
    # notifications, enquiries, runs, audit, maintenance
    note(U["participant"], "registration", "Registration confirmed (MOCK payment)", "Your registration for the 2027 Annual Sessions is confirmed. Simulated email, nothing was sent.")
    note(U["author"], "decision", "Welcome", "Your author account is ready. Submissions open on the conference pages.", read=True, when=day(-10))
    note(U["reviewer1"], "review_request", "Review invitation", "You were invited to review a fictional manuscript. Open your review list.", when=day(-5))
    note(U["reviewer2"], "review_request", "Review invitation", "You were invited to review a fictional manuscript. Open your review list.", when=day(-4))
    note(U["editor"], "submission", "New submission awaiting editor", "A fictional manuscript was submitted.")
    note(U["admin"], "system", "Demo ready", "The seeded demo database is ready.")
    e1 = ins("enquiries", name="Sample Visitor", email="visitor@example.org", subject="Question about fees", message="Is the student rate available to postgraduate students? (fictional enquiry)", state="new", created_at=day(-1))
    e2 = ins("enquiries", name="Another Visitor", email="visitor2@example.org", subject="Venue access", message="Is the venue wheelchair accessible? (fictional enquiry)", state="replied", reply_text="Yes, the demonstration venue is fully accessible (fictional answer).", handled_by=U["admin"], created_at=day(-6))
    ins("enquiries", name="Closed Visitor", email="visitor3@example.org", subject="Brochure", message="Please send the brochure (fictional).", state="closed", handled_by=U["admin"], created_at=day(-12))
    note(None, "enquiry_reply", "Re: Venue access", "To visitor2@example.org (simulated email, not sent):\nYes, the demonstration venue is fully accessible (fictional answer).", enquiry=e2)
    for k, summ in [("repository_sync", "SIMULATED sync: 14 published articles. No remote system was contacted."), ("sso_federation", "SIMULATED federation handshake: completed.")]:
        ins("integration_runs", service_id=S[k], entity_type="service", entity_id=S[k], state="completed", summary=summ, created_at=day(-2))
    for aid in article_ids[:3]:
        ins("integration_runs", service_id=S["doi_mock"], entity_type="article", entity_id=aid, state="completed", summary=f"MOCK DOI DEMO-ARTICLE-{aid} registered locally only", created_at=day(-3))
    aud(U["admin"], "auth.login", "user", U["admin"], when=day(-1)); aud(U["participant"], "payment.succeeded", "payment", 1, "mock provider", when=day(-19))
    aud(U["admin"], "refund.approved", "refund", 1, when=day(-5)); aud(U["editor"], "decision.accepted", "submission", 1, when=day(-8)); aud(U["admin"], "checkin.ok", "registration", 4, when=day(-1))
    ins("maintenance_records", title="Seed data loaded", description="Deterministic fictional demo data created.", performed_by=U["admin"], performed_at=T, is_illustrative=0)
    ins("maintenance_records", title="Example monthly dependency review (illustrative)", description="Illustrative entry only; no external update system exists in this demo.", performed_by=U["admin"], performed_at=day(-30), is_illustrative=1)
    # sanity assertions
    c = lambda t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
    assert c("users") == 8 and c("events") == 3 and c("journals") == 3 and c("articles") >= 12 and c("submissions") >= 10 + 12, "seed counts"
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == [], "seed FK integrity"
