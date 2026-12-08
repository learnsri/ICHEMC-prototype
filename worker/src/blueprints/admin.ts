// Port of ichemc/admin.py: allowlisted CRUD engine, users, reports, audit, operations, backups, reset, integrations, enquiries.
import { abort, APP_VERSION, Ctx, isIntegrityError, route, sendFile, urlFor } from "../core/app";
import { generatePasswordHash, loginRequired, rolesRequired } from "../core/auth";
import { csvCell, csvRows, fmtDt, localInputToUtc, money, nowIso, parseMoney, utcToInput } from "../core/util";
import * as bk from "../services/backup";
import { countStored, deleteStored, saveUpload, UploadError } from "../services/files";
import { runReminders } from "../services/reminders";
import { checkPasswordPolicy, EMAIL_RE } from "./auth";

const PAGE = 25;
const len = (s: string) => [...s].length; // Python len() counts code points
const cut = (s: string, n: number) => [...s].slice(0, n).join("");
const isdigit = (s: string) => /^[0-9]+$/.test(s); // shortcut: ASCII only (Python accepts other Unicode digits), fine for form input

type Fld = { name: string; label: string; t: string; req: boolean; mx: number; choices?: string[]; fk?: [string, string]; lo?: number; hi?: number };
function F(name: string, label: string | null = null, t = "text", req = true, mx = 200, kw: Partial<Fld> = {}): Fld {
  const l = label || name.replace(/_id/g, "").replace(/_/g, " ");
  return { name, label: label || (l.charAt(0).toUpperCase() + l.slice(1).toLowerCase()), t, req, mx, ...kw };
}
const FK = (name: string, table: string, col: string, label: string | null = null, req = true) => F(name, label, "fk", req, 200, { fk: [table, col] });
const ASSET = (n = "image_asset_id", label = "Image") => FK(n, "assets", "relative_path", label, false);
const BOOL = (n: string, label: string | null = null) => F(n, label, "bool", false);
const EDIT = ["editor", "admin"];
const sel = (choices: string[]) => ({ choices });

type Res = { table: string; label: string; cols: string[]; fields: Fld[]; roles: string[]; search?: string; archive?: [string, any]; pk?: string; can_new?: boolean; defaults?: Record<string, any> };
const RESOURCES: Record<string, Res> = {
  pages: { table: "pages", label: "Pages", cols: ["title", "slug", "kind", "published"], search: "title", archive: ["published", 0], roles: ["admin"],
    fields: [F("slug", null, "slug"), F("title"), F("plain_body", "Body (plain text)", "textarea", true, 8000), F("kind", null, "select", true, 200, sel(["page", "policy", "info"])), BOOL("published")] },
  announcements: { table: "announcements", label: "News", cols: ["title", "published_at", "published"], search: "title", archive: ["published", 0], roles: ["admin"],
    fields: [F("title"), F("plain_body", "Body (plain text)", "textarea", true, 4000), F("published_at", "Publish date", "datetime"), BOOL("published"), ASSET("image_asset_id")] },
  sponsors: { table: "sponsors", label: "Sponsors", cols: ["name", "url", "active"], search: "name", archive: ["active", 0], roles: ["admin"],
    fields: [F("name"), F("description", null, "textarea", false, 1000), F("url", "Website (https)", "url", false), ASSET("logo_asset_id", "Logo"), BOOL("active")] },
  event_sponsors: { table: "event_sponsors", label: "Event sponsors", pk: "rowid", cols: ["event_id", "sponsor_id", "tier"], roles: ["admin"],
    fields: [FK("event_id", "events", "title"), FK("sponsor_id", "sponsors", "name"), F("tier", null, "text", true, 40), F("sort_order", null, "int", false, 200, { lo: 0, hi: 999 })] },
  events: { table: "events", label: "Events", cols: ["title", "start_at", "published", "archived"], search: "title", archive: ["archived", 1], roles: ["admin"],
    fields: [F("slug", null, "slug"), F("title"), F("summary", null, "textarea", false, 2000), F("theme", null, "text", false), F("start_at", null, "datetime"), F("end_at", null, "datetime"),
      F("venue"), F("address", null, "text", false), F("contact_email", null, "email"), F("registration_open_at", null, "datetime"), F("registration_close_at", null, "datetime"),
      F("abstract_deadline", null, "datetime"), F("paper_deadline", null, "datetime"), ASSET("banner_asset_id", "Banner"), BOOL("published"), BOOL("archived")] },
  tracks: { table: "tracks", label: "Tracks", cols: ["event_id", "name"], roles: ["admin"], fields: [FK("event_id", "events", "title"), F("name"), F("description", null, "textarea", false, 500)] },
  people: { table: "people", label: "People", cols: ["name", "affiliation", "active"], search: "name", archive: ["active", 0], roles: ["admin"],
    fields: [F("name"), F("affiliation", null, "text", false), F("bio", null, "textarea", false, 1500), ASSET("image_asset_id", "Photo"), BOOL("active")] },
  event_people: { table: "event_people", label: "Speakers & committees", cols: ["event_id", "person_id", "kind", "committee_name"], roles: ["admin"],
    fields: [FK("event_id", "events", "title"), FK("person_id", "people", "name"), F("kind", null, "select", true, 200, sel(["speaker", "organiser", "committee"])),
      F("committee_name", null, "text", false, 80), F("sort_order", null, "int", false, 200, { lo: 0, hi: 999 })] },
  sessions: { table: "sessions", label: "Sessions", cols: ["event_id", "title", "start_at"], search: "title", roles: ["admin"],
    fields: [FK("event_id", "events", "title"), F("title"), F("location", null, "text", false), F("start_at", null, "datetime"), F("end_at", null, "datetime")] },
  presentation_slots: { table: "presentation_slots", label: "Presentation slots", cols: ["session_id", "title", "start_at"], search: "title", roles: ["admin"],
    fields: [FK("session_id", "sessions", "title"), FK("submission_id", "submissions", "title", null, false), FK("person_id", "people", "name", null, false),
      F("title"), F("start_at", null, "datetime"), F("end_at", null, "datetime")] },
  fee_categories: { table: "fee_categories", label: "Fee categories", cols: ["event_id", "label", "amount_minor", "active"], search: "label", archive: ["active", 0], roles: ["admin"],
    fields: [FK("event_id", "events", "title"), F("label", null, "text", true, 60), F("amount_minor", "Amount (LKR)", "money"), F("currency", null, "select", true, 200, sel(["LKR"])),
      BOOL("requires_membership", "Requires valid membership"), BOOL("requires_student_confirmation", "Requires student confirmation"), BOOL("active")] },
  memberships: { table: "memberships", label: "Membership register (fictional)", cols: ["member_number", "email", "category", "valid_until", "active"], search: "member_number", archive: ["active", 0], roles: ["admin"],
    fields: [F("member_number", null, "text", true, 30), F("email", null, "email"), F("category", null, "text", true, 40), F("valid_until", null, "date"), BOOL("active")] },
  guidelines: { table: "guidelines", label: "Guidelines", cols: ["title", "version", "event_id", "journal_id", "published"], search: "title", archive: ["published", 0], roles: EDIT,
    fields: [FK("event_id", "events", "title", null, false), FK("journal_id", "journals", "title", null, false), F("title"), F("version", null, "text", true, 20),
      F("plain_body", null, "textarea", true, 6000), F("file_id", "PDF template/guideline (optional)", "file", false), BOOL("published")] },
  journals: { table: "journals", label: "Journals", cols: ["title", "slug", "published"], search: "title", archive: ["published", 0], roles: EDIT,
    fields: [F("slug", null, "slug"), F("title"), F("description", null, "textarea", true, 3000), F("editorial_policy", null, "textarea", false, 3000), F("ethics_policy", null, "textarea", false, 3000),
      F("review_policy", null, "textarea", false, 3000), F("licensing_policy", null, "textarea", false, 3000), F("publication_fee_text", null, "text", false, 300),
      ASSET("cover_asset_id", "Cover"), BOOL("published")] },
  journal_board: { table: "journal_board", label: "Editorial board", pk: "rowid", cols: ["journal_id", "person_id", "position"], roles: EDIT,
    fields: [FK("journal_id", "journals", "title"), FK("person_id", "people", "name"), F("position", null, "text", true, 60), F("sort_order", null, "int", false, 200, { lo: 0, hi: 999 })] },
  issues: { table: "issues", label: "Issues (publish from Editor > Issues)", defaults: { state: "draft" }, cols: ["journal_id", "volume", "number", "publication_year", "state"], roles: EDIT,
    fields: [FK("journal_id", "journals", "title"), F("volume", null, "int", true, 200, { lo: 1, hi: 999 }), F("number", null, "int", true, 200, { lo: 1, hi: 99 }), F("title", null, "text", false),
      F("publication_year", null, "int", true, 200, { lo: 1900, hi: 2200 }), ASSET("cover_asset_id", "Cover")] },
  articles: { table: "articles", label: "Articles (created by publishing a submission)", cols: ["title", "state", "issue_id", "event_id"], search: "title", can_new: false, archive: ["state", "draft"], roles: EDIT,
    fields: [F("title"), F("abstract", null, "textarea", true, 3000), F("keywords"), F("state", null, "select", true, 200, sel(["draft", "published"]))] },
  external_services: { table: "external_services", label: "External services", cols: ["service_key", "label", "mode", "enabled"], archive: ["enabled", 0], roles: ["admin"],
    fields: [F("service_key", null, "text", true, 40), F("label"), F("url", null, "url", false), F("mode", null, "select", true, 200, sel(["link", "mock"])), BOOL("enabled")] },
  assets: { table: "assets", label: "Assets", cols: ["relative_path", "kind", "licensing_status"], search: "relative_path", roles: ["admin"],
    fields: [F("relative_path", "Path under Assets/"), F("kind", null, "select", true, 200, sel(["logo", "banner", "conference", "photo", "cover", "other"])), F("alt_text", null, "text", false),
      F("licensing_status", null, "select", true, 200, sel(["unknown", "permission-granted", "own"]))] },
};

// ---------- generic engine ----------
async function columns(c: Ctx, table: string) {
  return new Set((await c.q(`PRAGMA table_info(${table})`)).map((r) => r.name));
}

async function options(c: Ctx, f: Fld): Promise<[string, any][]> {
  if (f.t === "select") return f.choices!.map((x) => [x, x]);
  if (f.t === "fk") {
    const [t, col] = f.fk!;
    return (await c.q(`SELECT id, ${col} AS label FROM ${t} ORDER BY label`)).map((r) => [String(r.id), r.label]);
  }
  return [];
}

class FieldError extends Error {}
function validDate(raw: string) {
  // datetime.strptime(raw, "%Y-%m-%d"): 4-digit year, 1-2 digit month/day, real calendar date
  const m = /^(\d{4})-(1[0-2]|0[1-9]|[1-9])-(3[01]|[12]\d|0[1-9]|[1-9])$/.exec(raw);
  if (!m) return false;
  const [y, mo, d] = [Number(m[1]), Number(m[2]), Number(m[3])];
  const dt = new Date(Date.UTC(2000, mo - 1, d));
  dt.setUTCFullYear(y);
  return y >= 1 && dt.getUTCMonth() === mo - 1 && dt.getUTCDate() === d;
}

/** Returns [vals, errors, newFileId]. UploadError propagates (as in Python). */
async function parse(c: Ctx, res: Res, existing: any): Promise<[Record<string, any>, Record<string, string>, number | null]> {
  const vals: Record<string, any> = {}, errors: Record<string, string> = {};
  let newFile: number | null = null;
  for (const f of res.fields) {
    const n = f.name, raw = String(c.form.get(n, "")).trim(), t = f.t;
    try {
      if (t === "bool") { vals[n] = c.form.get(n) === "on" ? 1 : 0; continue; }
      if (t === "file") {
        const up = c.file(n);
        if (up && up.name) vals[n] = newFile = await saveUpload(c, up, "guideline", c.user.id, ["pdf"]);
        else vals[n] = existing ? existing[n] : null;
        continue;
      }
      if (!raw) {
        if (f.req) throw new FieldError("This field is required.");
        vals[n] = ["fk", "datetime", "date"].includes(t) || n.endsWith("_id") ? null : t === "int" ? 0 : "";
        continue;
      }
      if (len(raw) > f.mx && ["text", "textarea", "slug", "url", "email"].includes(t)) throw new FieldError(`At most ${f.mx} characters.`);
      if (t === "text" || t === "textarea") vals[n] = raw;
      else if (t === "slug") {
        if (!/^[a-z0-9][a-z0-9-]{1,78}$/.test(raw)) throw new FieldError("Use lowercase letters, digits and hyphens.");
        vals[n] = raw;
      } else if (t === "url") {
        if (!/^https?:\/\/[^\s<>"']+$/.test(raw)) throw new FieldError("Enter an http(s) URL.");
        vals[n] = raw;
      } else if (t === "email") {
        if (!EMAIL_RE.test(raw)) throw new FieldError("Enter a valid email address.");
        vals[n] = raw;
      } else if (t === "int") {
        const lo = f.lo ?? 0, hi = f.hi ?? 10 ** 9;
        if (!/^\d{1,9}$/.test(raw) || !(lo <= Number(raw) && Number(raw) <= hi)) throw new FieldError(`Enter a whole number ${lo}-${hi}.`);
        vals[n] = Number(raw);
      } else if (t === "money") {
        try { vals[n] = parseMoney(raw); } catch (e: any) { throw new FieldError(e.message); }
      } else if (t === "datetime") {
        try { vals[n] = localInputToUtc(raw); } catch { throw new FieldError("Enter a valid date and time."); }
      } else if (t === "date") {
        if (!validDate(raw)) throw new FieldError("Enter a valid date.");
        vals[n] = raw;
      } else if (t === "select") {
        if (!f.choices!.includes(raw)) throw new FieldError("Choose a listed option.");
        vals[n] = raw;
      } else if (t === "fk") {
        if (!isdigit(raw) || !(await c.q1(`SELECT 1 FROM ${f.fk![0]} WHERE id = ?`, [Number(raw)]))) throw new FieldError("Choose an existing record.");
        vals[n] = Number(raw);
      }
    } catch (e) {
      if (!(e instanceof FieldError)) {
        if (newFile !== null && !(e instanceof UploadError)) await deleteStored(c, newFile);
        throw e;
      }
      errors[n] = e.message;
    }
  }
  return [vals, errors, newFile];
}

/** Normalise like Path(base / rel).resolve().relative_to(base); null if it escapes the base. */
function normRel(rel: string): string | null {
  if (rel.startsWith("/") || /^[A-Za-z]:/.test(rel) || rel.includes("\\") || rel.includes("\0")) return null;
  const out: string[] = [];
  for (const seg of rel.split("/")) {
    if (seg === "" || seg === ".") continue;
    if (seg === "..") { if (!out.length) return null; out.pop(); } else out.push(seg);
  }
  return out.length ? out.join("/") : null;
}

async function crossCheck(c: Ctx, name: string, v: Record<string, any>, errors: Record<string, string>) {
  const ok = () => !Object.keys(errors).length;
  if (name === "events" && ok()) {
    if (v.end_at < v.start_at) errors.end_at = "End must be after start.";
    if (v.registration_close_at < v.registration_open_at) errors.registration_close_at = "Registration must close after it opens.";
  }
  if (name === "sessions" && ok()) {
    const e = await c.q1("SELECT start_at, end_at FROM events WHERE id = ?", [v.event_id]);
    if (v.end_at <= v.start_at) errors.end_at = "End must be after start.";
    else if (v.start_at.slice(0, 10) < e.start_at.slice(0, 10) || v.end_at > e.end_at.slice(0, 10) + "T23:59:59Z") errors.start_at = "Session must fall within the event dates.";
  }
  if (name === "presentation_slots" && ok()) {
    const s = await c.q1("SELECT * FROM sessions WHERE id = ?", [v.session_id]);
    if (v.end_at <= v.start_at || v.start_at < s.start_at || v.end_at > s.end_at) errors.start_at = "Slot must be inside its session and end after it starts.";
    if (v.submission_id) {
      const sub = await c.q1("SELECT event_id FROM submissions WHERE id = ?", [v.submission_id]);
      if (!sub || sub.event_id !== s.event_id) errors.submission_id = "Submission belongs to a different event.";
    }
  }
  if (name === "assets" && ok()) {
    // Assets/ is deployed as static files under /_media/ (tools/build.mjs); existence is checked through the ASSETS binding.
    const rel = normRel(v.relative_path);
    let found = false;
    if (rel && [".jpg", ".jpeg", ".png", ".webp"].some((x) => rel.toLowerCase().endsWith(x))) {
      const r = await c.env.ASSETS.fetch(new Request(new URL("/_media/" + rel.split("/").map(encodeURIComponent).join("/"), c.url).toString(), { method: "GET" }));
      found = r.status === 200;
      await r.body?.cancel();
    }
    if (!found) errors.relative_path = "Must be an existing image inside the project Assets folder.";
    else v.relative_path = rel;
  }
  if (name === "fee_categories" && ok() && v.requires_membership && v.requires_student_confirmation)
    errors.requires_membership = "Choose membership or student confirmation, not both.";
}

function display(f: Fld, v: any) {
  if (v === null || v === undefined || v === "") return "—";
  if (f.t === "datetime") return fmtDt(v, false);
  if (f.t === "bool") return v ? "Yes" : "No";
  if (f.t === "money") return money(v);
  return v;
}

function formValues(res: Res, row: any) {
  const out: Record<string, string> = {};
  for (const f of res.fields) {
    const v = row[f.name];
    out[f.name] = f.t === "bool" ? (v ? "on" : "") : f.t === "datetime" ? utcToInput(v)
      : f.t === "money" && v !== null && v !== undefined ? `${Math.floor(v / 100)}.${String(v % 100).padStart(2, "0")}` : v === null || v === undefined ? "" : String(v);
  }
  return out;
}

function resOr404(c: Ctx, name: string): Res {
  const r = Object.prototype.hasOwnProperty.call(RESOURCES, name) ? RESOURCES[name] : null;
  if (!r) abort(404);
  if (!r!.roles.some((x) => c.roles.has(x))) abort(403);
  return r!;
}

route("admin.index", rolesRequired("editor", "admin")(async (c) => {
  const vis = Object.entries(RESOURCES).filter(([, r]) => r.roles.some((x) => c.roles.has(x)));
  const counts = await c.batch(vis.map(([, r]) => [`SELECT COUNT(*) AS n FROM ${r.table}`, []] as [string, any[]]));
  const groups = vis.map(([n, r], i) => [n, r.label, (counts[i].results as any[])[0].n]);
  return c.render("admin/index.html", { groups, is_admin: c.roles.has("admin") });
}));

route("admin.res_list", loginRequired(async (c, p) => {
  const name = p.name, res = resOr404(c, name);
  const pg = c.args.get("page", "1");
  const page = isdigit(pg) && Number(pg) > 0 ? Number(pg) : 1, term = cut(String(c.args.get("q", "")).trim(), 60);
  let where = "", args: any[] = [];
  if (term && res.search) {
    where = `WHERE ${res.search} LIKE ? ESCAPE '\\'`;
    args = ["%" + term.replace(/\\/g, "\\\\").replace(/%/g, "\\%").replace(/_/g, "\\_") + "%"];
  }
  const total = (await c.q1(`SELECT COUNT(*) AS n FROM ${res.table} ${where}`, args)).n;
  const rows = await c.q(`SELECT rowid AS rid, * FROM ${res.table} ${where} ORDER BY rid DESC LIMIT ${PAGE} OFFSET ${(page - 1) * PAGE}`, args);
  const fmap: Record<string, Fld> = Object.fromEntries(res.fields.map((f) => [f.name, f]));
  const labels: Record<string, Record<string, any>> = {};
  for (const col of res.cols) {
    const f = fmap[col];
    if (f && f.t === "fk") labels[col] = Object.fromEntries(await options(c, f));
  }
  return c.render("admin/list.html", { name, res, rows, total, page, pages: Math.floor((total + PAGE - 1) / PAGE) || 1, term, fmap, labels, display });
}));

route("admin.res_form", loginRequired(async (c, p) => {
  const name = p.name, rid = p.rid ?? null, res = resOr404(c, name);
  if (rid === null && res.can_new === false) abort(404);
  const existing = rid ? await c.q1(`SELECT rowid AS rid, * FROM ${res.table} WHERE rowid = ?`, [rid]) : null;
  if (rid && !existing) abort(404);
  let errors: Record<string, string> = {}, vals: any = existing ? formValues(res, existing) : {};
  if (c.method === "POST") {
    let v: Record<string, any> = {}, newFile: number | null = null;
    try {
      [v, errors, newFile] = await parse(c, res, existing);
    } catch (e) {
      if (!(e instanceof UploadError)) throw e;
      v = {}; errors = { file_id: e.message };
    }
    vals = c.form;
    if (!Object.keys(errors).length) await crossCheck(c, name, v, errors);
    if (!Object.keys(errors).length) {
      const cols = await columns(c, res.table), t = nowIso(), actor = c.user ? c.user.id : null;
      const aud = "INSERT INTO audit_events (actor_id, action, entity_type, entity_id, result, summary, created_at) VALUES (?,?,?,";
      try {
        // write + audit in one batch: an IntegrityError leaves nothing behind (Python: get_db().rollback())
        if (existing) {
          if (cols.has("updated_at")) v.updated_at = t;
          await c.batch([
            [`UPDATE ${res.table} SET ` + Object.keys(v).map((k) => `${k} = ?`).join(", ") + " WHERE rowid = ?", [...Object.values(v), rid]],
            [aud + "?,'ok','',?)", [actor, "admin.update", res.table, String(rid), t]],
          ]);
        } else {
          Object.assign(v, res.defaults || {});
          for (const s of ["created_at", "updated_at"]) if (cols.has(s)) v[s] = t;
          await c.batch([
            [`INSERT INTO ${res.table} (` + Object.keys(v).join(", ") + ") VALUES (" + Object.keys(v).map(() => "?").join(", ") + ")", Object.values(v)],
            [aud + "CAST(last_insert_rowid() AS TEXT),'ok','',?)", [actor, "admin.create", res.table, t]],
          ]);
        }
        c.flash("Saved.", "success");
        return c.redirect(urlFor("admin.res_list", { name }));
      } catch (e) {
        if (newFile !== null) await deleteStored(c, newFile);
        if (!isIntegrityError(e)) throw e;
        errors._form = "Could not save: a value duplicates an existing record or points to a missing one.";
      }
    }
  }
  const opts: Record<string, any> = {};
  for (const f of res.fields) if (f.t === "select" || f.t === "fk") opts[f.name] = await options(c, f);
  return c.render("admin/form.html", { name, res, errors, vals, opts, rid }, Object.keys(errors).length ? 400 : 200);
}));

route("admin.res_archive", loginRequired(async (c, p) => {
  const name = p.name, rid = p.rid, res = resOr404(c, name);
  if (!(await c.q1(`SELECT 1 FROM ${res.table} WHERE rowid = ?`, [rid]))) abort(404);
  const aud = ["INSERT INTO audit_events (actor_id, action, entity_type, entity_id, result, summary, created_at) VALUES (?,?,?,?,'ok','',?)"] as const;
  const actor = c.user ? c.user.id : null;
  try {
    if (res.archive) {
      await c.batch([[`UPDATE ${res.table} SET ${res.archive[0]} = ? WHERE rowid = ?`, [res.archive[1], rid]], [aud[0], [actor, "admin.archive", res.table, String(rid), nowIso()]]]);
      c.flash("Archived. Existing links and history are kept.", "success");
    } else {
      await c.batch([[`DELETE FROM ${res.table} WHERE rowid = ?`, [rid]], [aud[0], [actor, "admin.remove", res.table, String(rid), nowIso()]]]);
      c.flash("Removed.", "success");
    }
  } catch (e) {
    if (!isIntegrityError(e)) throw e;
    c.flash("This record is referenced by other data and cannot be removed.", "error");
  }
  return c.redirect(urlFor("admin.res_list", { name }));
}));

// ---------- users ----------
const ALL_ROLES = ["participant", "author", "reviewer", "editor", "admin"];

async function activeAdmins(c: Ctx, exclude: any = null) {
  return (await c.q1("SELECT COUNT(*) AS n FROM users u JOIN user_roles r ON r.user_id = u.id WHERE r.role = 'admin' AND u.active = 1 AND u.id != ?", [exclude || 0])).n;
}

route("admin.users", rolesRequired("admin")(async (c) => {
  const rows = await c.q("SELECT u.*, GROUP_CONCAT(r.role, ', ') AS roles FROM users u LEFT JOIN user_roles r ON r.user_id = u.id GROUP BY u.id ORDER BY u.id");
  return c.render("admin/users.html", { rows });
}));

route("admin.user_form", rolesRequired("admin")(async (c, p) => {
  let uid = p.uid ?? null;
  const u = uid ? await c.q1("SELECT * FROM users WHERE id = ?", [uid]) : null;
  if (uid && !u) abort(404);
  let curRoles = uid ? new Set<string>((await c.q("SELECT role FROM user_roles WHERE user_id = ?", [uid])).map((r) => r.role)) : new Set(["participant"]);
  const f = c.form, errors: Record<string, string> = {};
  if (c.method === "POST") {
    const name = String(f.get("display_name", "")).trim(), email = String(f.get("email", "")).trim();
    const roles = new Set([...ALL_ROLES.filter((r) => f.get("role_" + r) === "on"), "participant"]);
    const active = f.get("active") === "on";
    if (!(2 <= len(name) && len(name) <= 80)) errors.display_name = "Name must be 2 to 80 characters.";
    if (!u && (!EMAIL_RE.test(email) || (await c.q1("SELECT 1 FROM users WHERE email = ?", [email])))) errors.email = "Enter a valid, unused email.";
    if (!u) { const msg = checkPasswordPolicy(f.get("password", "")); if (msg) errors.password = msg; }
    if (u && ((curRoles.has("admin") && !roles.has("admin")) || (u.active && !active)) && curRoles.has("admin") && (await activeAdmins(c, uid)) === 0)
      errors._form = "At least one active administrator must remain.";
    if (u && u.id === c.user.id && (!active || !roles.has("admin"))) errors._form = "You cannot remove your own administrator access or deactivate yourself.";
    if (!Object.keys(errors).length) {
      const t = nowIso(), aff = cut(String(f.get("affiliation", "")).trim(), 120), actor = c.user.id;
      const aud = "INSERT INTO audit_events (actor_id, action, entity_type, entity_id, result, summary, created_at) VALUES (?,?,'user',";
      // new users are addressed by their unique email so the whole save is one atomic batch
      const idSql = u ? "?" : "(SELECT id FROM users WHERE email = ?)", idArg = u ? uid : email;
      const stmts: [string, any[]][] = [];
      if (!u) {
        stmts.push(["INSERT INTO users (email, display_name, affiliation, password_hash, active, created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
          [email, name, aff, await generatePasswordHash(f.get("password")), active ? 1 : 0, t, t]]);
        stmts.push([aud + `CAST(${idSql} AS TEXT),'ok','',?)`, [actor, "user.create", idArg, t]]);
      } else {
        stmts.push(["UPDATE users SET display_name = ?, affiliation = ?, active = ?, updated_at = ? WHERE id = ?", [name, aff, active ? 1 : 0, t, uid]]);
        stmts.push([aud + "?,'ok',?,?)", [actor, "user.update", String(uid), `active=${active ? 1 : 0}`, t]]);
      }
      const same = roles.size === curRoles.size && [...roles].every((r) => curRoles.has(r));
      if (!same) {
        stmts.push([`DELETE FROM user_roles WHERE user_id = ${idSql}`, [idArg]]);
        for (const r of roles) stmts.push([`INSERT INTO user_roles (user_id, role) VALUES (${idSql}, ?)`, [idArg, r]]);
        stmts.push([aud + `CAST(${idSql} AS TEXT),'ok',?,?)`, [actor, "user.roles", idArg, "roles=" + [...roles].sort().join(","), t]]);
      }
      await c.batch(stmts);
      c.flash("User saved.", "success");
      return c.redirect(urlFor("admin.users"));
    }
    curRoles = roles;
  }
  const vals = c.method === "POST" ? f : u || { active: 1 };
  const active = c.method === "POST" ? f.get("active") === "on" : !!(u ? u.active : 1);
  return c.render("admin/user_form.html", { u, errors, f: vals, roles: [...curRoles], all_roles: ALL_ROLES, active }, Object.keys(errors).length ? 400 : 200);
}));

// ---------- reports ----------
const REPORTS: Record<string, [string, string]> = { registrations: ["Registrations", "admin"], submissions: ["Submissions", "editor"], attendance: ["Attendance", "admin"], payments: ["Payments", "admin"] };
const dec = (m: number) => `${Math.floor(m / 100)}.${String(m % 100).padStart(2, "0")}`;
const qraw = async (c: Ctx, sql: string, args: any[]) => (await c.env.DB.prepare(sql).bind(...args).raw()) as any[][];

async function reportRows(c: Ctx, kind: string, eventId: string, state: string): Promise<[string[], any[][], string | null]> {
  const w: string[] = [], a: any[] = [];
  if (eventId) { w.push("e.id = ?"); a.push(Number(eventId)); }
  const W = () => (w.length ? "WHERE " + w.join(" AND ") : "");
  if (kind === "registrations") {
    if (state) { w.push("r.state = ?"); a.push(state); }
    const rows = await qraw(c, `SELECT r.id, e.title, u.display_name, u.email, f.label, r.amount_minor_snapshot, r.currency, r.state, r.created_at FROM registrations r JOIN events e ON e.id = r.event_id
                    JOIN users u ON u.id = r.user_id JOIN fee_categories f ON f.id = r.fee_category_id ${W()} ORDER BY r.id`, a);
    return [["registration_id", "event", "name", "email", "fee_category", "amount", "currency", "state", "created_at"], rows.map((r) => [r[0], r[1], r[2], r[3], r[4], dec(r[5]), r[6], r[7], r[8]]), null];
  }
  if (kind === "payments") {
    if (state) { w.push("p.state = ?"); a.push(state); }
    const rows = await qraw(c, `SELECT p.id, e.title, u.display_name, p.amount_minor, p.currency, p.state, p.receipt_number, p.completed_at FROM payments p JOIN registrations r ON r.id = p.registration_id
                    JOIN events e ON e.id = r.event_id JOIN users u ON u.id = r.user_id ${W()} ORDER BY p.id`, a);
    const total = rows.filter((r) => r[5] === "succeeded").reduce((s, r) => s + r[3], 0);
    return [["payment_id", "event", "name", "amount", "currency", "state", "receipt_number", "completed_at"], rows.map((r) => [r[0], r[1], r[2], dec(r[3]), r[4], r[5], r[6], r[7]]), `Succeeded total: ${money(total)}`];
  }
  if (kind === "attendance") {
    const rows = await qraw(c, `SELECT a.id, e.title, u.display_name, a.checked_in_at FROM attendance a JOIN registrations r ON r.id = a.registration_id JOIN events e ON e.id = r.event_id
                    JOIN users u ON u.id = r.user_id ${W()} ORDER BY a.id`, a);
    return [["attendance_id", "event", "name", "checked_in_at"], rows, null];
  }
  if (state) { w.push("s.state = ?"); a.push(state); }
  const rows = await qraw(c, `SELECT s.id, COALESCE(e.title, j.title), s.kind, s.title, u.display_name, s.state, s.submitted_at FROM submissions s JOIN users u ON u.id = s.owner_id
                LEFT JOIN events e ON e.id = s.event_id LEFT JOIN journals j ON j.id = s.journal_id ${W().replace(/e\.id/g, "s.event_id")} ORDER BY s.id`, a);
  return [["submission_id", "target", "kind", "title", "submitter", "state", "submitted_at"], rows, null];
}

function reportArgs(c: Ctx): [string, string, string] {
  const kind = c.args.get("kind", "registrations");
  if (!Object.prototype.hasOwnProperty.call(REPORTS, kind)) abort(404);
  if (REPORTS[kind][1] === "admin" && !c.roles.has("admin")) abort(403);
  const ev = c.args.get("event_id", "");
  return [kind, isdigit(ev) ? ev : "", cut(String(c.args.get("state", "")).trim(), 30)];
}

route("admin.reports", rolesRequired("editor", "admin")(async (c) => {
  const [kind, ev, st] = reportArgs(c);
  const [head, rows, note] = await reportRows(c, kind, ev, st);
  const kinds = Object.entries(REPORTS).filter(([, v]) => v[1] === "editor" || c.roles.has("admin")).map(([k, v]) => [k, v[0]]);
  return c.render("admin/reports.html", { kind, ev, st, head, rows: rows.slice(0, 200), count: rows.length, note, kinds, events: await c.q("SELECT id, title FROM events ORDER BY start_at") });
}));

route("admin.report_csv", rolesRequired("editor", "admin")(async (c, p) => {
  const kind = p.kind;
  if (!Object.prototype.hasOwnProperty.call(REPORTS, kind)) abort(404);
  if (REPORTS[kind][1] === "admin" && !c.roles.has("admin")) abort(403);
  const ev = c.args.get("event_id", ""), st = cut(String(c.args.get("state", "")).trim(), 30);
  const [head, rows] = await reportRows(c, kind, isdigit(ev) ? ev : "", st);
  const body = csvRows([head, ...rows.map((r) => r.map(csvCell))]);
  await c.audit("report.export", "report", kind, "ok", `${rows.length} rows`);
  return new Response(body, { headers: { "Content-Type": "text/csv; charset=utf-8", "Content-Disposition": `attachment; filename="${kind}.csv"` } });
}));

// ---------- audit / operations ----------
route("admin.audit_log", rolesRequired("admin")(async (c) => {
  const pg = c.args.get("page", "1");
  const page = isdigit(pg) ? Number(pg) : 1;
  const pre = cut(String(c.args.get("action", "")).trim(), 40);
  const [w, a] = pre ? ["WHERE action LIKE ? ESCAPE '\\'", [pre.replace(/%/g, "").replace(/_/g, "") + "%"]] : ["", []];
  const total = (await c.q1(`SELECT COUNT(*) AS n FROM audit_events ${w}`, a)).n;
  const rows = await c.q(`SELECT a.*, u.display_name FROM audit_events a LEFT JOIN users u ON u.id = a.actor_id ${w} ORDER BY a.id DESC LIMIT 50 OFFSET ${(page - 1) * 50}`, a);
  return c.render("admin/audit.html", { rows, total, page, pages: Math.floor((total + 49) / 50) || 1, pre });
}));

async function health(c: Ctx) {
  const COUNTS = ["users", "registrations", "submissions", "articles", "notifications", "audit_events"];
  // D1 refuses PRAGMA integrity_check (SQLITE_AUTH); quick_check is the closest permitted check.
  const r = await c.batch([["PRAGMA quick_check", []], ["PRAGMA foreign_key_check", []], ["SELECT storage_name FROM files", []],
    ["SELECT MAX(version) AS v FROM schema_version", []], ...COUNTS.map((t) => [`SELECT COUNT(*) AS n FROM ${t}`, []] as [string, any[]])]);
  const st = await countStored(c);
  const res = (i: number) => r[i].results as any[];
  return {
    db_bytes: Number((r[0].meta as any).size_after || 0), upload_files: st.n, upload_bytes: st.bytes,
    integrity: Object.values(res(0)[0] || {})[0], fk_violations: res(1).length,
    missing_files: res(2).filter((x) => !st.names.has(x.storage_name)).length, schema: res(3)[0].v, version: APP_VERSION,
    counts: Object.fromEntries(COUNTS.map((t, i) => [t, res(4 + i)[0].n])),
  };
}

route("admin.operations", rolesRequired("admin")(async (c) => {
  return c.render("admin/operations.html", { h: await health(c),
    records: await c.q("SELECT m.*, u.display_name FROM maintenance_records m LEFT JOIN users u ON u.id = m.performed_by ORDER BY m.id DESC LIMIT 20") });
}));

route("admin.maintenance_record", rolesRequired("admin")(async (c) => {
  const t = String(c.form.get("title", "")).trim(), d = String(c.form.get("description", "")).trim();
  if (!(3 <= len(t) && len(t) <= 120) || len(d) > 1000) c.flash("Title must be 3-120 characters.", "error");
  else {
    await c.ex("INSERT INTO maintenance_records (title, description, performed_by, performed_at, is_illustrative) VALUES (?,?,?,?,0)", [t, d, c.user.id, nowIso()]);
    await c.audit("maintenance.record", "maintenance", null, "ok", t);
    c.flash("Maintenance recorded.", "success");
  }
  return c.redirect(urlFor("admin.operations"));
}));

route("admin.reminders_run", rolesRequired("admin")(async (c) => {
  const n = await runReminders(c);
  await c.audit("reminders.run", "notification", null, "ok", `${n} created`);
  c.flash(`${n} new reminder(s) created; already-sent reminders were skipped.`, "success");
  return c.redirect(urlFor("admin.operations"));
}));

// ---------- backups / reset ----------
async function safeBackupName(c: Ctx, name: string) {
  if (!/^ichemc-[a-z-]+-\d{8}-\d{6}(-\d+)?\.zip$/.test(name)) abort(404);
  const o = await bk.getBackup(c, name);
  if (!o) abort(404);
  return o!;
}

route("admin.backups", rolesRequired("admin")(async (c) => {
  return c.render("admin/backups.html", { runs: await c.q("SELECT * FROM backup_runs ORDER BY id DESC LIMIT 30"), files: await bk.listBackups(c) });
}));

route("admin.backup_create", rolesRequired("admin")(async (c) => {
  const [name, checksum] = await bk.createBackup(c);
  await c.ex("INSERT INTO backup_runs (filename, checksum, state, summary, created_by, created_at) VALUES (?,?, 'created', 'Database + private uploads (MFA secrets and reset tokens redacted)', ?, ?)",
    [name, checksum, c.user.id, nowIso()]);
  await c.audit("backup.create", "backup", name);
  c.flash(`Backup ${name} created.`, "success");
  return c.redirect(urlFor("admin.backups"));
}));

route("admin.backup_download", rolesRequired("admin")(async (c, p) => {
  const o = await safeBackupName(c, p.name);
  await c.audit("backup.download", "backup", p.name);
  return sendFile(o.body, { mimetype: "application/zip", downloadName: p.name, asAttachment: true });
}));

route("admin.backup_restore", rolesRequired("admin")(async (c) => {
  if (c.form.get("confirm") !== "RESTORE") {
    c.flash("Type RESTORE to confirm.", "error");
    return c.redirect(urlFor("admin.backups"));
  }
  const up = c.file("archive"), chosen = c.form.get("existing", "");
  let buf: Uint8Array, entity: string;
  if (up && up.name) { buf = new Uint8Array(await up.arrayBuffer()); entity = "uploaded"; }
  else if (chosen) { buf = new Uint8Array(await (await safeBackupName(c, chosen)).arrayBuffer()); entity = chosen; }
  else {
    c.flash("Choose a backup file or upload one.", "error");
    return c.redirect(urlFor("admin.backups"));
  }
  let snap: string;
  try {
    snap = await bk.restore(c, buf, { audit: { actor: c.user.id, entityId: entity } });
  } catch (e: any) {
    if (e instanceof bk.BackupError) { c.flash(`Restore refused: ${e.message} Nothing was changed.`, "error"); return c.redirect(urlFor("admin.backups")); }
    console.error("restore failed", e?.stack || e);
    c.flash("Restore failed and was rolled back. Current data is unchanged.", "error");
    return c.redirect(urlFor("admin.backups"));
  }
  c.flash(`Restore complete. Pre-restore snapshot: ${snap}. Admin MFA and reset links were cleared and must be set up again.`, "success");
  return c.redirect(urlFor("admin.backups"));
}));

// Reset: local test config only. The Worker cannot re-run the seed, so it restores the stored baseline
// backups/_baseline.zip (a backup of the freshly seeded database, uploaded out of band). Missing either -> 404.
const BASELINE = "_baseline.zip";
const demoReset = rolesRequired("admin")(async (c) => {
  if (!(await c.env.FILES.head(bk.BACKUP_PREFIX + BASELINE))) abort(404);
  if (c.method === "POST") {
    if (c.form.get("confirm") !== "RESET") {
      c.flash("Type RESET to confirm.", "error");
      return c.redirect(urlFor("admin.demo_reset"));
    }
    const base = await bk.getBackup(c, BASELINE);
    if (!base) abort(404);
    const snap = await bk.restore(c, new Uint8Array(await base!.arrayBuffer()), { label: "pre-reset" });
    c.clearSession();
    c.flash(`Demo data reset to the seed. A safety backup was kept: ${snap}.`, "success");
    return c.redirect(urlFor("auth.login"));
  }
  return c.render("admin/reset.html");
});
// Hosted demo: a persona admin resets only their own sandbox back to the seed.
const sandboxReset = rolesRequired("admin")(async (c) => {
  if (c.method === "POST") {
    if (c.form.get("confirm") !== "RESET") {
      c.flash("Type RESET to confirm.", "error");
      return c.redirect(urlFor("admin.demo_reset"));
    }
    await c.sandbox.reset();
    c.clearSession();
    c.flash("Demo data reset to the seed.", "success");
    return c.redirect(urlFor("auth.login"));
  }
  return c.render("admin/reset.html");
});
route("admin.demo_reset", (c, p) => (c.sandbox ? sandboxReset(c, p) : c.env.PERSONA_SWITCH === "1" ? demoReset(c, p) : abort(404)));

// ---------- integrations ----------
route("admin.integrations", rolesRequired("admin")(async (c) => {
  return c.render("admin/integrations.html", { services: await c.q("SELECT * FROM external_services ORDER BY id"),
    runs: await c.q("SELECT r.*, s.label FROM integration_runs r JOIN external_services s ON s.id = r.service_id ORDER BY r.id DESC LIMIT 20") });
}));

route("admin.integration_simulate", rolesRequired("admin")(async (c, p) => {
  const sid = p.sid;
  const s = await c.q1("SELECT * FROM external_services WHERE id = ?", [sid]);
  if (!s) abort(404);
  if (s.mode !== "mock" || !s.enabled) {
    c.flash("Only enabled simulated services can be run.", "error");
    return c.redirect(urlFor("admin.integrations"));
  }
  const fail = c.form.get("outcome") === "fail";
  const [arts, notes] = await c.batch([["SELECT COUNT(*) AS n FROM articles WHERE state = 'published'", []], ["SELECT COUNT(*) AS n FROM notifications", []]]);
  const counts: Record<string, string> = {
    repository_sync: `${(arts.results as any[])[0].n} published articles`, email_outbox: `${(notes.results as any[])[0].n} messages in local outbox` };
  const what = Object.prototype.hasOwnProperty.call(counts, s.service_key) ? counts[s.service_key] : "handshake";
  const summary = `SIMULATED ${s.label}: ${fail ? "failed (demo)" : "completed"} - ${what}. No remote system was contacted.`;
  await c.ex("INSERT INTO integration_runs (service_id, entity_type, entity_id, state, summary, created_at) VALUES (?,?,?,?,?,?)",
    [sid, "service", sid, fail ? "failed" : "completed", summary, nowIso()]);
  await c.audit("integration.simulate", "service", sid, fail ? "failed" : "ok");
  c.flash(summary, fail ? "error" : "success");
  return c.redirect(urlFor("admin.integrations"));
}));

// ---------- enquiries ----------
route("admin.enquiries", rolesRequired("admin")(async (c) => {
  const st = c.args.get("state", "");
  const ok = ["new", "replied", "closed"].includes(st);
  const rows = await c.q("SELECT * FROM enquiries " + (ok ? "WHERE state = ? " : "") + "ORDER BY id DESC LIMIT 200", ok ? [st] : []);
  return c.render("admin/enquiries.html", { rows, st });
}));

route("admin.enquiry", rolesRequired("admin")(async (c, p) => {
  const eid = p.eid;
  const e = await c.q1("SELECT * FROM enquiries WHERE id = ?", [eid]);
  if (!e) abort(404);
  let error: string | null = null;
  if (c.method === "POST") {
    const reply = String(c.form.get("reply_text", "")).trim();
    if (c.form.get("action") === "close") {
      await c.ex("UPDATE enquiries SET state = 'closed', handled_by = ? WHERE id = ?", [c.user.id, eid]);
      await c.audit("enquiry.close", "enquiry", eid);
      return c.redirect(urlFor("admin.enquiry", { eid }));
    }
    if (!(5 <= len(reply) && len(reply) <= 2000)) error = "Reply must be 5 to 2000 characters.";
    else {
      await c.ex("UPDATE enquiries SET state = 'replied', reply_text = ?, handled_by = ? WHERE id = ?", [reply, c.user.id, eid]);
      await c.notify(null, "enquiry_reply", `Re: ${e.subject}`, `To ${e.email} (simulated email, not sent):\n${reply}`, eid);
      await c.audit("enquiry.reply", "enquiry", eid);
      c.flash("Reply stored in the demo outbox. No email was sent.", "success");
      return c.redirect(urlFor("admin.enquiry", { eid }));
    }
  }
  return c.render("admin/enquiry.html", { e: await c.q1("SELECT * FROM enquiries WHERE id = ?", [eid]), error,
    sent: await c.q("SELECT * FROM notifications WHERE enquiry_id = ? ORDER BY id", [eid]) }, error ? 400 : 200);
}));
