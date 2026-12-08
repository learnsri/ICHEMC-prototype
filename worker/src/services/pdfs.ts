// Port of services/pdfs.py (same stories, titles and footer) on the Workers PDF writer.
import type { Ctx } from "../core/app";
import { BODY, build, CELL, H1, H2, Image, mm, P, PageBreak, Spacer, Table } from "../core/pdf";
import { fmtDt, money } from "../core/util";

async function logo(c: Ctx) {
  const r = await c.env.ASSETS.fetch(new Request(new URL("/_media/logos/ichemc-logo-M-n-01.png", c.url)));
  return r.ok ? Image(new Uint8Array(await r.arrayBuffer()), 40 * mm, 40 * mm * 0.3, true) : Spacer(1, 1);
}
const table = (rows: any[][], widths: number[] | null = null, header = true) => Table(rows.map((r) => r.map((x) => P(x, CELL))), widths, header);

export async function genericPaper(c: Ctx, title: string, authors: string, abstract: string, keywords: string, note = "Fictional demonstration manuscript.") {
  return build([await logo(c), P(title, H1), P(authors), Spacer(1, 6), P("Abstract", H2), P(abstract), Spacer(1, 6), P("Keywords: " + keywords),
    Spacer(1, 10), P("1. Introduction", H2),
    P("This demonstration text stands in for a full manuscript. " + note + " It contains no real research findings. ".repeat(6))], title);
}

export async function receipt(c: Ctx, pay: any, reg: any, event: any, user: any) {
  const rows = [["Receipt number", pay.receipt_number], ["Event", event.title], ["Paid by", user.display_name],
    ["Amount", money(pay.amount_minor, pay.currency)], ["Completed", fmtDt(pay.completed_at)], ["Provider", "MOCK checkout (no real payment taken)"]];
  return build([await logo(c), P("Payment receipt", H1), table(rows, [45 * mm, 120 * mm], false)], `Receipt ${pay.receipt_number}`);
}

export async function ticket(c: Ctx, reg: any, event: any, user: any, qrPng: Uint8Array) {
  const rows = [["Attendee", user.display_name], ["Event", event.title], ["Starts", fmtDt(event.start_at)], ["Venue", event.venue], ["Registration", `#${reg.id}`]];
  return build([await logo(c), P("Event ticket", H1), table(rows, [35 * mm, 130 * mm], false), Spacer(1, 10),
    Image(qrPng, 55 * mm, 55 * mm), P("Present this QR code at check-in. The code is opaque and verified by the server.")], `Ticket ${reg.id}`);
}

export async function certificate(c: Ctx, cert: any, reg: any, event: any, user: any) {
  return build([Spacer(1, 30), await logo(c), Spacer(1, 20), P("Certificate of Attendance", H1), Spacer(1, 12),
    P(`This certifies that ${user.display_name} attended`), P(event.title, H2),
    P(`held ${fmtDt(event.start_at, false)} at ${event.venue}.`), Spacer(1, 20),
    P(`Certificate ID: ${cert.verification_code}`), P(`Issued: ${fmtDt(cert.issued_at)}`),
    P("Verify at /verify/certificate/" + cert.verification_code + " on this local demo.")], `Certificate ${cert.verification_code}`);
}

export async function programme(c: Ctx, event: any, sessions: any[], slotsBySession: Map<number, any[]>) {
  const story = [await logo(c), P(event.title, H1), P(`${fmtDt(event.start_at)} to ${fmtDt(event.end_at)} - ${event.venue}`), P("Programme", H2)];
  for (const s of sessions) {
    story.push(P(`${s.title} (${fmtDt(s.start_at, false)} - ${fmtDt(s.end_at, false)}; ${s.location})`, H2));
    const rows: any[][] = [["Time", "Presentation", "Speaker"], ...(slotsBySession.get(s.id) || []).map((x) =>
      [fmtDt(x.start_at, false).slice(-5) + "-" + fmtDt(x.end_at, false).slice(-5), x.title, x.person_name || ""])];
    story.push(rows.length > 1 ? table(rows, [30 * mm, 100 * mm, 40 * mm]) : P("Slots to be announced."));
  }
  return build(story, `Programme - ${event.title}`);
}

export async function proceedingsFront(c: Ctx, event: any, articles: any[]) {
  const story = [await logo(c), P("Proceedings and Book of Abstracts", H1), P(event.title, H2), P(`${fmtDt(event.start_at, false)} - ${event.venue}`),
    P("Contents", H2), table([["Title", "Authors"], ...articles.map((a) => [a.title, a.authors])], [110 * mm, 60 * mm])];
  for (const a of articles) story.push(PageBreak(), P(a.title, H2), P(a.authors), P("Abstract", H2), P(a.abstract), P("Keywords: " + a.keywords),
    P("Local identifier (MOCK, not a real DOI): " + (a.doi || "not requested")));
  return build(story, `Proceedings - ${event.title}`);
}
export { BODY };
