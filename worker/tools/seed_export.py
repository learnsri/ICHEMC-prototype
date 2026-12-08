"""Generate a clean synthetic seed for D1 + R2 from the reference seed (ichemc/services/seed.py).

Runs seed_all() into a fresh temporary instance (never the local instance/ database), re-hashes the seeded
password in the Workers-compatible Werkzeug format, and writes:
  worker/seed/seed.sql      data-only INSERTs (schema comes from migrations/)
  worker/seed/files/<name>  seeded private uploads, to be put into R2 under uploads/<name>
Env: ICHEMC_SECRET_KEY (must equal the Worker SECRET_KEY so seeded tickets verify),
     ICHEMC_DEMO_PASSWORD (seeded accounts' password, min. 10 chars).
Unset values are read from the untracked worker/.dev.vars (SECRET_KEY, DEMO_PASSWORD).
"""
import os, shutil, sqlite3, sys, tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
OUT = ROOT / "worker" / "seed"

DEV_VARS = ROOT / "worker" / ".dev.vars"
if DEV_VARS.exists():
    dv = dict(l.split("=", 1) for l in DEV_VARS.read_text(encoding="utf-8").splitlines() if "=" in l and not l.lstrip().startswith("#"))
    for k, src in (("ICHEMC_SECRET_KEY", "SECRET_KEY"), ("ICHEMC_DEMO_PASSWORD", "DEMO_PASSWORD")):
        if not os.environ.get(k) and dv.get(src, "").strip():
            os.environ[k] = dv[src].strip()
for k in ("ICHEMC_SECRET_KEY", "ICHEMC_DEMO_PASSWORD"):
    if not os.environ.get(k):
        sys.exit(f"{k} is required")
if len(os.environ["ICHEMC_DEMO_PASSWORD"]) < 10:
    sys.exit("ICHEMC_DEMO_PASSWORD must be at least 10 characters")

from werkzeug.security import generate_password_hash  # noqa: E402
from ichemc import create_app  # noqa: E402

inst = Path(tempfile.mkdtemp(prefix="ichemc-d1seed-"))
try:
    create_app({"INSTANCE_DIR": inst})
    db = sqlite3.connect(inst / "demo.sqlite")
    ph = generate_password_hash(os.environ["ICHEMC_DEMO_PASSWORD"], method="pbkdf2:sha256:100000")
    db.execute("UPDATE users SET password_hash = ?", (ph,))
    db.commit()
    tables = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY rowid")]
    # parents before children: remote D1 imports check foreign keys per statement (defer_foreign_keys is not honoured)
    deps = {t: {r[2] for r in db.execute(f'PRAGMA foreign_key_list("{t}")') if r[2] != t} for t in tables}
    ordered = []
    while deps:
        ready = sorted(t for t, d in deps.items() if not d - set(ordered))
        assert ready, f"foreign key cycle among {sorted(deps)}"
        for t in ready:
            ordered.append(t); deps.pop(t)
    tables = [t for t in tables if t in ordered]
    tables.sort(key=ordered.index)
    shutil.rmtree(OUT, ignore_errors=True)
    (OUT / "files").mkdir(parents=True)
    lines = ["PRAGMA defer_foreign_keys = true;"]
    for t in tables:
        cols = [r[1] for r in db.execute(f'PRAGMA table_info("{t}")')]
        for row in db.execute(f'SELECT * FROM "{t}" ORDER BY rowid'):
            vals = []
            for v in row:
                if v is None: vals.append("NULL")
                elif isinstance(v, (int, float)): vals.append(repr(v))
                elif isinstance(v, bytes): vals.append("X'" + v.hex() + "'")
                else: vals.append("'" + v.replace("'", "''") + "'")
            lines.append(f'INSERT INTO "{t}" ({", ".join(cols)}) VALUES ({", ".join(vals)});')
    (OUT / "seed.sql").write_text("\n".join(lines) + "\n", encoding="utf-8")
    n = 0
    for f in (inst / "uploads").iterdir():
        shutil.copy2(f, OUT / "files" / f.name); n += 1
    print(f"seed.sql: {len(lines) - 1} rows from {len(tables)} tables; {n} upload files")
finally:
    shutil.rmtree(inst, ignore_errors=True)
