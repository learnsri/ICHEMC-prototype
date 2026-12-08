// Port of ichemc/publishing.py: submissions, peer review, revisions, decisions, publication, local DOI simulation.
// D1 has no interactive transactions: every Flask get_db().rollback() site either validates before writing, or groups its
// writes in one atomic c.batch() and removes uploaded files (deleteStored) if that batch fails, so no partial rows/files remain.
import { abort, Ctx, Multi, route, urlFor } from "../core/app";
import { rolesRequired } from "../core/auth";
import { addDays, isDigit, iso, localInputToUtc, nowIso, slugify, utcnow } from "../core/util";
import { deleteStored, saveBytes, saveUpload, UploadError } from "../services/files";
import { genericPaper } from "../services/pdfs";
import { EMAIL_RE, pcut, plen } from "./auth";

const MAX_AUTHORS = 5, MAX_SUPPORT = 3;
type Stmt = [string, any[]];

class Flow extends Error {}

async function mySub(c: Ctx, sid: number) {
  const s = await c.q1("SELECT * FROM submissions WHERE id = ? AND owner_id = ?", [sid, c.user.id]);
  if (!s) abort(404);
  return s;
}

async function targetOf(c: Ctx, s: any) {
  if (s.event_id) {
    const e = await c.q1("SELECT * FROM events WHERE id = ?", [s.event_id]);
    return { kind: "event", id: e.id, title: e.title, row: e };
  }
  const j = await c.q1("SELECT * FROM journals WHERE id = ?", [s.journal_id]);
  return { kind: "journal", id: j.id, title: j.title, row: j };
}

/** One INSERT ... SELECT instead of a notify() per staff member (same rows, same order). */
async function staffNotify(c: Ctx, subject: string, body: string) {
  await c.ex(`INSERT INTO notifications (user_id, enquiry_id, kind, subject, body, created_at, dedupe_key)
    SELECT id, NULL, 'submission', ?, ?, ?, NULL FROM (SELECT DISTINCT u.id FROM users u JOIN user_roles r ON r.user_id = u.id WHERE r.role IN ('editor','admin') AND u.active = 1)`,
    [subject, body, nowIso()]);
}

interface Author { name: string; email: string; affiliation: string; corr: boolean }
function readAuthors(f: Multi): [Author[], Record<string, string>] {
  const out: Author[] = [], errors: Record<string, string> = {};
  for (let i = 0; i < MAX_AUTHORS; i++) {
    const name = f.get(`author_name_${i}`, "").trim(), email = f.get(`author_email_${i}`, "").trim();
    if (!name && !email) continue;
    if (!(plen(name) >= 2 && plen(name) <= 80) || !EMAIL_RE.test(email)) errors.authors = "Each author needs a name (2-80 chars) and a valid email.";
    out.push({ name, email, affiliation: pcut(f.get(`author_aff_${i}`, "").trim(), 120), corr: f.get("corresponding") === String(i) });
  }
  if (!out.length) errors.authors = "Add at least one author.";
  return [out, errors];
}

function readMeta(f: Multi, errors: Record<string, string>): [string, string, string] {
  const title = f.get("title", "").trim(), abstract = f.get("abstract", "").trim(), kw = f.get("keywords", "").trim();
  if (!(plen(title) >= 5 && plen(title) <= 200)) errors.title = "Title must be 5 to 200 characters.";
  if (!(plen(abstract) >= 30 && plen(abstract) <= 3000)) errors.abstract = "Abstract must be 30 to 3000 characters.";
  if (!(plen(kw) >= 2 && plen(kw) <= 200)) errors.keywords = "Add keywords (comma separated).";
  return [title, abstract, kw];
}

/** Validate+store uploads; on any failure remove files already stored (object + row). Returns [mainId, supportIds]. */
async function saveFiles(c: Ctx, needMain: boolean): Promise<[number | null, number[]]> {
  const main = c.file("manuscript"), extra = c.files.get("supporting") || [];
  const saved: number[] = [];
  try {
    let mid: number | null = null;
    if (main && main.name) { mid = await saveUpload(c, main, "manuscript", c.user.id, ["pdf"]); saved.push(mid); }
    else if (needMain) throw new UploadError("A PDF manuscript is required for a full paper.");
    const extras = extra.filter((x) => x && x.name).slice(0, MAX_SUPPORT + 1);
    if (extras.length > MAX_SUPPORT) throw new UploadError(`At most ${MAX_SUPPORT} supporting files are allowed.`);
    const sids: number[] = [];
    for (const x of extras) { const id = await saveUpload(c, x, "supporting", c.user.id, ["pdf", "png", "jpg", "jpeg"]); sids.push(id); saved.push(id); }
    return [mid, sids];
  } catch (e) {
    await dropFiles(c, saved);
    throw e;
  }
}
async function dropFiles(c: Ctx, ids: (number | null)[]) {
  for (const id of ids) if (id) await deleteStored(c, id);
}

/** Run an atomic batch; if it fails, remove the files this request stored, then re-raise (Flask: request rollback). */
async function batchOrDrop(c: Ctx, stmts: Stmt[], files: (number | null)[]) {
  try { return await c.batch(stmts); } catch (e) { await dropFiles(c, files); throw e; }
}

const corrFlag = (a: Author, i: number, all: Author[]) => Number(a.corr || (i === 0 && !all.some((x) => x.corr)));
/** INSERT submission_authors rows; sidSql is an integer literal or a subquery for a row created earlier in the same batch. */
const authorStmts = (sidSql: string, authors: Author[]): Stmt[] => authors.map((a, i) => [
  `INSERT INTO submission_authors (submission_id, user_id, name, email, affiliation, is_corresponding, sort_order)
   VALUES (${sidSql}, (SELECT id FROM users WHERE email = ?), ?, ?, ?, ?, ?)`, [a.email, a.name, a.email, a.affiliation, corrFlag(a, i, authors), i]]);

/** add_version as batch statements: new version number, supporting files, current_version_id. */
function versionStmts(sidSql: string, fileId: number | null, supportIds: number[], note: string, userId: number): Stmt[] {
  const vid = `(SELECT MAX(id) FROM manuscript_versions WHERE submission_id = ${sidSql})`;
  return [
    [`INSERT INTO manuscript_versions (submission_id, version_number, file_id, author_note, created_by, created_at)
      VALUES (${sidSql}, (SELECT COALESCE(MAX(version_number),0)+1 FROM manuscript_versions WHERE submission_id = ${sidSql}), ?, ?, ?, ?)`,
      [fileId, pcut(note, 1000), userId, nowIso()]],
    ...supportIds.map((s): Stmt => [`INSERT INTO supporting_files (submission_id, version_id, file_id) VALUES (${sidSql}, ${vid}, ?)`, [s]]),
    [`UPDATE submissions SET current_version_id = ${vid}, updated_at = ? WHERE id = ${sidSql}`, [nowIso()]],
  ];
}

async function deadlineInfo(c: Ctx, s: any) {
  if (!s.event_id) return null;
  const e = await c.q1("SELECT abstract_deadline, paper_deadline FROM events WHERE id = ?", [s.event_id]);
  return s.kind === "abstract" ? e.abstract_deadline : e.paper_deadline;
}

const hasErrors = (e: Record<string, string>) => Object.keys(e).length > 0;
const errMsg = (e: any) => { if (e instanceof Flow) return e.message; throw e; };

// ---------- author ----------
route("publishing.submissions", rolesRequired("author")(async (c) => {
  const rows = await c.q("SELECT s.*, (SELECT COUNT(*) FROM manuscript_versions v WHERE v.submission_id = s.id) AS nver FROM submissions s WHERE owner_id = ? ORDER BY id DESC", [c.user.id]);
  return c.render("submissions.html", { rows });
}));

route("publishing.submission_new", rolesRequired("author")(async (c) => {
  const eid = c.args.get("event") ?? c.form.get("event", ""), jid = c.args.get("journal") ?? c.form.get("journal", ""); // request.values
  const event = isDigit(eid) ? await c.q1("SELECT * FROM events WHERE id = ? AND published = 1 AND archived = 0", [eid]) : null;
  const journal = isDigit(jid) ? await c.q1("SELECT * FROM journals WHERE id = ? AND published = 1", [jid]) : null;
  if (!event && !journal) {
    return c.render("submission_picker.html", {
      events: await c.q("SELECT * FROM events WHERE published = 1 AND archived = 0 AND paper_deadline > ? ORDER BY start_at", [nowIso()]),
      journals: await c.q("SELECT * FROM journals WHERE published = 1"),
    });
  }
  const gl = await c.q("SELECT * FROM guidelines WHERE published = 1 AND (event_id IS ? OR journal_id IS ?) ORDER BY id DESC", [event ? event.id : null, journal ? journal.id : null]);
  const tracks = event ? await c.q("SELECT * FROM tracks WHERE event_id = ?", [event.id]) : [];
  const f = c.form, errors: Record<string, string> = {};
  if (c.method === "POST") {
    const [title, abstract, kw] = readMeta(f, errors);
    const [authors, aerr] = readAuthors(f);
    Object.assign(errors, aerr);
    const kind = event ? f.get("kind", "full_paper") : "full_paper";
    if (!["abstract", "full_paper"].includes(kind)) errors.kind = "Choose a submission type.";
    const track = f.get("track_id", "");
    if (event && tracks.length && !tracks.some((t) => String(t.id) === track)) errors.track_id = "Choose a track for this event.";
    let mid: number | null = null, sids: number[] = [];
    if (!hasErrors(errors)) {
      try { [mid, sids] = await saveFiles(c, false); }
      catch (e) { if (!(e instanceof UploadError)) throw e; errors.manuscript = e.message; }
    }
    if (!hasErrors(errors)) {
      const t = nowIso(), uid = c.user.id;
      const SID = "(SELECT MAX(id) FROM submissions)"; // the row inserted first in this same atomic batch
      const res = await batchOrDrop(c, [
        [`INSERT INTO submissions (owner_id, event_id, journal_id, track_id, kind, title, abstract, keywords, state, created_at, updated_at)
          VALUES (?,?,?,?,?,?,?,?, 'draft', ?, ?)`,
          [uid, event ? event.id : null, journal ? journal.id : null, event && tracks.length ? parseInt(track, 10) : null, kind, title, abstract, kw, t, t]],
        ...authorStmts(SID, authors),
        ...versionStmts(SID, mid, sids, f.get("author_note", ""), uid),
      ], [mid, ...sids]);
      const sid = Number(res[0].meta.last_row_id);
      await c.audit("submission.create", "submission", sid, "ok", kind);
      c.flash("Draft saved. Review it, then submit when ready.", "success");
      return c.redirect(urlFor("publishing.submission", { sid }));
    }
  }
  return c.render("submission_form.html", { event, journal, gl, tracks, errors, f, edit: null, me: c.user }, hasErrors(errors) ? 400 : 200);
}));

route("publishing.submission", rolesRequired("author")(async (c, p) => {
  const sid = p.sid;
  const s = await mySub(c, sid);
  const versions = await c.q("SELECT v.*, f.original_name, f.id AS fid FROM manuscript_versions v LEFT JOIN files f ON f.id = v.file_id WHERE v.submission_id = ? ORDER BY v.version_number", [sid]);
  const decisions = await c.q("SELECT d.*, v.version_number FROM decisions d JOIN manuscript_versions v ON v.id = d.version_id WHERE d.submission_id = ? ORDER BY d.id", [sid]);
  // author-safe projection: no reviewer identity, no editor_note column selected
  const reviews = await c.q(`SELECT rv.rating, rv.recommendation, rv.author_feedback, rv.submitted_at, v.version_number FROM reviews rv
    JOIN review_assignments ra ON ra.id = rv.assignment_id JOIN manuscript_versions v ON v.id = ra.version_id
    WHERE ra.submission_id = ? ORDER BY v.version_number, rv.id`, [sid]);
  return c.render("submission.html", {
    s, t: await targetOf(c, s), versions, decisions, reviews, deadline: await deadlineInfo(c, s), now: nowIso(),
    authors: await c.q("SELECT * FROM submission_authors WHERE submission_id = ? ORDER BY sort_order", [sid]),
    article: await c.q1(`SELECT a.slug, (a.event_id IS NOT NULL OR i.state = 'published') AS public FROM articles a LEFT JOIN issues i ON i.id = a.issue_id
      WHERE a.submission_id = ? AND a.state = 'published'`, [sid]),
  });
}));

route("publishing.submission_edit", rolesRequired("author")(async (c, p) => {
  const sid = p.sid;
  const s = await mySub(c, sid);
  if (s.state !== "draft") abort(409);
  const t = await targetOf(c, s);
  let f: any = c.form;
  const errors: Record<string, string> = {};
  if (c.method === "POST") {
    const [title, abstract, kw] = readMeta(c.form, errors);
    const [authors, aerr] = readAuthors(c.form);
    Object.assign(errors, aerr);
    let mid: number | null = null, sids: number[] = [];
    if (!hasErrors(errors)) {
      try { [mid, sids] = await saveFiles(c, false); }
      catch (e) { if (!(e instanceof UploadError)) throw e; errors.manuscript = e.message; }
    }
    if (!hasErrors(errors)) {
      const S = String(Number(sid));
      const stmts: Stmt[] = [
        ["UPDATE submissions SET title = ?, abstract = ?, keywords = ?, updated_at = ? WHERE id = ?", [title, abstract, kw, nowIso(), sid]],
        ["DELETE FROM submission_authors WHERE submission_id = ?", [sid]],
        ...authorStmts(S, authors),
      ];
      // draft only: replace file on the draft version rather than adding history
      if (mid) stmts.push(["UPDATE manuscript_versions SET file_id = ? WHERE id = ?", [mid, s.current_version_id]]);
      for (const x of sids) stmts.push(["INSERT INTO supporting_files (submission_id, version_id, file_id) VALUES (?,?,?)", [sid, s.current_version_id, x]]);
      await batchOrDrop(c, stmts, [mid, ...sids]);
      await c.audit("submission.edit", "submission", sid);
      c.flash("Draft updated.", "success");
      return c.redirect(urlFor("publishing.submission", { sid }));
    }
  }
  if (c.method === "GET") {
    const auths = await c.q("SELECT * FROM submission_authors WHERE submission_id = ? ORDER BY sort_order", [sid]);
    const ci = auths.findIndex((a) => a.is_corresponding);
    f = { title: s.title, abstract: s.abstract, keywords: s.keywords, corresponding: String(ci < 0 ? 0 : ci) };
    auths.forEach((a, i) => Object.assign(f, { [`author_name_${i}`]: a.name, [`author_email_${i}`]: a.email, [`author_aff_${i}`]: a.affiliation }));
  }
  return c.render("submission_form.html", {
    event: t.kind === "event" ? t.row : null, journal: t.kind === "journal" ? t.row : null,
    gl: [], tracks: [], errors, f, edit: s, me: c.user,
  }, hasErrors(errors) ? 400 : 200);
}));

route("publishing.submission_submit", rolesRequired("author")(async (c, p) => {
  const sid = p.sid;
  const s = await mySub(c, sid);
  try {
    // all checks run before any write, so a Flow needs no rollback
    if (s.state !== "draft") throw new Flow("Only a draft can be submitted.");
    const v = await c.q1("SELECT * FROM manuscript_versions WHERE id = ?", [s.current_version_id]);
    if (s.kind === "full_paper" && !v.file_id) throw new Flow("Upload the PDF manuscript before submitting.");
    if (!(await c.q1("SELECT 1 FROM submission_authors WHERE submission_id = ?", [sid]))) throw new Flow("Add at least one author.");
    const dl = await deadlineInfo(c, s);
    if (dl && dl < nowIso()) throw new Flow("The submission deadline for this event has passed.");
    await c.ex("UPDATE submissions SET state = 'submitted', submitted_at = ?, updated_at = ? WHERE id = ?", [nowIso(), nowIso(), sid]);
    await c.audit("submission.submit", "submission", sid);
    await staffNotify(c, "New submission awaiting editor", `“${s.title}” was submitted. Open /editor/submissions/${sid}.`);
    await c.notify(c.user.id, "submission", "Submission received", `“${s.title}” is submitted and now frozen until an editor responds.`);
    c.flash("Submitted. Your manuscript is now frozen for editorial review.", "success");
  } catch (e) {
    c.flash(errMsg(e), "error");
  }
  return c.redirect(urlFor("publishing.submission", { sid }));
}));

route("publishing.submission_revise", rolesRequired("author")(async (c, p) => {
  const sid = p.sid;
  const s = await mySub(c, sid);
  if (s.state !== "revision_requested") abort(409);
  let f: any = c.form;
  const errors: Record<string, string> = {};
  if (c.method === "POST") {
    const [title, abstract, kw] = readMeta(c.form, errors);
    let mid: number | null = null, sids: number[] = [];
    if (!hasErrors(errors)) {
      try { [mid, sids] = await saveFiles(c, s.kind === "full_paper"); }
      catch (e) { if (!(e instanceof UploadError)) throw e; errors.manuscript = e.message; }
    }
    if (!hasErrors(errors)) {
      const S = String(Number(sid));
      await batchOrDrop(c, [
        ["UPDATE submissions SET title = ?, abstract = ?, keywords = ?, state = 'revised', updated_at = ? WHERE id = ?", [title, abstract, kw, nowIso(), sid]],
        ...versionStmts(S, mid, sids, c.form.get("author_note", ""), c.user.id), // new immutable version; history kept
      ], [mid, ...sids]);
      await c.audit("submission.revise", "submission", sid);
      await staffNotify(c, "Revised manuscript received", `A new version of “${title}” awaits re-review at /editor/submissions/${sid}.`);
      c.flash("Revision uploaded as a new version.", "success");
      return c.redirect(urlFor("publishing.submission", { sid }));
    }
  }
  if (c.method === "GET") f = s;
  return c.render("revise.html", { s, errors, f }, hasErrors(errors) ? 400 : 200);
}));

// ---------- reviewer ----------
async function myAssignment(c: Ctx, aid: number) {
  const a = await c.q1(`SELECT ra.*, s.title, s.abstract, s.keywords, s.kind, v.version_number, v.file_id FROM review_assignments ra JOIN submissions s ON s.id = ra.submission_id
    JOIN manuscript_versions v ON v.id = ra.version_id WHERE ra.id = ? AND ra.reviewer_id = ?`, [aid, c.user.id]);
  if (!a) abort(404);
  return a;
}

route("publishing.reviews", rolesRequired("reviewer")(async (c) =>
  c.render("reviews.html", {
    rows: await c.q(`SELECT ra.*, s.title FROM review_assignments ra JOIN submissions s ON s.id = ra.submission_id
      WHERE ra.reviewer_id = ? ORDER BY ra.state = 'completed', ra.due_at`, [c.user.id]),
    now: nowIso(),
  })));

route("publishing.review", rolesRequired("reviewer")(async (c, p) => {
  const aid = p.aid;
  const a = await myAssignment(c, aid); // authors and owner are deliberately never loaded here
  const support = await c.q("SELECT f.id, f.original_name FROM supporting_files sf JOIN files f ON f.id = sf.file_id WHERE sf.version_id = ?", [a.version_id]);
  const done = await c.q1("SELECT * FROM reviews WHERE assignment_id = ?", [aid]);
  return c.render("review.html", { a, support, done, now: nowIso() });
}));

route("publishing.review_action", rolesRequired("reviewer")(async (c, p) => {
  const aid = p.aid, action = p.action;
  const a = await myAssignment(c, aid);
  const back = c.redirect(urlFor("publishing.review", { aid }));
  try {
    if (action === "accept" || action === "decline") {
      // conditional UPDATE: zero rows changed means nothing was written, so the Flow needs no rollback
      const n = (await c.ex("UPDATE review_assignments SET state = ? WHERE id = ? AND state = 'invited'", [action === "accept" ? "accepted" : "declined", aid])).changes;
      if (n !== 1) throw new Flow("This invitation has already been answered.");
      await c.audit("review." + action, "assignment", aid);
      await staffNotify(c, `Reviewer ${action}ed invitation`, `Assignment #${aid} for submission #${a.submission_id} was ${action}ed.`);
      c.flash("Invitation " + action + "ed.", "success");
    } else if (action === "submit") {
      const f = c.form;
      if (a.state !== "accepted") throw new Flow("Accept the invitation before submitting a review.");
      if (a.due_at < nowIso()) throw new Flow("The review deadline has passed. Ask the editor for an extension.");
      const rating = f.get("rating", "");
      if (!(isDigit(rating) && Number(rating) >= 1 && Number(rating) <= 5) || !["accept", "revise", "reject"].includes(f.get("recommendation")))
        throw new Flow("Give a rating from 1 to 5 and a recommendation.");
      const fb = f.get("author_feedback", "").trim(), note = f.get("editor_note", "").trim();
      if (!(plen(fb) >= 10 && plen(fb) <= 4000) || plen(note) > 2000) throw new Flow("Feedback for the author must be 10 to 4000 characters.");
      await c.batch([
        ["INSERT INTO reviews (assignment_id, rating, recommendation, author_feedback, editor_note, submitted_at) VALUES (?,?,?,?,?,?)",
          [aid, Number(rating), f.get("recommendation"), fb, note, nowIso()]],
        ["UPDATE review_assignments SET state = 'completed' WHERE id = ?", [aid]],
      ]);
      await c.audit("review.submit", "assignment", aid);
      await staffNotify(c, "Review submitted", `A review for submission #${a.submission_id} is ready at /editor/submissions/${a.submission_id}.`);
      c.flash("Review submitted. It can no longer be edited.", "success");
    } else abort(404);
  } catch (e) {
    c.flash(errMsg(e), "error");
  }
  return back;
}));

// ---------- editor ----------
async function subOr404(c: Ctx, sid: number) {
  const s = await c.q1("SELECT s.*, u.display_name AS owner_name FROM submissions s JOIN users u ON u.id = s.owner_id WHERE s.id = ? AND s.state != 'draft'", [sid]);
  if (!s) abort(404);
  return s;
}
const ART_SQL = "SELECT a.*, (a.event_id IS NOT NULL OR i.state = 'published') AS public FROM articles a LEFT JOIN issues i ON i.id = a.issue_id WHERE a.submission_id = ?";

route("publishing.editor_queue", rolesRequired("editor", "admin")(async (c) => {
  const st = c.args.get("state", ""), tgt = c.args.get("target", "");
  const sql = ["SELECT s.*, e.title AS etitle, j.title AS jtitle FROM submissions s LEFT JOIN events e ON e.id = s.event_id LEFT JOIN journals j ON j.id = s.journal_id WHERE s.state != 'draft'"];
  const args: any[] = [];
  if (st) { sql.push("AND s.state = ?"); args.push(st); }
  if (["e:", "j:"].includes(tgt.slice(0, 2)) && isDigit(tgt.slice(2))) {
    sql.push("AND s." + (tgt[0] === "e" ? "event_id" : "journal_id") + " = ?"); args.push(parseInt(tgt.slice(2), 10));
  }
  const rows = await c.q(sql.join(" ") + " ORDER BY s.id DESC", args);
  return c.render("editor/queue.html", { rows, st, tgt, events: await c.q("SELECT id, title FROM events"), journals: await c.q("SELECT id, title FROM journals") });
}));

route("publishing.editor_submission", rolesRequired("editor", "admin")(async (c, p) => {
  const sid = p.sid;
  const s = await subOr404(c, sid);
  const cur = s.current_version_id;
  const assigns = await c.q(`SELECT ra.*, u.display_name AS reviewer_name, v.version_number, rv.rating, rv.recommendation, rv.author_feedback, rv.editor_note
    FROM review_assignments ra JOIN users u ON u.id = ra.reviewer_id JOIN manuscript_versions v ON v.id = ra.version_id
    LEFT JOIN reviews rv ON rv.assignment_id = ra.id WHERE ra.submission_id = ? ORDER BY ra.id`, [sid]);
  const authors = await c.q("SELECT * FROM submission_authors WHERE submission_id = ? ORDER BY sort_order", [sid]);
  const emails = new Set(authors.map((a) => String(a.email).toLowerCase()));
  // conflict filter: not the owner, not an author by email, not a linked author user (NOT EXISTS replaces the per-row query)
  const cand = (await c.q(`SELECT u.id, u.display_name, u.email FROM users u JOIN user_roles r ON r.user_id = u.id WHERE r.role = 'reviewer' AND u.active = 1
      AND NOT EXISTS (SELECT 1 FROM submission_authors sa WHERE sa.submission_id = ? AND sa.user_id = u.id) ORDER BY u.display_name`, [sid]))
    .filter((r) => !emails.has(String(r.email).toLowerCase()) && r.id !== s.owner_id);
  const t = await targetOf(c, s);
  const issues = s.journal_id ? await c.q("SELECT i.*, j.title AS jtitle FROM issues i JOIN journals j ON j.id = i.journal_id WHERE i.journal_id = ? ORDER BY i.publication_year DESC, i.volume DESC", [s.journal_id]) : [];
  const art = await c.q1(ART_SQL, [sid]);
  return c.render("editor/submission.html", {
    s, t, authors, assigns, cand, issues, art, now: nowIso(),
    versions: await c.q("SELECT v.*, f.original_name, f.id AS fid FROM manuscript_versions v LEFT JOIN files f ON f.id = v.file_id WHERE v.submission_id = ? ORDER BY v.version_number", [sid]),
    decisions: await c.q("SELECT d.*, u.display_name AS editor FROM decisions d JOIN users u ON u.id = d.editor_id WHERE d.submission_id = ? ORDER BY d.id", [sid]),
    doi: art ? await c.q1("SELECT * FROM doi_records WHERE article_id = ?", [art.id]) : null, cur,
  });
}));

async function conflicted(c: Ctx, s: any, reviewerId: number) {
  const r = await c.q1("SELECT email FROM users WHERE id = ?", [reviewerId]);
  if (!r) return true;
  return s.owner_id === reviewerId || (await c.q1("SELECT 1 FROM submission_authors WHERE submission_id = ? AND (user_id = ? OR lower(email) = lower(?))", [s.id, reviewerId, r.email])) !== null;
}

route("publishing.editor_assign", rolesRequired("editor", "admin")(async (c, p) => {
  const sid = p.sid;
  const s = await subOr404(c, sid);
  const f = c.form;
  try {
    const ridS = f.get("reviewer_id", "");
    if (!["submitted", "revised", "under_review"].includes(s.state)) throw new Flow("Reviewers can only be assigned to a submitted or revised manuscript under review.");
    if (!isDigit(ridS) || !(await c.q1("SELECT 1 FROM user_roles WHERE user_id = ? AND role = 'reviewer'", [ridS]))) throw new Flow("Choose a valid reviewer.");
    const rid = parseInt(ridS, 10);
    // Flask writes a 'denied' audit row here but its rollback() discards it, so no row is observable: none is written.
    if (await conflicted(c, s, rid)) throw new Flow("Conflict of interest: that reviewer is an author or the submitter.");
    let due: string;
    try { due = localInputToUtc(f.get("due_at", "")); } catch { throw new Flow("Enter a valid review deadline."); }
    if (!(nowIso() < due && due < iso(addDays(utcnow(), 366)))) throw new Flow("Review deadline must be in the future and within a year.");
    if (await c.q1("SELECT 1 FROM review_assignments WHERE version_id = ? AND reviewer_id = ?", [s.current_version_id, rid])) throw new Flow("That reviewer is already assigned to this version.");
    const res = await c.batch([
      ["INSERT INTO review_assignments (submission_id, version_id, reviewer_id, assigned_by, due_at, state, created_at) VALUES (?,?,?,?,?, 'invited', ?)",
        [sid, s.current_version_id, rid, c.user.id, due, nowIso()]],
      ["UPDATE submissions SET state = 'under_review', updated_at = ? WHERE id = ? AND state IN ('submitted','revised')", [nowIso(), sid]],
    ]);
    const aid = Number(res[0].meta.last_row_id);
    await c.audit("review.assign", "assignment", aid);
    await c.notify(rid, "review_request", "Review invitation", `You are invited to review “${s.title}”. Open /reviews/${aid} to accept or decline. Due ${due}.`);
    c.flash("Reviewer assigned and notified.", "success");
  } catch (e) {
    c.flash(errMsg(e), "error");
  }
  return c.redirect(urlFor("publishing.editor_submission", { sid }));
}));

route("publishing.editor_extend", rolesRequired("editor", "admin")(async (c, p) => {
  const sid = p.sid;
  await subOr404(c, sid);
  const a = await c.q1("SELECT * FROM review_assignments WHERE id = ? AND submission_id = ?", [c.form.get("assignment_id", 0), sid]);
  try {
    if (!a || ["completed", "declined"].includes(a.state)) throw new Flow("That assignment cannot be extended.");
    let due: string;
    try { due = localInputToUtc(c.form.get("due_at", "")); } catch { throw new Flow("Enter a valid deadline."); }
    if (due <= nowIso()) throw new Flow("New deadline must be in the future.");
    await c.ex("UPDATE review_assignments SET due_at = ? WHERE id = ?", [due, a.id]);
    await c.audit("review.extend", "assignment", a.id, "ok", due);
    await c.notify(a.reviewer_id, "review_request", "Review deadline extended", `The deadline for assignment #${a.id} is now ${due}.`);
    c.flash("Deadline extended.", "success");
  } catch (e) {
    c.flash(errMsg(e), "error");
  }
  return c.redirect(urlFor("publishing.editor_submission", { sid }));
}));

const DECISION_LABEL: Record<string, string> = { revision_requested: "revisions requested", accepted: "accepted", rejected: "rejected" };

route("publishing.editor_decision", rolesRequired("editor", "admin")(async (c, p) => {
  const sid = p.sid;
  const s = await subOr404(c, sid);
  const f = c.form;
  try {
    const dec = f.get("decision", "");
    let reason = f.get("reason", "").trim();
    if (!Object.hasOwn(DECISION_LABEL, dec)) throw new Flow("Choose a decision.");
    if (plen(reason) < 10 || plen(reason) > 2000) throw new Flow("Give a reason of 10 to 2000 characters.");
    if (["submitted", "revised"].includes(s.state)) {
      if (f.get("bypass") !== "on") throw new Flow("No review has taken place. Tick the bypass box and explain why in the reason to decide without review.");
      reason = "[REVIEW BYPASS] " + reason;
    } else if (s.state !== "under_review") throw new Flow("A decision cannot be recorded in the current state.");
    await c.batch([
      ["INSERT INTO decisions (submission_id, version_id, editor_id, decision, reason, created_at) VALUES (?,?,?,?,?,?)",
        [sid, s.current_version_id, c.user.id, dec, reason, nowIso()]],
      ["UPDATE submissions SET state = ?, accepted_version_id = ?, updated_at = ? WHERE id = ?",
        [dec, dec === "accepted" ? s.current_version_id : s.accepted_version_id, nowIso(), sid]],
    ]);
    await c.audit("decision." + dec, "submission", sid);
    const label = DECISION_LABEL[dec];
    await c.notify(s.owner_id, "decision", `Decision: ${label}`, `Decision on “${s.title}”: ${label}.\nReason: ${reason}\nOpen /submissions/${sid} for reviewer feedback.`);
    c.flash("Decision recorded and author notified.", "success");
  } catch (e) {
    c.flash(errMsg(e), "error");
  }
  return c.redirect(urlFor("publishing.editor_submission", { sid }));
}));

route("publishing.editor_publish", rolesRequired("editor", "admin")(async (c, p) => {
  const sid = p.sid;
  const s = await subOr404(c, sid);
  try {
    if (s.state !== "accepted" || !s.accepted_version_id) throw new Flow("Only an accepted submission can be published.");
    if (await c.q1("SELECT 1 FROM articles WHERE submission_id = ?", [sid])) throw new Flow("An article already exists for this submission.");
    const v = await c.q1("SELECT * FROM manuscript_versions WHERE id = ?", [s.accepted_version_id]);
    let issueId: number | null = null, eventId: number | null = null;
    if (s.journal_id) {
      const i = await c.q1("SELECT * FROM issues WHERE id = ? AND journal_id = ?", [c.form.get("issue_id", 0), s.journal_id]);
      if (!i) throw new Flow("Choose an issue of this journal.");
      issueId = i.id;
    } else eventId = s.event_id;
    const authorsText = (await c.q("SELECT name FROM submission_authors WHERE submission_id = ? ORDER BY sort_order", [sid])).map((r) => r.name).join(", ");
    if (!s.title || !s.abstract || !s.keywords || !authorsText) throw new Flow("Metadata incomplete: title, abstract, keywords and authors are required.");
    let fileId = v.file_id, generated: number | null = null;
    if (s.kind === "abstract" || !fileId) {
      const data = await genericPaper(c, s.title, authorsText, s.abstract, s.keywords, "Approved abstract generated by the demo.");
      fileId = generated = await saveBytes(c, data, `abstract-${sid}.pdf`, "approved", s.owner_id);
    }
    const t = nowIso();
    const res = await batchOrDrop(c, [
      [`INSERT INTO articles (submission_id, issue_id, event_id, slug, title, abstract, keywords, approved_file_id, publication_date, state, created_at, updated_at)
        VALUES (?,?,?,?,?,?,?,?,?, 'published', ?, ?)`,
        [sid, issueId, eventId, `${slugify(s.title).slice(0, 60)}-${sid}`, s.title, s.abstract, s.keywords, fileId, t.slice(0, 10), t, t]],
      ["INSERT INTO doi_records (article_id, local_identifier, state, updated_at) SELECT id, 'DEMO-ARTICLE-' || id, 'not_requested', ? FROM articles WHERE submission_id = ?", [t, sid]],
      ["UPDATE submissions SET state = 'published', updated_at = ? WHERE id = ?", [t, sid]],
    ], [generated]);
    const aid = Number(res[0].meta.last_row_id);
    await c.audit("article.publish", "article", aid);
    await c.notify(s.owner_id, "publication", "Your article is published", `“${s.title}” has been prepared for publication. Public visibility follows the issue or proceedings status.`);
    c.flash("Article prepared and published to its destination.", "success");
  } catch (e) {
    c.flash(errMsg(e), "error");
  }
  return c.redirect(urlFor("publishing.editor_submission", { sid }));
}));

const DOI_NEXT: Record<string, string> = { "not_requested|queue": "queued", "failed|queue": "queued", "queued|register": "registered", "queued|fail": "failed" };
const RUN_STATE: Record<string, string> = { queued: "queued", registered: "completed", failed: "failed" };

route("publishing.editor_doi", rolesRequired("editor", "admin")(async (c, p) => {
  const sid = p.sid;
  await subOr404(c, sid);
  const art = await c.q1(ART_SQL, [sid]);
  if (!art) abort(404);
  const d = await c.q1("SELECT * FROM doi_records WHERE article_id = ?", [art.id]);
  const act = c.form.get("action", ""), svc = await c.q1("SELECT id FROM external_services WHERE service_key = 'doi_mock'");
  const nxt = DOI_NEXT[`${d.state}|${act}`];
  if (!nxt) c.flash("That DOI step is not allowed from the current status.", "error");
  else {
    const err = nxt === "failed" ? "Simulated registry error (demo)" : null;
    await c.batch([
      ["UPDATE doi_records SET state = ?, error_text = ?, updated_at = ? WHERE id = ?", [nxt, err, nowIso(), d.id]],
      ["INSERT INTO integration_runs (service_id, entity_type, entity_id, state, summary, created_at) VALUES (?,?,?,?,?,?)",
        [svc.id, "article", art.id, RUN_STATE[nxt], `MOCK DOI ${d.local_identifier} -> ${nxt}`, nowIso()]],
    ]);
    await c.audit("doi." + nxt, "article", art.id, "ok", "MOCK only; nothing deposited");
    c.flash(`MOCK DOI status is now ${nxt}. Nothing was sent to any registry.`, "success");
  }
  return c.redirect(urlFor("publishing.editor_submission", { sid }));
}));

route("publishing.editor_issues", rolesRequired("editor", "admin")(async (c) =>
  c.render("editor/issues.html", {
    rows: await c.q(`SELECT i.*, j.title AS jtitle, (SELECT COUNT(*) FROM articles a WHERE a.issue_id = i.id AND a.state = 'published') AS n
      FROM issues i JOIN journals j ON j.id = i.journal_id ORDER BY i.state, i.publication_year DESC`),
  })));

route("publishing.issue_publish", rolesRequired("editor", "admin")(async (c, p) => {
  const iid = p.iid;
  const i = await c.q1("SELECT * FROM issues WHERE id = ?", [iid]);
  if (!i) abort(404);
  const n = (await c.q1("SELECT COUNT(*) AS n FROM articles WHERE issue_id = ? AND state = 'published'", [iid])).n;
  if (i.state !== "draft") c.flash("Issue is already published.", "error");
  else if (n < 1) c.flash("Attach at least one article before publishing the issue.", "error");
  else {
    await c.ex("UPDATE issues SET state = 'published', publication_date = ?, updated_at = ? WHERE id = ?", [nowIso().slice(0, 10), nowIso(), iid]);
    await c.audit("issue.publish", "issue", iid);
    c.flash("Issue published. Its articles are now public and searchable.", "success");
  }
  return c.redirect(urlFor("publishing.editor_issues"));
}));
