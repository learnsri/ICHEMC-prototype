// Port of services/audit.py (append-only audit trail; never pass secrets in `summary`).
// Not used by the Flask blueprints (they call db.audit, i.e. c.audit); kept for API parity.
import type { Ctx } from "../core/app";
import { nowIso } from "../core/util";

export async function log(c: Ctx, action: string, entityType: string, entityId: any = "", result = "ok", summary = "", actorId: any = null) {
  if (actorId === null || actorId === undefined) actorId = c.user ? c.user.id : null;
  return (await c.ex("INSERT INTO audit_events(actor_id, action, entity_type, entity_id, result, summary, created_at) VALUES (?,?,?,?,?,?,?)",
    [actorId, action, entityType, String(entityId), result, summary.slice(0, 500), nowIso()])).lastrowid;
}
