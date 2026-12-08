# IChemC prototype (unofficial demo)

A complete, connected **local demonstration** of an Institute of Chemistry Ceylon (IChemC) conference + journal site: public website, accounts and roles, event registration with **mock** payments, QR tickets, check-in, certificates, manuscript submission, peer review, publication, reports, backup/restore and reset.

> **LOCAL DEMO · FICTIONAL DATA.** All people, papers, payments and results are invented. External services are simulated (see [Simulation boundaries](#simulation-boundaries)). This is not an official IChemC product and has not had a production security audit.

Stack: Python · Flask · Jinja2 · SQLite · minimal vanilla JavaScript. No Node, Docker, WordPress, OJS, Indico or cloud services.

> **Assets:** every image in `Assets/` in this repository is a neutral **placeholder** (same file names). The original IChemC logos and photos are not included because their licensing is not cleared. Bundled third-party code: html5-qrcode (licence in `ichemc/static/vendor/`).

## Quick start (portable ZIP)

1. **Extract the entire ZIP** to a normal folder (spaces and non-ASCII characters in the path are fine). Do not run from inside the ZIP viewer.
2. Install **Python 3.11 or newer** yourself if you do not have it (not bundled). The first launch needs **internet access** to download the pinned dependencies from PyPI; after setup the local demo needs no internet.
3. Windows: double-click **`START_WINDOWS.bat`**. macOS/Linux: run **`bash START_MAC_LINUX.sh`**.
   The script creates a project-local `.venv`, installs `requirements.txt` once (re-installs only when `requirements.txt` changes, or with `--setup`), then starts the app. It never asks for admin rights or touches global packages.
4. Open **http://localhost:4179**. Stop with **Ctrl+C**.

Direct launch after setup: Windows `.venv\Scripts\python.exe app.py`; macOS/Linux `.venv/bin/python app.py`.

**Tested:** Python 3.14.5 on Windows 11 only. Python 3.11-3.13, macOS and Linux are not tested; the macOS/Linux launcher has not been executed by the author. Dependency pins were resolved on Python 3.14.5, so other versions may need different pins.

**Troubleshooting**
* *Python not found:* install Python 3.11+ from python.org (Windows: tick "Add python.exe to PATH" or use the `py` launcher) and rerun. Debian/Ubuntu may need `sudo apt install python3-venv` first.
* *Install failed:* check internet/proxy, then rerun with `--setup`. If `.venv` is damaged, delete the `.venv` folder and rerun.
* *Port 4179 in use:* the app prints a message and exits. Close the other program (or an earlier copy of this demo) and rerun; the app never changes port or stops other processes.

## Manual setup (Windows example)

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe app.py
```

Open **http://localhost:4179**. The server binds to `127.0.0.1` only, with debug and the reloader off. If the port is busy the app prints a message and exits; it never changes port or stops other programs.

First start creates `instance/` (SQLite DB, private uploads, backups, a random session secret) and loads the deterministic sample data. Later starts keep your data.

Equivalent: `flask --app app run --host localhost --port 4179` (no debug). Use `ICHEMC_INSTANCE=<dir>` to point at a different data folder.

## Demo accounts (fictional)

Password for every seeded account: **`Demo@2026!`**

| Email | Role | Notes |
|---|---|---|
| participant@ichemc.example | Participant | non-member; confirmed registration |
| author@ichemc.example | Author | IChemC member `MEM-1001`; pending payment, many submissions |
| coauthor@ichemc.example | Author | membership `MEM-1002` is **expired**; refunded registration |
| reviewer1@ichemc.example | Reviewer | member `MEM-1004`; checked-in with certificate |
| reviewer2@ichemc.example | Reviewer | pending refund request |
| editor@ichemc.example | Editor | editorial queue, issues, publication |
| admin@ichemc.example | Administrator | everything, check-in, backup, reset |
| inactive@ichemc.example | (inactive) | cannot sign in |

**DEMO persona switch** (top bar): one click acts as a seeded persona. It is POST-only, CSRF-protected, loopback-only, audited and clearly labelled; it **bypasses password and MFA** and exists only for presentations. All object-level permission checks still apply. Disable by setting `DEMO_MODE=False` in the app config.

Sign-in, signup and password reset also work for real inside this app. Reset links arrive in the target account's simulated inbox (switch to that persona to read it).

## Simulation boundaries

| Area | What is real here | What is simulated |
|---|---|---|
| Login | Flask session, hashed passwords, CSRF, optional admin TOTP | No Keycloak/SSO federation |
| Payments | Amounts, attempts, receipts, refunds, ledger in SQLite | **MOCK checkout**: you pick the outcome; no card details are ever collected |
| Email | Messages stored in the local inbox/outbox | **Nothing is emailed** |
| DOI | Local identifier `DEMO-ARTICLE-<id>`, state machine | **MOCK**; never deposited, never linked to doi.org |
| Repository sync | Run history in SQLite | **Simulated**; no remote writes |
| External links | Plain links to the official public site | Opens outside this demo |
| Hosting indicators | Database/storage health is measured locally | Uptime/update indicators are labelled ILLUSTRATIVE |

## Reset and recovery

* **Admin UI:** Administration → *Reset demo data* (type `RESET`). A safety backup is saved first; the secret key, backups, `Assets/` and `DOCS/` are never touched.
* **Terminal (stop the server first):** `flask --app app seed`
* **Backups:** Administration → *Backup & restore*. ZIP = database (online backup API) + private uploads + checksummed manifest. The secret key is never included; MFA secrets and reset tokens are redacted. Restore validates the archive, takes a pre-restore snapshot, swaps with rollback on failure, revokes reset links and clears MFA (re-enrol afterwards). Demo password hashes are in backups, so keep them private.
* **Reminders:** Administration → *Operations* → *Run reminders*, or `flask --app app reminders` (deduplicated).
* **Nuclear option:** stop the server, delete `instance/demo.sqlite` and `instance/uploads/*`, start again (re-seeds). Keep `instance/secret_key` so existing tickets still verify.

## Tests and verification

```powershell
pip install -r requirements-dev.txt
python -m pytest tests -q            # 176 tests; stop any running demo first (one test checks the occupied-port message)
python scripts/browser_verify.py     # real Chromium walkthroughs against the running demo (python -m playwright install chromium once)
```

Browser verification mutates demo data; reset afterwards. Results and screenshots land in `verify/`.

## Layout

```
app.py                    entry point (127.0.0.1:4179)
ichemc/                   Flask package: public, auth, events, publishing, admin, db, services/
ichemc/templates, static  Jinja templates, tokens.css / components.css / pages.css, nav.js, checkin.js, vendored html5-qrcode 2.3.8 (Apache-2.0)
schema.sql                SQLite schema
tests/  scripts/          pytest suites; browser verification
Assets/ DOCS/             original inputs (never modified)
instance/                 runtime data (git-ignored)
```

## Design and assets

Visual tokens come from the extracted `DOCS/design.md` (maroon `#3d0000` shell, `#f1f1f1` floor, Vollkorn nav, maroon buttons). Fonts are **not downloaded**: Vollkorn/Open Sans/Roboto fall back to local Georgia/Segoe UI/Arial. Images are served from `Assets/` through `/media/…` (extension-limited, traversal-safe). All images in `Assets/` are placeholders. People photos are neutral stand-in images, not photographs of the fictional people.

## Known limitations

* Camera scanning was not tested with real camera hardware (headless Chromium has none): the denied-camera recovery path, QR-image decode and manual entry were tested.
* Browser checks used Chromium (desktop viewports and emulated 390×844), not Firefox/Safari or physical phones.
* PDFs use ReportLab's built-in fonts; characters outside Latin-1 may print as placeholders.
* Layout was compared visually with the design reference, not pixel-matched to the live site.
* `threaded=False` single-process server by design; not for production. No production secret management, rate limiting is local and bounded.

## Hosted demo deployment (Gunicorn + Cloudflare Tunnel + Access)

Runs the same Flask app (no rewrite) under Gunicorn in Docker on an always-on Linux host. The app container publishes **no port**; `cloudflared` in the same compose project is the only path in.

1. On the host: `cp .env.example .env`, then set `ICHEMC_SECRET_KEY` (random 64 hex), `ICHEMC_ALLOWED_HOSTS` (the demo hostname), `ICHEMC_SECURE_COOKIES=1`, `ICHEMC_DEMO_PASSWORD` (replaces the public seed password), `TUNNEL_TOKEN`.
2. Cloudflare Zero Trust: create a named tunnel, public hostname `<demo host>` -> `http://app:8000`. **Before** sharing, add an Access self-hosted application for that exact hostname with an Allow policy listing approved emails only.
3. `docker compose up -d --build`. SQLite DB, uploads and backups live in the `ichemc-data` volume (`/data`), outside the web root. A clean synthetic demo DB is seeded only when `/data/demo.sqlite` does not exist; existing data is never overwritten.
4. Reset demo data: `docker compose exec app flask --app wsgi seed` (wipes demo data).

Demo safety: payments, email (simulated inbox), DOI and SSO are simulated in code; there are no outbound network calls. Debug is off. The persona switch only works from a loopback peer, so it is unavailable through the tunnel; use the seeded accounts to log in.

Local without Docker (Windows): `python app.py`. Linux: `pip install -r requirements.txt gunicorn && gunicorn -c gunicorn.conf.py wsgi:app`.

## Cloudflare Workers deployment (hosted demo, free tier)

`worker/` is a TypeScript port of the Flask backend that keeps the same templates, static files, URLs and workflows. It uses D1 (same schema, in `worker/migrations/`), a private R2 bucket for uploads and backups, Nunjucks-precompiled Jinja templates and a built-in PDF writer. Payments, email and DOI stay simulated. The hosted demo sits behind a passphrase gate that covers every path; the persona switch and demo reset are disabled there.

```
cd worker && npm ci
npx wrangler d1 create ichemc-prototype            # put the id in wrangler.jsonc
npx wrangler r2 bucket create ichemc-demo-files     # private; no public access
npx wrangler d1 migrations apply DB --remote
# seed an EMPTY database only (synthetic data from ichemc/services/seed.py, never instance/demo.sqlite):
ICHEMC_SECRET_KEY=... ICHEMC_DEMO_PASSWORD=... python tools/seed_export.py
npx wrangler d1 execute DB --remote --file seed/seed.sql
# upload seed/files/* to ichemc-demo-files/uploads/<name> (wrangler r2 object put --remote)
npm run deploy
npx wrangler secret put SECRET_KEY                  # same value as ICHEMC_SECRET_KEY
npx wrangler secret put DEMO_GATE_PASSPHRASE
```

Tests: `python -m pytest tests` (Flask reference) and `ICHEMC_TARGET=worker python -m pytest tests` (same suite against `wrangler dev`, plus `tests/test_worker_parity.py`).

Known differences from the Flask reference: passwords use Werkzeug `pbkdf2:sha256:100000` (the Workers WebCrypto maximum) instead of scrypt; backups are a ZIP of JSON tables plus uploads (16 MiB per member, 64 MiB total, because of Worker memory); `/media` images are not resized; D1 has no interactive transactions, so multi-step writes use batches or compensation. Free-plan CPU is documented as 10 ms per request; logins (~15 ms) and large uploads exceed that. The free plan has accepted these requests in testing, but Cloudflare does not guarantee it.
