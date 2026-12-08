// Build step: copy static files + placeholder media into public/, precompile the Flask Jinja templates with Nunjucks.
// Templates stay the source of truth (ichemc/ichemc/templates); only mechanical Jinja->Nunjucks rewrites happen here.
import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import nunjucks from "nunjucks";

const here = path.dirname(fileURLToPath(import.meta.url));
const W = path.resolve(here, "..");
const APP = path.resolve(W, "..");
const TPL = path.join(APP, "ichemc", "templates");
const PUB = path.join(W, "public");
const MEDIA_EXT = new Set([".jpg", ".jpeg", ".png", ".webp"]);

function copyDir(src, dst, filter = () => true) {
  fs.mkdirSync(dst, { recursive: true });
  for (const e of fs.readdirSync(src, { withFileTypes: true })) {
    const s = path.join(src, e.name), d = path.join(dst, e.name);
    if (e.isDirectory()) copyDir(s, d, filter);
    else if (filter(s)) fs.copyFileSync(s, d);
  }
}

fs.rmSync(PUB, { recursive: true, force: true });
copyDir(path.join(APP, "ichemc", "static"), path.join(PUB, "static"));
// /media/<rel> is served by the Worker from this private prefix (same extension rule as Flask public.media).
// ICHEMC_MEDIA_DIR: hosted deploys point this at the authorised original images (kept outside the repo; see tools/web_media.py).
const MEDIA = process.env.ICHEMC_MEDIA_DIR ? path.resolve(process.env.ICHEMC_MEDIA_DIR) : path.join(APP, "Assets");
copyDir(MEDIA, path.join(PUB, "_media"), (f) => MEDIA_EXT.has(path.extname(f).toLowerCase()));
// Cache key for /media URLs (url_for and the CSS background): content hash of the shipped images.
const listFiles = (dir) => fs.readdirSync(dir, { withFileTypes: true }).flatMap((e) => e.isDirectory() ? listFiles(path.join(dir, e.name)) : [path.join(dir, e.name)]);
const mh = crypto.createHash("sha256");
for (const f of listFiles(path.join(PUB, "_media")).sort()) mh.update(path.relative(PUB, f)).update(fs.readFileSync(f));
const MEDIA_V = mh.digest("hex").slice(0, 10);
fs.writeFileSync(path.join(W, "src", "gen", "media.json"), JSON.stringify({ v: MEDIA_V }) + "\n");
for (const f of listFiles(path.join(PUB, "static", "css"))) {
  fs.writeFileSync(f, fs.readFileSync(f, "utf8").replace(/url\("(\/media\/[^"?]+)"\)/g, `url("$1?v=${MEDIA_V}")`));
}

// ---- Jinja -> Nunjucks rewrites ----
export function rewrite(src) {
  let s = src;
  s = s.replace(/\{%\s*with\s+(\w+)\s*=\s*(.+?)\s*%\}/g, "{% set $1 = $2 %}").replace(/\{%\s*endwith\s*%\}/g, "");
  // dict literal .get(...) in _m.html badge macro
  s = s.replace(/(\{'[^{}]*\})\.get\(/g, "_get($1, ");
  s = s.replace(/([A-Za-z_][\w.]*(?:\[[^\[\]]*\][\w.]*)*)\.get\(/g, "_get($1, ");
  s = s.replace(/([A-Za-z_][\w.]*)\.items\(\)/g, "$1");
  s = s.replace(/([A-Za-z_][\w.]*)\.startswith\(/g, "_startswith($1, ");
  s = s.replace(/([A-Za-z_][\w.]*)\[:(\d+)\]/g, "($1|slicestr(0, $2))");
  s = s.replace(/\bis not none\b/g, "is not null").replace(/\bis none\b/g, "is null");
  s = s.replace(/\bTrue\b/g, "true").replace(/\bFalse\b/g, "false");
  return s;
}

// ---- Python truthiness: [] and {} are falsy in Jinja, truthy in JS ----
const C = nunjucks.compiler.Compiler.prototype;
// Python tuple ('a', 'b') must be a sequence, not a JS comma expression (which would evaluate to just 'b').
const origGroup = C.compileGroup;
C.compileGroup = function (node, frame) { return node.children.length > 1 ? this._compileAggregate(node, frame, "[", "]") : origGroup.call(this, node, frame); };
const wrapCond = (self, node, frame) => { self._emit("runtime.pytruth("); self._compileExpression(node, frame); self._emit(")"); };
C.compileNot = function (node, frame) { this._emit("!"); wrapCond(this, node.target, frame); };
C.compileOr = function (node, frame) { this._emit("runtime.pyor("); this.compile(node.left, frame); this._emit(","); this.compile(node.right, frame); this._emit(")"); };
C.compileAnd = function (node, frame) { this._emit("runtime.pyand("); this.compile(node.left, frame); this._emit(","); this.compile(node.right, frame); this._emit(")"); };
C.compileInlineIf = function (node, frame) {
  this._emit("("); wrapCond(this, node.cond, frame); this._emit("?"); this.compile(node.body, frame); this._emit(":");
  if (node.else_ !== null) this.compile(node.else_, frame); else this._emit('""');
  this._emit(")");
};
const origIf = C.compileIf;
C.compileIf = function (node, frame, async) {
  const cond = node.cond;
  node.cond = new nunjucks.nodes.FunCall(cond.lineno, cond.colno, new nunjucks.nodes.Symbol(cond.lineno, cond.colno, "__pytruth"), new nunjucks.nodes.NodeList(cond.lineno, cond.colno, [cond]));
  return origIf.call(this, node, frame, async);
};

const env = new nunjucks.Environment(null, { autoescape: true });
const out = [];
const walk = (dir) => fs.readdirSync(dir, { withFileTypes: true }).flatMap((e) => e.isDirectory() ? walk(path.join(dir, e.name)) : [path.join(dir, e.name)]);
for (const f of walk(TPL).filter((f) => f.endsWith(".html"))) {
  const name = path.relative(TPL, f).split(path.sep).join("/");
  let src = fs.readFileSync(f, "utf8");
  if (process.env.ICHEMC_MEDIA_DIR) src = src.replace("IChemC prototype home (placeholder logo)", "Institute of Chemistry Ceylon (IChemC) home");
  const code = nunjucks.precompileString(rewrite(src), { name, env, wrapper: (tpls) => tpls[0].template });
  out.push(`${JSON.stringify(name)}: (function(){${code}})()`);
}
fs.writeFileSync(path.join(W, "src", "gen", "templates.js"), `// generated by tools/build.mjs — do not edit\nexport default {\n${out.join(",\n")}\n};\n`);
console.log(`templates: ${out.length}, public/ ready`);
