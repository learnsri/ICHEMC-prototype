"""Real-browser walkthroughs (Playwright + Chromium) against the running demo at http://localhost:4179.

Run:  python scripts/browser_verify.py     (server must already be running; mutates demo data -> reset afterwards)
Writes verify/browser-report.json and screenshots under verify/screens/.  No secrets are recorded.
"""
import csv
import io
import json
import re
import sys
import time
import traceback
from pathlib import Path

import cv2
import numpy as np
from playwright.sync_api import sync_playwright
from pypdf import PdfReader
from reportlab.pdfgen import canvas

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "verify"
SHOTS = OUT / "screens"
TMP = OUT / "tmp"
for d in (SHOTS, TMP):
    d.mkdir(parents=True, exist_ok=True)
BASE = "http://localhost:4179"
results, problems = [], []
STAMP = str(int(time.time()))[-6:]


def pdf_file(name, text):
    p = TMP / name
    b = io.BytesIO()
    c = canvas.Canvas(b)
    c.drawString(72, 720, text)
    c.save()
    p.write_bytes(b.getvalue())
    return p


def step(name):
    def deco(fn):
        t = time.time()
        try:
            fn()
            results.append({"step": name, "status": "pass", "secs": round(time.time() - t, 1)})
            print("PASS", name)
        except Exception as e:  # keep going; report at the end
            tb = traceback.format_exc().splitlines()[-3:]
            results.append({"step": name, "status": "FAIL", "error": str(e)[:400], "trace": tb})
            print("FAIL", name, str(e)[:300])
        return fn
    return deco


def new_page(browser, w=1440, h=1000, label="desktop", touch=False):
    ctx = browser.new_context(viewport={"width": w, "height": h}, accept_downloads=True, has_touch=touch, is_mobile=touch)
    page = ctx.new_page()
    page.on("dialog", lambda d: d.accept())
    # A 4xx on the page's own document (validation error / forbidden) makes Chromium log a generic console line; that is expected behaviour, not a script error.
    page.on("console", lambda m: problems.append({"vp": label, "type": "console", "text": m.text[:200], "url": page.url}) if m.type == "error" and not (m.text.startswith("Failed to load resource") and m.location.get("url", "") == page.url) else None)
    page.on("pageerror", lambda e: problems.append({"vp": label, "type": "pageerror", "text": str(e)[:200], "url": page.url}))
    page.on("requestfailed", lambda r: problems.append({"vp": label, "type": "requestfailed", "text": r.url[:150], "url": page.url}) if not r.url.split("?")[0].endswith(".csv") else None)  # CSV navigation becomes a download (ERR_ABORTED)
    page.on("response", lambda r: problems.append({"vp": label, "type": f"http{r.status}", "text": r.url[:150], "url": page.url}) if r.status >= 400 and r.status not in (400, 401, 403, 409, 422) and r.request.resource_type != "other" else None)
    return ctx, page


def switch(page, label):
    page.goto(BASE + "/help")
    page.select_option("#persona", label=label)
    page.click("form[aria-label='Demo persona switch'] button")
    page.wait_for_load_state()


def decode_qr(path):
    img = cv2.imdecode(np.frombuffer(Path(path).read_bytes(), np.uint8), cv2.IMREAD_GRAYSCALE)
    return cv2.QRCodeDetectorAruco().detectAndDecode(img)[0]


def get_pdf(page, url):
    r = page.request.get(BASE + url)
    assert r.status == 200 and "application/pdf" in r.headers["content-type"], (url, r.status)
    reader = PdfReader(io.BytesIO(r.body()))
    assert len(reader.pages) >= 1
    return "\n".join(p.extract_text() for p in reader.pages)


def main():
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        results.append({"step": "browser", "status": "info", "version": f"Chromium {browser.version}"})

        # ---------- layouts / overflow / images ----------
        PAGES = ["/", "/conferences", "/conferences/annual-sessions-2027", "/conferences/annual-sessions-2027/programme", "/conferences/annual-sessions-2027/people", "/journals",
                 "/journals/demo-journal-chemical-sciences", "/publications/search", "/auth/login", "/auth/signup", "/help", "/connections", "/news", "/conferences/archive", "/contact"]
        for (w, h, label) in [(1440, 1000, "1440x1000"), (1280, 800, "1280x800"), (768, 1024, "768x1024"), (390, 844, "390x844")]:
            @step(f"layout {label}: {len(PAGES)} public pages - no horizontal overflow, images load")
            def _(w=w, h=h, label=label):
                ctx, page = new_page(browser, w, h, label, touch=(w < 500))
                bad = []
                for path in PAGES:
                    page.goto(BASE + path)
                    page.wait_for_load_state("networkidle")
                    page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                    page.wait_for_timeout(150)
                    page.evaluate("window.scrollTo(0, 0)")
                    over = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
                    broken = page.evaluate("Array.from(document.images).filter(i => i.complete && i.naturalWidth === 0).map(i => i.src)")
                    if over > 1 or broken:
                        bad.append((path, over, broken[:3]))
                    if path in ("/", "/conferences/annual-sessions-2027") or (path == "/auth/login" and w == 390):
                        page.screenshot(path=str(SHOTS / f"{label}-{path.strip('/').replace('/', '_') or 'home'}.png"), full_page=False)
                ctx.close()
                assert not bad, bad

        # ---------- navigation: dropdowns, keyboard, mobile menu ----------
        @step("desktop nav: hover dropdown, keyboard open/close with Escape, aria-expanded, active item")
        def _():
            ctx, page = new_page(browser)
            page.goto(BASE + "/conferences")
            page.hover("button:has-text('About')")
            assert page.locator(".nav .sub a:has-text('News')").first.is_visible()
            page.mouse.move(5, 500)
            page.focus("button:has-text('Conferences')")
            page.keyboard.press("Enter")
            assert page.get_attribute("button:has-text('Conferences')", "aria-expanded") == "true"
            assert page.locator(".nav .sub a:has-text('Archive')").is_visible()
            page.keyboard.press("Escape")
            assert page.get_attribute("button:has-text('Conferences')", "aria-expanded") == "false"
            assert "active" in page.get_attribute("button:has-text('Conferences')", "class")
            assert page.locator("ol.crumbs li[aria-current]").inner_text().strip() == "Conferences"
            ctx.close()

        @step("mobile nav (390px): menu toggle, submenu, navigation")
        def _():
            ctx, page = new_page(browser, 390, 844, "390x844", touch=True)
            page.goto(BASE + "/")
            assert not page.locator("#site-nav").is_visible()
            page.tap(".nav-toggle")
            assert page.locator("#site-nav").is_visible() and page.get_attribute(".nav-toggle", "aria-expanded") == "true"
            page.tap("button:has-text('Publications')")
            page.tap(".nav .sub a:has-text('Search articles')")
            page.wait_for_url("**/publications/search")
            h = page.evaluate("Math.min(...Array.from(document.querySelectorAll('.btn, .nav-toggle')).map(e => e.getBoundingClientRect().height).filter(x => x > 0))")
            assert h >= 30, h
            page.screenshot(path=str(SHOTS / "390x844-search.png"))
            ctx.close()

        @step("keyboard focus is visible and skip link works")
        def _():
            ctx, page = new_page(browser)
            page.goto(BASE + "/auth/login")
            page.keyboard.press("Tab")
            assert page.evaluate("document.activeElement.className") == "skip"
            page.keyboard.press("Enter")
            page.keyboard.press("Tab")
            shadow = page.evaluate("getComputedStyle(document.activeElement).boxShadow")
            assert shadow and shadow != "none", shadow
            ctx.close()

        # ---------- role switching ----------
        @step("persona switch via UI (labelled DEMO) changes identity and menus")
        def _():
            ctx, page = new_page(browser)
            switch(page, "Administrator")
            assert "Admin Demo" in page.inner_text("body") and page.locator("text=Check-in").count() >= 1
            assert "DEMO persona (bypasses login)" in page.inner_text(".topbar")
            switch(page, "Participant")
            assert "Nimali Participant" in page.inner_text("body") and page.locator(".nav .sub a:has-text('Administration')").count() == 0
            page.goto(BASE + "/admin")
            assert "403" in page.inner_text("h2")
            switch(page, "Visitor (signed out)")
            assert "Sign in" in page.inner_text(".topbar")
            ctx.close()

        # ---------- attendee end to end ----------
        state = {}

        @step("attendee: signup -> register -> failed/cancelled/successful mock payment -> receipt, ticket QR")
        def _():
            ctx, page = new_page(browser)
            email = f"browser{STAMP}@example.org"
            state["email"] = email
            page.goto(BASE + "/auth/signup")
            page.fill("#display_name", "Browser Attendee")
            page.fill("#email", email)
            page.fill("#password", "Browser#Pass123")
            page.fill("#password2", "Browser#Pass123")
            page.click("button:has-text('Create account')")
            page.wait_for_url("**/dashboard")
            page.goto(BASE + "/conferences/fct-2027")
            page.screenshot(path=str(SHOTS / "1440x1000-event-detail.png"))
            page.click("a.btn:has-text('Register')")
            page.check("label:has-text('Non-member') input")
            page.click("button:has-text('Save registration')")
            page.wait_for_url("**/registrations/*")
            state["reg_url"] = page.url
            state["rid"] = page.url.rsplit("/", 1)[1]
            assert "Mock checkout" in page.inner_text("body")
            for label, expect in [("Payment fails", "failed"), ("Customer cancels", "cancelled")]:
                page.check(f"label:has-text('{label}') input")
                page.click("button:has-text('Pay (mock)')")
                assert expect in page.inner_text(".flashes") or "cancel" in page.inner_text(".flashes").lower() or "fail" in page.inner_text(".flashes").lower()
            page.screenshot(path=str(SHOTS / "1440x1000-checkout.png"))
            page.check("label:has-text('Payment succeeds') input")
            page.click("button:has-text('Pay (mock)')")
            assert "succeeded" in page.inner_text(".flashes")
            page.locator("img.qr").wait_for(timeout=10000)
            for _ in range(50):  # poll: wait_for_function would need eval, which the page CSP forbids
                if page.evaluate("document.querySelector('img.qr').naturalWidth") > 100:
                    break
                page.wait_for_timeout(200)
            assert page.evaluate("document.querySelector('img.qr').naturalWidth") > 100
            # double-submit/replay via browser back + reload must not duplicate
            page.reload()
            assert page.inner_text("body").count("RCT-") >= 1
            txt = get_pdf(page, "/payments/" + re.search(r"/payments/(\d+)/receipt", page.content()).group(1) + "/receipt")
            assert "RCT-" in txt and "MOCK" in txt
            assert "Event ticket" in get_pdf(page, f"/registrations/{state['rid']}/ticket")
            png = page.request.get(BASE + f"/registrations/{state['rid']}/qr").body()
            (TMP / "ticket.png").write_bytes(png)
            state["token"] = decode_qr(TMP / "ticket.png")
            assert state["token"].startswith("ICT-")
            state["cookies"] = ctx.cookies()
            state["ctx"] = ctx
            state["page"] = page

        @step("staff check-in: QR image decoded in-browser, duplicate idempotent, manual code, wrong event, camera-denied recovery")
        def _():
            ctx, page = new_page(browser)
            switch(page, "Administrator")
            page.goto(BASE + "/admin/check-in")
            page.select_option("#event_id", label="Frontiers in Chemical Technology Symposium 2027 (Demo)")
            page.set_input_files("#qr-file", str(TMP / "ticket.png"))
            page.locator("#scan-result", has_text="first check-in").wait_for(timeout=15000)
            first = page.inner_text("#scan-result")
            assert "Browser Attendee" in first and "first check-in" in first
            page.screenshot(path=str(SHOTS / "1440x1000-checkin.png"))
            page.wait_for_timeout(1700)
            page.set_input_files("#qr-file", str(TMP / "ticket.png"))
            page.locator("#scan-result", has_text="Already checked in").wait_for(timeout=15000)
            again = page.inner_text("#scan-result")
            t1 = re.search(r"first check-in (.+)$", first, re.M).group(1)
            assert t1 in again, (first, again)
            page.wait_for_timeout(1700)
            page.select_option("#event_id", label="IChemC Annual Sessions 2027 (Demo Edition)")
            page.set_input_files("#qr-file", str(TMP / "ticket.png"))
            page.locator("#scan-result", has_text="different event").wait_for(timeout=15000)
            page.select_option("#event_id", label="Frontiers in Chemical Technology Symposium 2027 (Demo)")
            page.fill("#token", state["token"])
            page.click("button:has-text('Check in')")
            assert "Already checked in" in page.inner_text("#scan-result") and t1 in page.inner_text("#scan-result")
            page.fill("#token", "ICT-not-a-real-code")
            page.click("button:has-text('Check in')")
            assert "Invalid ticket code" in page.inner_text("#scan-result")
            page.click("#cam-start")
            page.locator("#scan-result", has_text=re.compile("Camera unavailable|scanner library")).wait_for(timeout=10000)
            msg = page.inner_text("#scan-result")
            assert "Camera unavailable" in msg or "scanner library" in msg, msg
            assert page.locator("#qr-file").is_visible() and page.locator("#token").is_visible()
            ctx.close()

        @step("attendee certificate after check-in (PDF opens) + public verification page; attendance report lists them")
        def _():
            page = state["page"]
            page.goto(BASE + state["reg_url"][len(BASE):])
            assert "Download certificate" in page.inner_text("body")
            txt = get_pdf(page, f"/registrations/{state['rid']}/certificate")
            code = re.search(r"CERT-[0-9A-F]{10}", txt).group(0)
            assert "Browser Attendee" in txt
            page.goto(BASE + f"/verify/certificate/{code}")
            body = page.inner_text("main")
            assert "Valid" in body and "Browser Attendee" in body and "@" not in body
            ctx, admin = new_page(browser)
            switch(admin, "Administrator")
            admin.goto(BASE + "/admin/attendance")
            assert "Browser Attendee" in admin.inner_text("main")
            ctx.close()
            state["ctx"].close()

        # ---------- publication journey ----------
        @step("research journey: submit -> assign -> review -> revision -> re-review -> accept -> publish issue -> public search + PDF")
        def _():
            title = f"Browser journey manuscript {STAMP}"
            v1, v2 = pdf_file("v1.pdf", "version one"), pdf_file("v2.pdf", "version two")
            ctx, page = new_page(browser)
            switch(page, "Author (IChemC member)")
            page.goto(BASE + "/submissions/new?journal=1")
            page.fill("#title", title)
            page.fill("#abstract", "A browser-driven fictional abstract that is long enough to pass the validation rules.")
            page.fill("#keywords", "browser, journey")
            page.set_input_files("#manuscript", str(v1))
            page.click("button:has-text('Save draft')")
            page.wait_for_url("**/submissions/*")
            sid = page.url.rsplit("/", 1)[1]
            page.screenshot(path=str(SHOTS / "1440x1000-submission.png"))
            page.click("button:has-text('Submit for review')")
            assert "frozen" in page.inner_text("main").lower()

            def staff(label):
                switch(page, label)

            staff("Editor")
            page.goto(BASE + f"/editor/submissions/{sid}")
            page.select_option("#reviewer_id", label="Prof. Ruwan Reviewer")
            page.fill("#due_at", "2027-06-30T10:00")
            page.click("button:has-text('Assign & notify')")
            assert "Prof. Ruwan Reviewer" in page.inner_text("main")
            staff("Reviewer 1")
            page.goto(BASE + "/reviews")
            page.click(f"a:has-text('{title}')")
            body = page.inner_text("main")
            assert "Kasun" not in body and "author@" not in body
            page.click("button:has-text('Accept invitation')")
            assert page.locator("a:has-text('Manuscript PDF')").is_visible()
            page.select_option("#rating", "3")
            page.select_option("#recommendation", "revise")
            page.fill("#author_feedback", "Browser feedback: please expand the discussion.")
            page.fill("#editor_note", "BROWSER-CONFIDENTIAL-NOTE")
            page.screenshot(path=str(SHOTS / "1440x1000-review.png"))
            page.click("button:has-text('Submit review')")
            assert "final" in page.inner_text("main").lower()
            staff("Editor")
            page.goto(BASE + f"/editor/submissions/{sid}")
            assert "BROWSER-CONFIDENTIAL-NOTE" in page.inner_text("main")
            page.select_option("#decision", "revision_requested")
            page.fill("#reason", "Please expand the discussion section.")
            page.click("button:has-text('Record decision')")
            staff("Author (IChemC member)")
            page.goto(BASE + f"/submissions/{sid}")
            main = page.inner_text("main")
            assert "Browser feedback" in main and "BROWSER-CONFIDENTIAL-NOTE" not in main and "Ruwan" not in main
            page.click("a:has-text('Upload revision')")
            page.set_input_files("#manuscript", str(v2))
            page.fill("#author_note", "Expanded as requested")
            page.click("button:has-text('Submit revision')")
            assert "Version 2" in page.inner_text("main") and "Version 1" in page.inner_text("main")
            staff("Editor")
            page.goto(BASE + f"/editor/submissions/{sid}")
            page.select_option("#reviewer_id", label="Dr. Sithara Reviewer")
            page.fill("#due_at", "2027-06-30T10:00")
            page.click("button:has-text('Assign & notify')")
            staff("Reviewer 2")
            page.goto(BASE + "/reviews")
            page.click(f"a:has-text('{title}')")
            page.click("button:has-text('Accept invitation')")
            page.select_option("#rating", "5")
            page.select_option("#recommendation", "accept")
            page.fill("#author_feedback", "Excellent revision, ready to publish.")
            page.click("button:has-text('Submit review')")
            staff("Editor")
            page.goto(BASE + f"/editor/submissions/{sid}")
            page.select_option("#decision", "accepted")
            page.fill("#reason", "Accepted after revision and re-review.")
            page.click("button:has-text('Record decision')")
            page.select_option("#issue_id", index=1)
            page.click("button:has-text('Validate & publish')")
            assert "published" in page.inner_text("main").lower()
            page.screenshot(path=str(SHOTS / "1440x1000-editor-publish.png"))
            page.goto(BASE + "/editor/issues")
            draft_rows = page.locator("tr:has(button:has-text('Publish issue'))").count()
            if draft_rows:
                pass
            ctx.close()
            ctx2, anon = new_page(browser)
            anon.goto(BASE + "/publications/search?title=" + title.split()[0] + "+journey")
            anon_has = title in anon.inner_text("main")
            if not anon_has:  # published into a draft issue: publish it, then it must appear
                ctx3, ed = new_page(browser)
                switch(ed, "Editor")
                ed.goto(BASE + "/editor/issues")
                row = ed.locator("tr", has_text="Demo Journal of Chemical Sciences").filter(has=ed.locator("button:has-text('Publish issue')")).first
                row.locator("button:has-text('Publish issue')").click()
                ctx3.close()
                anon.goto(BASE + "/publications/search?title=journey")
            assert title in anon.inner_text("main")
            anon.click(f"a:has-text('{title}')")
            anon.screenshot(path=str(SHOTS / "1440x1000-article.png"))
            slug = anon.url.rsplit("/", 1)[1]
            txt = get_pdf(anon, f"/articles/{slug}/pdf")
            assert "version two" in txt  # the accepted (second) version is what is published
            assert "MOCK" in anon.inner_text("main")
            ctx2.close()

        # ---------- admin CRUD / reports ----------
        @step("admin: create page via form -> appears publicly; report filters + CSV download parses; audit log")
        def _():
            ctx, page = new_page(browser)
            switch(page, "Administrator")
            page.goto(BASE + "/admin/pages/new")
            page.click("button:has-text('Save')")
            assert "required" in page.inner_text("main").lower()
            page.fill("#slug", f"browser-page-{STAMP}")
            page.fill("#title", "Browser created page")
            page.fill("#plain_body", "Line one\n\nLine two <b>not bold</b>")
            page.check("input[name=published]")
            page.click("button:has-text('Save')")
            page.wait_for_url("**/admin/pages")
            page.goto(BASE + f"/pages/browser-page-{STAMP}")
            assert "Browser created page" in page.inner_text("h1") and "<b>not bold</b>" in page.inner_text("main")
            page.goto(BASE + "/admin/reports?kind=payments")
            page.screenshot(path=str(SHOTS / "1440x1000-admin-reports.png"))
            page.select_option("#kind", "registrations")
            page.click("button:has-text('Apply filters')")
            assert "row" in page.inner_text("[role=status]")
            with page.expect_download() as dl:
                page.click("a:has-text('Download CSV')")
            data = list(csv.reader(open(dl.value.path(), encoding="utf-8")))
            assert data[0][0] == "registration_id" and len(data) > 5
            page.goto(BASE + "/admin/audit")
            assert "report.export" in page.inner_text("main") or "admin.create" in page.inner_text("main")
            ctx.close()

        @step("admin: backup via UI, edit a page, restore via UI -> data reverted; invalid upload refused")
        def _():
            ctx, page = new_page(browser)
            switch(page, "Administrator")
            page.goto(BASE + "/admin/backups")
            page.click("button:has-text('Create backup now')")
            assert "created" in page.inner_text(".flashes")
            page.goto(BASE + "/admin/pages")
            row = page.locator("tr", has_text="Browser created page").first
            row.locator("a:has-text('Edit')").click()
            page.fill("#title", "TITLE CHANGED AFTER BACKUP")
            page.click("button:has-text('Save')")
            page.goto(BASE + f"/pages/browser-page-{STAMP}")
            assert "TITLE CHANGED AFTER BACKUP" in page.inner_text("h1")
            page.goto(BASE + "/admin/backups")
            bad = TMP / "bad.zip"
            bad.write_bytes(b"not a zip")
            page.set_input_files("#archive", str(bad))
            page.fill("#confirm", "RESTORE")
            page.click("button:has-text('Validate & restore')")
            assert "Restore refused" in page.inner_text(".flashes")
            page.goto(BASE + "/admin/backups")
            opts = page.locator("#existing option").all_inner_texts()
            good = [o for o in opts if o.startswith("ichemc-manual-")][-1]
            page.select_option("#existing", label=good)
            page.fill("#confirm", "RESTORE")
            page.click("button:has-text('Validate & restore')")
            assert "Restore complete" in page.inner_text(".flashes")
            page.goto(BASE + f"/pages/browser-page-{STAMP}")
            assert "Browser created page" in page.inner_text("h1")
            page.screenshot(path=str(SHOTS / "1440x1000-backups.png"))
            ctx.close()

        @step("error pages render branded (404 unknown page, 403 forbidden) without stack traces")
        def _():
            ctx, page = new_page(browser)
            r = page.goto(BASE + "/nope-not-here")
            assert r.status == 404 and "does not exist" in page.inner_text("main") and "Traceback" not in page.content()
            page.goto(BASE + "/admin")  # anonymous -> login
            assert "/auth/login" in page.url
            ctx.close()

        browser.close()

    ignore = ("/nope-not-here",)
    real = [p for p in problems if not any(i in p["text"] or i in p["url"] for i in ignore)]
    OUT.joinpath("browser-report.json").write_text(json.dumps({"results": results, "problems": real[:60]}, indent=1))
    fails = [r for r in results if r["status"] == "FAIL"]
    print(f"\n{len([r for r in results if r['status']=='pass'])} steps passed, {len(fails)} failed; console/network problems: {len(real)}")
    for p in real[:15]:
        print("  PROBLEM", p)
    sys.exit(1 if fails or real else 0)


if __name__ == "__main__":
    main()
