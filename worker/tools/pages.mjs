// Assemble the Cloudflare Pages advanced-mode output: public/ assets + the Worker bundle as a single _worker.js.
// Pages' _worker.js cannot import the Text-rule .sql modules, so they are inlined as string constants.
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const P = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "pages");
const B = path.join(P, ".bundle"), D = path.join(P, "dist");
const js = fs.readFileSync(path.join(B, "index.js"), "utf8").replace(
  /^import (\w+) from "\.\/([^"]+\.sql)";$/gm,
  (_, name, file) => `const ${name} = ${JSON.stringify(fs.readFileSync(path.join(B, file), "utf8"))};`,
);
if (/^import .* from "\.\//m.test(js)) throw new Error("bundle still imports a local module");
fs.rmSync(D, { recursive: true, force: true });
fs.cpSync(path.resolve(P, "..", "public"), D, { recursive: true });
fs.writeFileSync(path.join(D, "_worker.js"), js);
