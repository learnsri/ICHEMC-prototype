// Worker entry: host guard in front of every path (pages, files, static), demo persona sandbox routing, then the ported app.
import { Ctx, dispatch, Env, errPage, registeredEndpoints } from "./core/app";
import { loadUser } from "./core/auth";
import { useSandbox } from "./services/sandbox";
import "./blueprints/public";
import "./blueprints/auth";
import "./blueprints/events";
import "./blueprints/publishing";
import "./blueprints/admin";

const LOOPBACK = new Set(["localhost", "127.0.0.1", "[::1]"]);

const hostOf = (c: Ctx) => (c.url.hostname.includes(":") ? `[${c.url.hostname}]` : c.url.hostname);

async function before(c: Ctx): Promise<Response | void> {
  const allowed = new Set([...LOOPBACK, ...(c.env.ALLOWED_HOSTS || "").split(",").map((h) => h.trim()).filter(Boolean)]);
  if (!allowed.has(hostOf(c))) return errPage(c, 400, "Untrusted host", "This demo only answers on its configured hostname.");
  useSandbox(c);
  if (c.path.startsWith("/static/")) {
    if (c.method !== "GET") return errPage(c, 405, "Method Not Allowed", "That action is not allowed here.");
    const r = await c.env.ASSETS.fetch(new Request(c.url.toString(), { method: "GET" }));
    return r.status === 200 ? r : errPage(c, 404, "Not Found", "That page or record does not exist.");
  }
  const m = await c.q1("SELECT value FROM settings WHERE key = 'maintenance'");
  c.maintenance = m?.value === "1";
  if (c.maintenance && c.method !== "GET") return errPage(c, 503, "Maintenance", "A restore is in progress. Try again shortly.");
  await loadUser(c);
}

export default {
  async fetch(req: Request, env: Env, ectx: ExecutionContext) {
    if (!env.SECRET_KEY || env.SECRET_KEY.length < 32) return new Response("SECRET_KEY is not configured.", { status: 503 });
    return dispatch(new Ctx(req, env, ectx), before);
  },
};
export { registeredEndpoints };
export { DemoSandbox } from "./services/sandbox";
