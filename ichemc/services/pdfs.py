"""ReportLab document generators. All user text is XML-escaped before Paragraph markup."""
import io
from xml.sax.saxutils import escape

from flask import current_app
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Image, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from ..util import fmt_dt, money

MAROON = colors.HexColor("#3d0000")
SS = getSampleStyleSheet()
H1 = ParagraphStyle("h1", parent=SS["Title"], textColor=MAROON, fontSize=20, leading=24)
H2 = ParagraphStyle("h2", parent=SS["Heading2"], textColor=MAROON)
BODY = ParagraphStyle("b", parent=SS["BodyText"], fontSize=10, leading=14)
CELL = ParagraphStyle("c", parent=BODY, fontSize=9, leading=11)
NOTICE = "LOCAL DEMO - FICTIONAL DATA. Not an official IChemC document."


def P(text, style=BODY):
    return Paragraph(escape(str(text or "")).replace("\n", "<br/>"), style)


def _logo():
    p = current_app.config["ASSETS_DIR"] / "logos" / "ichemc-logo-M-n-01.png"
    return Image(str(p), width=40 * mm, height=40 * mm * 0.3, kind="proportional") if p.exists() else Spacer(1, 1)


def build(story, title, footer=NOTICE):
    buf = io.BytesIO()

    def deco(c, d):
        c.saveState()
        c.setFont("Helvetica", 8)
        c.setFillColor(colors.grey)
        c.drawString(18 * mm, 10 * mm, f"{footer}  |  {title}")
        c.drawRightString(A4[0] - 18 * mm, 10 * mm, f"Page {d.page}")
        c.restoreState()

    SimpleDocTemplate(buf, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm, topMargin=16 * mm, bottomMargin=18 * mm,
                      title=title, author="IChemC local demo").build(story, onFirstPage=deco, onLaterPages=deco)
    return buf.getvalue()


def _table(rows, widths=None, header=True):
    t = Table([[P(c, CELL) if not hasattr(c, "wrap") else c for c in r] for r in rows], colWidths=widths, repeatRows=1 if header else 0)
    t.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.4, colors.lightgrey), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                           ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#f1e4e4") if header else colors.white)]))
    return t


def generic_paper(title, authors, abstract, keywords, note="Fictional demonstration manuscript."):
    story = [_logo(), P(title, H1), P(authors), Spacer(1, 6), P("Abstract", H2), P(abstract), Spacer(1, 6), P("Keywords: " + keywords),
             Spacer(1, 10), P("1. Introduction", H2),
             P("This demonstration text stands in for a full manuscript. " + note + " It contains no real research findings. " * 6)]
    return build(story, title)


def receipt(pay, reg, event, user):
    rows = [["Receipt number", pay["receipt_number"]], ["Event", event["title"]], ["Paid by", user["display_name"]],
            ["Amount", money(pay["amount_minor"], pay["currency"])], ["Completed", fmt_dt(pay["completed_at"])],
            ["Provider", "MOCK checkout (no real payment taken)"]]
    return build([_logo(), P("Payment receipt", H1), _table(rows, [45 * mm, 120 * mm], header=False)], f"Receipt {pay['receipt_number']}")


def ticket(reg, event, user, qr_png):
    rows = [["Attendee", user["display_name"]], ["Event", event["title"]], ["Starts", fmt_dt(event["start_at"])], ["Venue", event["venue"]],
            ["Registration", f"#{reg['id']}"]]
    return build([_logo(), P("Event ticket", H1), _table(rows, [35 * mm, 130 * mm], header=False), Spacer(1, 10),
                  Image(io.BytesIO(qr_png), width=55 * mm, height=55 * mm), P("Present this QR code at check-in. The code is opaque and verified by the server.")],
                 f"Ticket {reg['id']}")


def certificate(cert, reg, event, user):
    story = [Spacer(1, 30), _logo(), Spacer(1, 20), P("Certificate of Attendance", H1), Spacer(1, 12),
             P(f"This certifies that {user['display_name']} attended"), P(event["title"], H2),
             P(f"held {fmt_dt(event['start_at'], False)} at {event['venue']}."), Spacer(1, 20),
             P(f"Certificate ID: {cert['verification_code']}"), P(f"Issued: {fmt_dt(cert['issued_at'])}"),
             P("Verify at /verify/certificate/" + cert["verification_code"] + " on this local demo.")]
    return build(story, f"Certificate {cert['verification_code']}")


def programme(event, sessions, slots_by_session):
    story = [_logo(), P(event["title"], H1), P(f"{fmt_dt(event['start_at'])} to {fmt_dt(event['end_at'])} - {event['venue']}"), P("Programme", H2)]
    for s in sessions:
        story += [P(f"{s['title']} ({fmt_dt(s['start_at'], False)} - {fmt_dt(s['end_at'], False)}; {s['location']})", H2)]
        rows = [["Time", "Presentation", "Speaker"]] + [[fmt_dt(x["start_at"], False)[-5:] + "-" + fmt_dt(x["end_at"], False)[-5:], x["title"], x["person_name"] or ""] for x in slots_by_session.get(s["id"], [])]
        story.append(_table(rows, [30 * mm, 100 * mm, 40 * mm]) if len(rows) > 1 else P("Slots to be announced."))
    return build(story, f"Programme - {event['title']}")


def proceedings_front(event, articles):
    story = [_logo(), P("Proceedings and Book of Abstracts", H1), P(event["title"], H2), P(f"{fmt_dt(event['start_at'], False)} - {event['venue']}"),
             P("Contents", H2), _table([["Title", "Authors"]] + [[a["title"], a["authors"]] for a in articles], [110 * mm, 60 * mm])]
    for a in articles:
        story += [PageBreak(), P(a["title"], H2), P(a["authors"]), P("Abstract", H2), P(a["abstract"]), P("Keywords: " + a["keywords"]),
                  P("Local identifier (MOCK, not a real DOI): " + (a["doi"] or "not requested"))]
    return build(story, f"Proceedings - {event['title']}")
