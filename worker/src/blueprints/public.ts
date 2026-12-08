// Port of ichemc/public.py: public pages, search, published downloads, media, certificate verification, help.
import { PDFDocument } from "pdf-lib";
import { abort, APP_VERSION, Ctx, route, sendFile } from "../core/app";
import { nowIso } from "../core/util";
import { ALLOWED_EXT, FALLBACK } from "../services/assets";
import { canRead, readBytes, sendFileRow } from "../services/files";
import * as pdfs from "../services/pdfs";

export const HELP_ROLES = ["visitor", "participant", "author", "reviewer", "editor", "admin"];
const plen = (s: string) => [...s].length;
const pslice = (s: string, n: number) => [...s].slice(0, n).join("");

async function eventOr404(c: Ctx, slug: string) {
  const e = await c.q1("SELECT * FROM events WHERE slug = ? AND published = 1", [slug]);
  if (!e) abort(404);
  return e;
}

/** authors_of(sub_id) for templates: one query for every submission picked by `subSql` (avoids N+1 / bind limits). */
export async function authorsOf(c: Ctx, subSql: string, args: any[]) {
  const m = new Map<number, string[]>();
  for (const r of await c.q(`SELECT submission_id, name FROM submission_authors WHERE submission_id IN (${subSql}) ORDER BY sort_order`, args))
    (m.get(r.submission_id) || m.set(r.submission_id, []).get(r.submission_id)!).push(r.name);
  return (sid: any) => (m.get(sid) || []).join(", ");
}

export function pdfResponse(data: Uint8Array, name: string) {
  return new Response(data, { headers: { "Content-Type": "application/pdf", "Content-Disposition": `inline; filename="${name}"` } });
}

route("public.home", async (c) => {
  const now = nowIso();
  const [news, events, articles, journals, sponsors] = await c.batch([
    ["SELECT * FROM announcements WHERE published = 1 ORDER BY published_at DESC LIMIT 4", []],
    ["SELECT * FROM events WHERE published = 1 AND archived = 0 AND end_at >= ? ORDER BY start_at LIMIT 3", [now]],
    [`SELECT a.*, COALESCE(i.publication_year, 0) AS yr FROM articles a LEFT JOIN issues i ON i.id = a.issue_id LEFT JOIN journals j ON j.id = i.journal_id
      WHERE a.state = 'published' AND (a.event_id IS NOT NULL OR (i.state = 'published' AND j.published = 1)) ORDER BY a.publication_date DESC, a.id DESC LIMIT 4`, []],
    ["SELECT * FROM journals WHERE published = 1 ORDER BY id", []],
    ["SELECT * FROM sponsors WHERE active = 1 ORDER BY id LIMIT 6", []],
  ]);
  return c.render("home.html", { news: news.results, events: events.results, articles: articles.results, journals: journals.results, sponsors: sponsors.results });
});

async function page(c: Ctx, slug: string) {
  const p = await c.q1("SELECT * FROM pages WHERE slug = ? AND published = 1", [slug]);
  if (!p) abort(404);
  return c.render("page.html", { p });
}
route("public.about", (c) => page(c, "about"));
route("public.page", (c, p) => page(c, p.slug));

route("public.news", async (c) => c.render("news.html", { items: await c.q("SELECT * FROM announcements WHERE published = 1 ORDER BY published_at DESC") }));

route("public.news_item", async (c, p) => {
  const n = await c.q1("SELECT * FROM announcements WHERE id = ? AND published = 1", [p.nid]);
  if (!n) abort(404);
  return c.render("news_item.html", { n });
});

route("public.contact", async (c) => {
  const f = c.form, errors: Record<string, string> = {};
  if (c.method === "POST") {
    const [name, email, subj, msg] = ["name", "email", "subject", "message"].map((k) => String(f.get(k, "")).trim());
    if (!(2 <= plen(name) && plen(name) <= 80)) errors.name = "Enter your name (2-80 characters).";
    if (!/^[^@\s]{1,64}@[^@\s]+\.[^@\s]{2,}$/u.test(email) || plen(email) > 120) errors.email = "Enter a valid email address.";
    if (!(3 <= plen(subj) && plen(subj) <= 120)) errors.subject = "Subject must be 3 to 120 characters.";
    if (!(10 <= plen(msg) && plen(msg) <= 2000)) errors.message = "Message must be 10 to 2000 characters.";
    if (!Object.keys(errors).length) {
      const eid = (await c.ex("INSERT INTO enquiries (name, email, subject, message, created_at) VALUES (?,?,?,?,?)", [name, email, subj, msg, nowIso()])).lastrowid;
      await c.audit("enquiry.create", "enquiry", eid, "ok", "", null);
      return c.render("contact.html", { done: true, errors: {}, f: {} });
    }
  }
  return c.render("contact.html", { done: false, errors, f }, Object.keys(errors).length ? 400 : 200);
});

// ---------- conferences ----------
route("public.conferences", async (c) => {
  const now = nowIso();
  const [up, past] = await c.batch([
    ["SELECT * FROM events WHERE published = 1 AND archived = 0 AND end_at >= ? ORDER BY start_at", [now]],
    ["SELECT COUNT(*) AS n FROM events WHERE published = 1 AND (archived = 1 OR end_at < ?)", [now]],
  ]);
  return c.render("conferences.html", { upcoming: up.results, past_n: (past.results[0] as any).n });
});

route("public.conference_archive", async (c) => {
  const rows = await c.q(`SELECT e.*, (SELECT COUNT(*) FROM articles a WHERE a.event_id = e.id AND a.state = 'published') AS n_articles
                FROM events e WHERE e.published = 1 AND (e.archived = 1 OR e.end_at < ?) ORDER BY e.start_at DESC`, [nowIso()]);
  return c.render("archive.html", { events: rows });
});

route("public.conference", async (c, p) => {
  const e = await eventOr404(c, p.slug);
  const [tracks, fees, sponsors, speakers, na] = await c.batch([
    ["SELECT * FROM tracks WHERE event_id = ? ORDER BY name", [e.id]],
    ["SELECT * FROM fee_categories WHERE event_id = ? AND active = 1 ORDER BY amount_minor", [e.id]],
    ["SELECT s.*, es.tier FROM sponsors s JOIN event_sponsors es ON es.sponsor_id = s.id WHERE es.event_id = ? AND s.active = 1 ORDER BY es.sort_order", [e.id]],
    ["SELECT p.* FROM people p JOIN event_people ep ON ep.person_id = p.id WHERE ep.event_id = ? AND ep.kind = 'speaker' AND p.active = 1 ORDER BY ep.sort_order LIMIT 4", [e.id]],
    ["SELECT COUNT(*) AS n FROM articles WHERE event_id = ? AND state = 'published'", [e.id]],
  ]);
  return c.render("conference.html", {
    e, tracks: tracks.results, fees: fees.results, sponsors: sponsors.results, speakers: speakers.results, n_articles: (na.results[0] as any).n,
    my_reg: c.user ? await c.q1("SELECT id FROM registrations WHERE event_id = ? AND user_id = ?", [e.id, c.user.id]) : null, now: nowIso(),
  });
});

async function programmeData(c: Ctx, e: any): Promise<[any[], Map<number, any[]>]> {
  const [s, x] = await c.batch([
    ["SELECT * FROM sessions WHERE event_id = ? ORDER BY start_at", [e.id]],
    [`SELECT ps.*, p.name AS person_name FROM presentation_slots ps JOIN sessions se ON se.id = ps.session_id LEFT JOIN people p ON p.id = ps.person_id
      WHERE se.event_id = ? ORDER BY ps.start_at`, [e.id]],
  ]);
  const slots = new Map<number, any[]>();
  for (const r of x.results as any[]) (slots.get(r.session_id) || slots.set(r.session_id, []).get(r.session_id)!).push(r);
  return [s.results as any[], slots];
}

route("public.programme", async (c, p) => {
  const e = await eventOr404(c, p.slug);
  const [sessions, slots] = await programmeData(c, e);
  return c.render("programme.html", { e, sessions, slots: Object.fromEntries(slots) });
});

route("public.programme_pdf", async (c, p) => {
  const e = await eventOr404(c, p.slug);
  const [sessions, slots] = await programmeData(c, e);
  return pdfResponse(await pdfs.programme(c, e, sessions, slots), `programme-${p.slug}.pdf`);
});

route("public.people", async (c, p) => {
  const e = await eventOr404(c, p.slug);
  const rows = await c.q(`SELECT p.*, ep.kind, ep.committee_name FROM event_people ep JOIN people p ON p.id = ep.person_id
                WHERE ep.event_id = ? AND p.active = 1 ORDER BY ep.kind, ep.committee_name, ep.sort_order`, [e.id]);
  const groups: Record<string, any[]> = {};
  for (const r of rows) {
    const key = ({ speaker: "Speakers", organiser: "Organising committee" } as Record<string, string>)[r.kind] ?? (r.committee_name || "Technical committee");
    (groups[key] ||= []).push(r);
  }
  return c.render("people.html", { e, groups });
});

route("public.guidelines", async (c, p) => {
  const e = await eventOr404(c, p.slug);
  const gl = await c.q("SELECT * FROM guidelines WHERE published = 1 AND (event_id = ? OR (event_id IS NULL AND journal_id IS NULL)) ORDER BY id DESC", [e.id]);
  return c.render("guidelines.html", { e, gl });
});

// ---------- journals / articles ----------
route("public.journals", async (c) => c.render("journals.html", {
  items: await c.q(`SELECT j.*, (SELECT COUNT(*) FROM issues i WHERE i.journal_id = j.id AND i.state = 'published') AS n_issues
                    FROM journals j WHERE j.published = 1 ORDER BY j.id`),
}));

route("public.journal", async (c, p) => {
  const j = await c.q1("SELECT * FROM journals WHERE slug = ? AND published = 1", [p.slug]);
  if (!j) abort(404);
  const [issues, board, gl, services] = await c.batch([
    ["SELECT * FROM issues WHERE journal_id = ? AND state = 'published' ORDER BY publication_year DESC, volume DESC, number DESC", [j.id]],
    ["SELECT p.name, p.affiliation, jb.position FROM journal_board jb JOIN people p ON p.id = jb.person_id WHERE jb.journal_id = ? ORDER BY jb.sort_order", [j.id]],
    ["SELECT * FROM guidelines WHERE journal_id = ? AND published = 1 ORDER BY id DESC", [j.id]],
    ["SELECT * FROM external_services WHERE enabled = 1 ORDER BY id", []],
  ]);
  return c.render("journal.html", { j, issues: issues.results, board: board.results, gl: gl.results, services: services.results });
});

route("public.issue", async (c, p) => {
  const i = await c.q1("SELECT i.*, j.title AS jtitle, j.slug AS jslug FROM issues i JOIN journals j ON j.id = i.journal_id WHERE i.id = ? AND i.state = 'published' AND j.published = 1", [p.iid]);
  if (!i) abort(404);
  const arts = await c.q("SELECT * FROM articles WHERE issue_id = ? AND state = 'published' ORDER BY id", [p.iid]);
  const authors = await authorsOf(c, "SELECT submission_id FROM articles WHERE issue_id = ? AND state = 'published'", [p.iid]);
  return c.render("issue.html", { i, arts, authors });
});

async function article(c: Ctx, slug: string) {
  const a = await c.q1(`SELECT a.*, i.volume, i.number, i.publication_year, i.id AS iid, j.title AS jtitle, j.slug AS jslug, e.title AS etitle, e.slug AS eslug, e.id AS eid
              FROM articles a LEFT JOIN issues i ON i.id = a.issue_id LEFT JOIN journals j ON j.id = i.journal_id LEFT JOIN events e ON e.id = a.event_id
              WHERE a.slug = ? AND a.state = 'published' AND (a.event_id IS NOT NULL OR (i.state = 'published' AND j.published = 1))`, [slug]);
  if (!a) abort(404);
  return a;
}

route("public.article", async (c, p) => {
  const a = await article(c, p.slug);
  const [auth, doi] = await c.batch([
    ["SELECT * FROM submission_authors WHERE submission_id = ? ORDER BY sort_order", [a.submission_id]],
    ["SELECT * FROM doi_records WHERE article_id = ?", [a.id]],
  ]);
  return c.render("article.html", { a, authors: auth.results, doi: doi.results[0] ?? null });
});

route("public.article_pdf", async (c, p) => {
  const a = await article(c, p.slug);
  if (!a.approved_file_id) abort(404);
  return sendFileRow(c, await c.q1("SELECT * FROM files WHERE id = ?", [a.approved_file_id]));
});

const like = (t: string) => "%" + t.replace(/\\/g, "\\\\").replace(/%/g, "\\%").replace(/_/g, "\\_") + "%";

route("public.search", async (c) => {
  const a = c.args;
  const [title, author, kw, year] = ["title", "author", "keyword", "year"].map((k) => pslice(String(a.get(k, "")).trim(), 100));
  const sql = [`SELECT a.*, COALESCE(i.publication_year, CAST(substr(a.publication_date,1,4) AS INTEGER)) AS yr,
              (SELECT GROUP_CONCAT(name, ', ') FROM (SELECT name FROM submission_authors WHERE submission_id = a.submission_id ORDER BY sort_order)) AS authors
              FROM articles a LEFT JOIN issues i ON i.id = a.issue_id LEFT JOIN journals j ON j.id = i.journal_id
              WHERE a.state = 'published' AND (a.event_id IS NOT NULL OR (i.state = 'published' AND j.published = 1))`];
  const args: any[] = [];
  if (title) { sql.push("AND a.title LIKE ? ESCAPE '\\'"); args.push(like(title)); }
  if (kw) { sql.push("AND (a.keywords LIKE ? ESCAPE '\\' OR a.abstract LIKE ? ESCAPE '\\')"); args.push(like(kw), like(kw)); }
  if (author) { sql.push("AND EXISTS (SELECT 1 FROM submission_authors sa WHERE sa.submission_id = a.submission_id AND sa.name LIKE ? ESCAPE '\\')"); args.push(like(author)); }
  const yearOk = /^\d+$/.test(year);
  if (yearOk) { sql.push("AND COALESCE(i.publication_year, CAST(substr(a.publication_date,1,4) AS INTEGER)) = ?"); args.push(Number(year)); }
  const rows = await c.q(sql.join(" ") + " ORDER BY a.publication_date DESC, a.id DESC LIMIT 100", args);
  return c.render("search.html", { rows, f: a, filtered: !!(title || author || kw || year), bad_year: !!year && !yearOk });
});

route("public.proceedings", async (c, p) => {
  const e = await c.q1("SELECT * FROM events WHERE id = ? AND published = 1", [p.eid]);
  if (!e) abort(404);
  const rows = await c.q("SELECT * FROM articles WHERE event_id = ? AND state = 'published' ORDER BY id", [p.eid]);
  const authors = await authorsOf(c, "SELECT submission_id FROM articles WHERE event_id = ? AND state = 'published'", [p.eid]);
  return c.render("proceedings.html", { e, rows, authors });
});

route("public.proceedings_pdf", async (c, p) => {
  const e = await c.q1("SELECT * FROM events WHERE id = ? AND published = 1", [p.eid]);
  if (!e) abort(404);
  const [rs, fs] = await c.batch([
    [`SELECT a.*, s.kind, d.local_identifier AS doi FROM articles a JOIN submissions s ON s.id = a.submission_id LEFT JOIN doi_records d ON d.article_id = a.id
      WHERE a.event_id = ? AND a.state = 'published' ORDER BY a.id`, [p.eid]],
    ["SELECT * FROM files WHERE id IN (SELECT approved_file_id FROM articles WHERE event_id = ? AND state = 'published')", [p.eid]],
  ]);
  const rows = rs.results as any[];
  const files = new Map((fs.results as any[]).map((f) => [f.id, f]));
  const authors = await authorsOf(c, "SELECT submission_id FROM articles WHERE event_id = ? AND state = 'published'", [p.eid]);
  const items = rows.map((r) => ({ title: r.title, abstract: r.abstract, keywords: r.keywords, authors: authors(r.submission_id), doi: r.doi }));
  const out = await PDFDocument.create();
  const append = async (bytes: Uint8Array) => {
    const src = await PDFDocument.load(bytes);
    for (const pg of await out.copyPages(src, src.getPageIndices())) out.addPage(pg);
  };
  await append(await pdfs.proceedingsFront(c, e, items));
  for (const r of rows) {
    if (r.kind === "full_paper" && r.approved_file_id) {
      try { await append(await readBytes(c, files.get(r.approved_file_id))); }
      catch { continue; } // unreadable member PDF is skipped; abstract is still in the front matter
    }
  }
  return pdfResponse(await out.save(), `proceedings-${e.slug}.pdf`);
});

// ---------- files / media ----------
route("public.file_download", async (c, p) => {
  const f = await c.q1("SELECT * FROM files WHERE id = ?", [p.fid]);
  if (!f || !(await canRead(c, f))) abort(404);
  return sendFileRow(c, f);
});

const MEDIA_MIME: Record<string, string> = { ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp" };
/** werkzeug safe_join(base, rel): normalised relative path, or null if it could escape the base. */
function safeJoin(rel: string): string | null {
  if (!rel || rel.includes("\\") || rel.includes("\0") || rel.startsWith("/")) return null;
  const parts: string[] = [];
  for (const s of rel.split("/")) {
    if (s === "" || s === ".") continue;
    if (s === "..") return null;
    parts.push(s);
  }
  return parts.length ? parts.join("/") : null;
}
function suffix(rel: string) { // pathlib.Path(rel).suffix
  const name = rel.split("/").pop() || "";
  const i = name.lastIndexOf(".");
  return i > 0 && i < name.length - 1 ? name.slice(i).toLowerCase() : "";
}

// Images are copied by tools/build.mjs into the static assets under /_media/. Hosted originals are pre-downscaled
// by tools/web_media.py with Flask's _web_copy() rules, so no resizing happens here.
route("public.media", async (c, p) => {
  const rel = safeJoin(p.rel), ext = suffix(p.rel);
  if (!rel || !ALLOWED_EXT.has(ext)) abort(404);
  const r = await c.env.ASSETS.fetch(new Request(new URL("/_media/" + rel.split("/").map(encodeURIComponent).join("/"), c.url)));
  if (r.status !== 200) return c.redirect(FALLBACK);
  return sendFile(r.body!, { mimetype: MEDIA_MIME[ext], maxAge: 3600 });
});

// ---------- verification, connections, help, health ----------
route("public.verify_certificate", async (c, p) => {
  const code = pslice(p.code, 40);
  const cert = await c.q1(`SELECT c.*, u.display_name, e.title AS etitle FROM certificates c JOIN registrations r ON r.id = c.registration_id
              JOIN users u ON u.id = r.user_id JOIN events e ON e.id = r.event_id WHERE c.verification_code = ?`, [code]);
  return c.render("verify.html", { c: cert, code }, cert ? 200 : 404);
});

route("public.connections", async (c) => {
  const [runs, services] = await c.batch([
    ["SELECT r.*, s.label FROM integration_runs r JOIN external_services s ON s.id = r.service_id ORDER BY r.id DESC LIMIT 5", []],
    ["SELECT * FROM external_services WHERE enabled = 1 ORDER BY id", []],
  ]);
  return c.render("connections.html", { services: services.results, runs: runs.results });
});

route("public.help_page", async (c, p) => {
  const role = p.role ?? null;
  if (role !== null && !HELP_ROLES.includes(role)) abort(404);
  return c.render("help.html", { role, roles: HELP_ROLES });
});

route("public.healthz", async (c) => {
  let ok: boolean;
  try { await c.q1("SELECT 1"); ok = true; } catch { ok = false; }
  return c.jsonify({ status: ok ? "ok" : "error", version: APP_VERSION }, ok ? 200 : 503);
});
