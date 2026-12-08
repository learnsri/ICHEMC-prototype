// Port of services/doi.py. MOCK DOI REGISTRATION: local identifiers only, nothing is deposited.
// State machine: not_requested -> queued -> registered | failed (failed may be re-queued).
// Not used by the Flask blueprints (publishing.py runs its own DOI steps); the reference INSERT names a
// created_at column that doi_records does not have, so it is omitted here.
import type { Ctx } from "../core/app";
import { nowIso } from "../core/util";
import { log } from "./audit";

export class DoiError extends Error {}

export const localIdentifier = (articleId: any) => `DEMO-ARTICLE-${articleId}`;
export const get = (c: Ctx, articleId: any) => c.q1("SELECT * FROM doi_records WHERE article_id=?", [articleId]);
export const preview = (articleId: any) => localIdentifier(articleId);

export async function apply(c: Ctx, articleId: any, action: string) {
  const now = nowIso();
  const rec = await get(c, articleId);
  if (action === "queue") {
    if (rec && !["not_requested", "failed"].includes(rec.state)) throw new DoiError("A mock DOI is already queued or registered.");
    if (rec) await c.ex("UPDATE doi_records SET state='queued', error_text=NULL, updated_at=? WHERE id=?", [now, rec.id]);
    else await c.ex("INSERT INTO doi_records(article_id, local_identifier, state, updated_at) VALUES (?,?,?,?)", [articleId, localIdentifier(articleId), "queued", now]);
  } else if (action === "register" || action === "fail") {
    if (!rec || rec.state !== "queued") throw new DoiError("Queue the mock DOI first.");
    if (action === "register") await c.ex("UPDATE doi_records SET state='registered', updated_at=? WHERE id=?", [now, rec.id]);
    else await c.ex("UPDATE doi_records SET state='failed', error_text='Simulated registry failure (mock)', updated_at=? WHERE id=?", [now, rec.id]);
  } else throw new DoiError("Unknown DOI action.");
  await log(c, `doi.${action}`, "article", articleId, "ok", "MOCK DOI simulation");
}
