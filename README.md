# IChemC prototype (unofficial demo) — Cloudflare edition

Conference and journal demo site for the Institute of Chemistry Ceylon (IChemC). It covers the public website, accounts and roles, one-click demo personas, event registration with mock payments, QR tickets, check-in, manuscript submission, peer review, publishing, admin panels, reports and backups.

> **PROTOTYPE · FICTIONAL DATA.** This is not an official IChemC service and has had no production security audit. Payments, email, DOI, SSO and repository sync are all simulated.

The hosted demo runs on **Cloudflare Pages** (advanced mode, `_worker.js`), with D1, R2 and a Durable Object hosted by a companion **Worker** script. It was built from this source with `npm run deploy:pages`.

## Layout

| Path | Purpose |
|---|---|
| `worker/src/` | Cloud app (TypeScript): routes (`blueprints/`), sessions and role checks (`core/`), persona sandboxes (`services/sandbox.ts`), admin, PDFs, QR codes |
| `worker/src/gen/` | Generated and committed: precompiled templates, route table, media cache key |
| `worker/migrations/` | D1 schema (`0001_schema.sql`) |
| `worker/tools/` | `build.mjs` (build), `pages.mjs` (Pages bundle), `seed_export.py` (demo seed), `export_routes.py`, `web_media.py` |
| `worker/wrangler.jsonc` | Worker config: D1 `DB`, R2 `FILES`, assets, Durable Object `SANDBOX` |
| `worker/pages/wrangler.jsonc` | Pages config (the live deploy path) |
| `ichemc/templates`, `ichemc/static`, `Assets/` | Templates, CSS/JS and placeholder images. `build.mjs` compiles these into the Worker |
| `ichemc/` (Python), `tests/`, `app.py` | Flask reference implementation. Used to generate the demo seed and to run the parity tests. See [FLASK_REFERENCE.md](FLASK_REFERENCE.md) |

## Prerequisites

* Node.js 20+ and npm (tested: Node 24.18.0 on Windows 11)
* Python 3.11+ (tested: 3.14.5), used only to generate the demo seed
* For hosting: a Cloudflare account with Workers, D1, R2 and Durable Objects enabled. You can do everything up to and including the local run without an account.
* Windows: run the `npm run deploy:pages` script from Git Bash (it uses `rm -rf` and `cd`). Keep the checkout path short. Local D1/R2 state goes under `worker/.wrangler/state`, and deep folders exceed MAX_PATH ("Network connection lost" / "internal error"). If that happens, add `--persist-to <short folder>` to every `--local` command and to `wrangler dev`.

## Settings and bindings

| Name | Kind | What it does |
|---|---|---|
| `SECRET_KEY` | secret | Signs sessions, CSRF tokens and QR tickets. Must equal `ICHEMC_SECRET_KEY` used for the seed. Local: `worker/.dev.vars` (copy `worker/.dev.vars.example`). Hosted: `wrangler secret put` / `wrangler pages secret put`. |
| `ALLOWED_HOSTS` | var | Comma-separated hostnames the app answers on. Every other host gets a 400. Loopback is always allowed. |
| `DB` | D1 binding | Main database (`database_id` in both wrangler files). |
| `FILES` | R2 binding | Uploads, backups and seed files (bucket `ichemc-demo-files`). |
| `ASSETS` | assets binding | `public/` (built static files and `/media` images). Worker config only; on Pages the assets are served from `dist/`. |
| `SANDBOX` | Durable Object `DemoSandbox` | One-click personas. Each persona session gets its own SQLite sandbox seeded from `seed/seed.sql`, which expires after 2 h. If this binding is absent, the persona menu is hidden. |
| `PERSONA_SWITCH` | var, tests only | `1` enables the main-DB baseline reset used by `tests/worker_target.py`. Never set it on a hosted deploy. |
| `ICHEMC_SECRET_KEY`, `ICHEMC_DEMO_PASSWORD` | env for `seed_export.py` | The signing key for the seed, and the password for the seeded accounts (min. 10 chars). Choose your own. |
| `ICHEMC_MEDIA_DIR` | env for `build.mjs`, optional | Folder of real images to ship instead of the placeholder `Assets/` (see *Images*). |

## Local setup and run

```bash
cd worker
npm ci
cp .dev.vars.example .dev.vars          # then put a fresh 64-hex value in SECRET_KEY
python -m venv ../.venv && ../.venv/bin/pip install -r ../requirements.txt   # Windows: ..\.venv\Scripts\pip
# Demo seed (writes worker/seed/, gitignored). Use the same key as .dev.vars:
ICHEMC_SECRET_KEY=<same value> ../.venv/bin/python tools/seed_export.py --local-test   # seeded password = Demo@2026! (local only)
npm run build
npx wrangler d1 migrations apply DB --local
npx wrangler d1 execute DB --local --file seed/seed.sql
for f in seed/files/*; do npx wrangler r2 object put "ichemc-demo-files/uploads/$(basename "$f")" --file "$f" --local; done
npm run dev                             # http://localhost:8787
```

The seeded accounts use `@ichemc.example` emails (for example `admin@ichemc.example`). Use the **DEMO persona** menu in the top bar to act as each role.

**Build only:** `npm run build`, then `npx wrangler deploy --dry-run --outdir .dryrun`. Both need `seed/seed.sql` to exist, because the sandbox imports it.

**Checks:**
* Parity tests against the local Worker: from the repo root, run `pip install -r requirements-dev.txt`, then `ICHEMC_TARGET=worker python -m pytest tests`. They use local D1/R2 under `worker/.wrangler/test-state`.
* Flask reference tests: `python -m pytest tests`.

## Deploy to your own Cloudflare account

Run these from `worker/`, logged in with `npx wrangler login`.

1. `npx wrangler d1 create ichemc-prototype`. Copy the `database_id` into `wrangler.jsonc` **and** `pages/wrangler.jsonc`.
2. `npx wrangler r2 bucket create ichemc-demo-files`. If you choose another name, update `bucket_name` in both files.
3. Generate a production seed with your own values. Do **not** use `--local-test`:
   `ICHEMC_SECRET_KEY=<new 64-hex> ICHEMC_DEMO_PASSWORD=<your password> python tools/seed_export.py`
4. `npx wrangler d1 migrations apply DB --remote`, then `npx wrangler d1 execute DB --remote --file seed/seed.sql`.
5. Upload the seed files twice: once for the shared DB, and once as the read-only persona copy.
   `for f in seed/files/*; do n=$(basename "$f"); npx wrangler r2 object put "ichemc-demo-files/uploads/$n" --file "$f" --remote; npx wrangler r2 object put "ichemc-demo-files/demo-seed/uploads/$n" --file "$f" --remote; done`
6. Set `ALLOWED_HOSTS` in `wrangler.jsonc` to your `*.workers.dev` host. `npx wrangler secret put SECRET_KEY` (same value as the seed), then `npm run deploy`. This also creates the Worker script that hosts `DemoSandbox`, so it is required before Pages.
7. Pages (the live path): `npx wrangler pages project create <name> --production-branch main`. Set `name` in `pages/wrangler.jsonc` and `ALLOWED_HOSTS` to `<name>.pages.dev`. Run `npx wrangler pages secret put SECRET_KEY --project-name <name>` (same value), then `npm run deploy:pages`. The Pages config binds `SANDBOX` to the Worker script `ichemc-prototype`, so keep that script name or change `script_name`.

Steps 6 and 7 each give a working site. The deployed demo uses both: Pages serves the site and the Worker hosts the Durable Object.

## Images

Every file in `Assets/` is a neutral **placeholder**. The original IChemC logos and photos are **not** in this repository, because their redistribution licence is not cleared. The hosted demo was built with authorised originals kept outside git:

```bash
python tools/web_media.py <folder with original Assets layout> <output folder outside the repo>
ICHEMC_MEDIA_DIR=<output folder> npm run build      # or prefix npm run deploy / deploy:pages
```

File names must match those in `Assets/` (`banners/`, `conferences/`, `images/`, `logos/`, `publications/`).

## Portability

* **Portable:** the templates (Nunjucks), routes and business logic in `worker/src`, which use only Web-standard APIs (`fetch`, `Request`, WebCrypto). The SQL schema is SQLite. The Python reference app runs anywhere (see FLASK_REFERENCE.md, which also covers its Docker/Tunnel option).
* **Cloudflare-specific, would need adapters elsewhere:**
  * D1 (`env.DB`, the D1 `prepare/bind/batch` API): replace with SQLite or libSQL/Turso behind the same interface.
  * R2 (`env.FILES`): replace with an S3-compatible store.
  * Durable Objects (`DemoSandbox`, `cloudflare:workers`): replace with a per-session SQLite store.
  * Workers Assets (`env.ASSETS`) and the Pages `_worker.js` format: replace with the host's static file serving.
  * Wrangler builds the bundle and handles the `.sql` Text-module imports.
* Deployment has been tested only on Cloudflare Pages and Workers. No other platform has been tried.
